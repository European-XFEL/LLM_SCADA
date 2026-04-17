"""
RandomScanDevice Tango server.

Behavior summary:
 - pointCount (attribute, read/write): integer number of random points to generate
 - start (command): starts the random scan:
    * set state to PROCESSING while points are generated and path is calculated
    * set state to MOVING while the scan is executed (drives two motor devices)
    * on completion, set state to ON
 - reset (command): set state back to ON (useful after a FAULT)
 - The device expects two motor devices to be reachable at the names:
       'test/motor/x' and 'test/motor/y'
   (This choice makes the test harness simple. You may expose motor names
    as device properties if you prefer.)
 - Path optimization: nearest-neighbour followed by 2-opt improvements (Euclidean).
"""

import threading
import time
import math
import random
from typing import List, Tuple

import tango
from tango.server import Device, attribute, command

# --- Utility: 2D distance / path helpers ---


def euclidean(a: Tuple[float, float], b: Tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def path_length(points: List[Tuple[float, float]], order: List[int]) -> float:
    if not order:
        return 0.0
    total = 0.0
    for i in range(len(order) - 1):
        total += euclidean(points[order[i]], points[order[i + 1]])
    return total


def nearest_neighbor_order(points: List[Tuple[float, float]], start_idx: int = 0) -> List[int]:
    n = len(points)
    if n == 0:
        return []
    remaining = set(range(n))
    order = [start_idx]
    remaining.remove(start_idx)
    while remaining:
        last = order[-1]
        # pick nearest
        next_idx = min(remaining, key=lambda i: euclidean(points[last], points[i]))
        order.append(next_idx)
        remaining.remove(next_idx)
    return order


def two_opt_improve(points: List[Tuple[float, float]], order: List[int], max_iter: int = 100) -> List[int]:
    """Perform 2-opt until no improvement or max_iter reached."""
    n = len(order)
    if n < 3:
        return order
    improved = True
    it = 0
    while improved and it < max_iter:
        improved = False
        it += 1
        for i in range(0, n - 2):
            for j in range(i + 2, n):
                # don't break the tour connectivity incorrectly; evaluate swap of segment (i+1..j)
                a, b = order[i], order[i + 1]
                c, d = order[j], order[(j + 1) % n] if (j + 1) < n else None
                if d is None:
                    # j is the last element, no next element -> swap still valid
                    before = euclidean(points[a], points[b]) + euclidean(points[c], points[order[0]])
                    after = euclidean(points[a], points[c]) + euclidean(points[b], points[order[0]])
                else:
                    before = euclidean(points[a], points[b]) + euclidean(points[c], points[d])
                    after = euclidean(points[a], points[c]) + euclidean(points[b], points[d])
                if after + 1e-12 < before:
                    # perform 2-opt: reverse segment order[i+1:j+1]
                    order = order[: i + 1] + list(reversed(order[i + 1 : j + 1])) + order[j + 1 :]
                    improved = True
                    break
            if improved:
                break
    return order


def compute_optimal_path(points: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
    """Public helper: computes an improved scan order for the given points."""
    if not points:
        return []
    nn = nearest_neighbor_order(points, start_idx=0)
    improved = two_opt_improve(points, nn, max_iter=200)
    return [points[i] for i in improved]


# --- Device implementation ---


class RandomScanDevice(Device):
    """
    A Tango device implementing a random scan over two motor devices.

    NOTE: For tests we use the hard-coded motor names 'test/motor/x' and 'test/motor/y'.
    In deployment you might prefer to expose these as device properties.
    """

    # attribute: configurable number of points to generate
    pointCount = attribute(dtype=int)

    def init_device(self):
        Device.init_device(self)
        # internal storage for attribute
        self._point_count = 10
        # position limits (defaults)
        self._x_min = -1.0
        self._x_max = 1.0
        self._y_min = -1.0
        self._y_max = 1.0

        # motor names used by this device (tests create motors under these names)
        self._motor_x_name = "test/motor/x"
        self._motor_y_name = "test/motor/y"

        self._scan_thread = None
        self._stop_requested = False

        # proxies (created lazily)
        self._x_proxy = None
        self._y_proxy = None

        # ensure device reports ON initially
        try:
            self.set_state(tango.DevState.ON)
        except Exception:
            # ignore in test contexts if necessary
            pass

    # attribute readers/writers
    def read_pointCount(self):
        return int(self._point_count)

    def write_pointCount(self, value):
        self._point_count = int(value)

    # helper to (lazy) build device proxies appropriate for test_context
    def _get_proxies(self):
        if self._x_proxy is None:
            # In MultiDeviceTestContext the DeviceProxy sometimes needs the full nodb URL.
            # DeviceProxy tolerates short names in many setups; tests below start devices with
            # exactly these names so short names should work in the test context replaced host.
            self._x_proxy = tango.DeviceProxy(self._motor_x_name)
        if self._y_proxy is None:
            self._y_proxy = tango.DeviceProxy(self._motor_y_name)
        return self._x_proxy, self._y_proxy

    # command: reset (clear error)
    @command()
    def reset(self):
        """Reset device out of FAULT (if any) and return to ON."""
        try:
            self.set_state(tango.DevState.ON)
            self._stop_requested = False
        except Exception:
            pass

    # command: start scan
    @command()
    def start(self):
        """Start random scan: generate points, compute optimal path, and execute."""
        # if a scan thread already running, ignore start
        if self._scan_thread and self._scan_thread.is_alive():
            self.log_info("Scan already running; ignoring start request")
            return

        # spawn a worker thread to do generation/calc/motion to avoid blocking Tango worker
        self._stop_requested = False
        self._scan_thread = threading.Thread(target=self._scan_worker, daemon=True)
        self._scan_thread.start()

    def _scan_worker(self):
        # 1) set PROCESSING while calculating
        try:
            self.set_state(tango.DevState.PROCESSING)
        except Exception:
            pass

        # Generate random points
        n = max(0, int(self._point_count))
        points = [
            (
                random.uniform(self._x_min, self._x_max),
                random.uniform(self._y_min, self._y_max),
            )
            for _ in range(n)
        ]

        # If zero points, finish immediately
        if n == 0:
            try:
                self.set_state(tango.DevState.ON)
            except Exception:
                pass
            return

        # 2) compute an optimized order (nearest + 2-opt)
        try:
            order = nearest_neighbor_order(points, start_idx=0)
            order = two_opt_improve(points, order, max_iter=200)
            ordered_points = [points[i] for i in order]
        except Exception as e:
            self.log_error(f"Error computing path: {e}")
            try:
                self.set_state(tango.DevState.FAULT)
            except Exception:
                pass
            return

        # 3) perform the scan by commanding the two motor devices
        try:
            self.set_state(tango.DevState.MOVING)
        except Exception:
            pass

        # get proxies
        try:
            x_proxy, y_proxy = self._get_proxies()
        except Exception as e:
            self.log_error(f"Cannot connect to motors: {e}")
            try:
                self.set_state(tango.DevState.FAULT)
            except Exception:
                pass
            return

        # For each point: set motor targetPosition and call move command, wait until both motors finish
        for (x, y) in ordered_points:
            if self._stop_requested:
                break

            try:
                # write target positions (attribute writes)
                # use write_attribute for robustness across PyTango versions
                x_proxy.write_attribute("targetPosition", x)
                y_proxy.write_attribute("targetPosition", y)
            except Exception as e:
                self.log_error(f"Failed to write targetPosition: {e}")
                try:
                    self.set_state(tango.DevState.FAULT)
                except Exception:
                    pass
                return

            # issue move commands (synchronous)
            try:
                x_proxy.command_inout("move")
                y_proxy.command_inout("move")
            except Exception as e:
                self.log_error(f"Failed to start move on motors: {e}")
                try:
                    self.set_state(tango.DevState.FAULT)
                except Exception:
                    pass
                return

            # wait until both motors are no longer MOVING (or until fault)
            while True:
                if self._stop_requested:
                    break
                try:
                    sx = x_proxy.state()
                    sy = y_proxy.state()
                except Exception as e:
                    self.log_error(f"Error reading motor state: {e}")
                    try:
                        self.set_state(tango.DevState.FAULT)
                    except Exception:
                        pass
                    return

                # If either motor is in FAULT -> stop and set our state to FAULT
                if sx == tango.DevState.FAULT or sy == tango.DevState.FAULT:
                    self.log_error("Motor reported FAULT; aborting scan")
                    try:
                        self.set_state(tango.DevState.FAULT)
                    except Exception:
                        pass
                    return

                if sx != tango.DevState.MOVING and sy != tango.DevState.MOVING:
                    break

                # sleep a small amount to avoid busy spin
                time.sleep(0.01)

        # finished scan (or stopped)
        if self._stop_requested:
            try:
                self.set_state(tango.DevState.ON)
            except Exception:
                pass
        else:
            try:
                self.set_state(tango.DevState.ON)
            except Exception:
                pass