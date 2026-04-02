import threading
import time
import math
import itertools
import random

import numpy as np

from tango import DevState, AttrWriteType, DeviceProxy
from tango.server import Device, attribute, command, device_property


class RandomScanDevice(Device):
    """
    A Tango device server implementing a random scan over two motion axes (motors).
    - Generates pointCount random (x, y) locations within x_min/x_max and y_min/y_max.
    - Computes an optimal path (minimizing travel distance assuming constant velocity),
      starting from the current motor positions.
    - Moves two motors (motor_x and motor_y) through the route. Motors are Tango devices
      exposing 'position' and 'targetPosition' attributes and a 'move' command.
    State machine:
      - ON: idle / ready
      - RUNNING: calculating the route (PROCESSING)
      - MOVING: actively executing the scan
      - FAULT: error happened
    """

    motor_x = device_property(dtype=str, default_value="test/motor/x")
    motor_y = device_property(dtype=str, default_value="test/motor/y")

    # Configuration attributes
    pointCount = attribute(
        label="Number of points",
        dtype=int,
        access=AttrWriteType.READ_WRITE,
        fget="read_point_count",
        fset="write_point_count",
        doc="Number of random points to generate for the scan",
    )

    x_min = attribute(
        label="X min",
        dtype=float,
        access=AttrWriteType.READ_WRITE,
        fget="read_x_min",
        fset="write_x_min",
    )
    x_max = attribute(
        label="X max",
        dtype=float,
        access=AttrWriteType.READ_WRITE,
        fget="read_x_max",
        fset="write_x_max",
    )
    y_min = attribute(
        label="Y min",
        dtype=float,
        access=AttrWriteType.READ_WRITE,
        fget="read_y_min",
        fset="write_y_min",
    )
    y_max = attribute(
        label="Y max",
        dtype=float,
        access=AttrWriteType.READ_WRITE,
        fget="read_y_max",
        fset="write_y_max",
    )

    # Output attributes
    points = attribute(
        label="Generated Points",
        dtype=((float,),),
        max_dim_x=2,
        max_dim_y=4096,
        fget="read_points",
        doc="Generated random points (Nx2 array)."
    )

    route = attribute(
        label="Route",
        dtype=((float,),),
        max_dim_x=2,
        max_dim_y=4096,
        fget="read_route",
        doc="Ordered route (Nx2 array) computed for the scan."
    )

    startPosition = attribute(
        label="Start Position",
        dtype=((float,),),
        max_dim_x=2,
        max_dim_y=1,
        fget="read_start_position",
        doc="Motor starting position used when computing the route (x,y)."
    )

    def init_device(self):
        super().init_device()
        # Defaults
        self._point_count = 10
        self._x_min = -1.0
        self._x_max = 1.0
        self._y_min = -1.0
        self._y_max = 1.0

        self._points = np.zeros((0, 2), dtype=float)
        self._route = np.zeros((0, 2), dtype=float)
        self._start_position = np.zeros((0, 2), dtype=float)

        self._scan_thread = None
        self._scan_lock = threading.Lock()

        self.set_state(DevState.ON)
        self.set_status("RandomScanDevice ready")

    # Attribute getters/setters
    def read_point_count(self):
        return int(self._point_count)

    def write_point_count(self, v):
        v = int(v)
        if v <= 0:
            raise ValueError("pointCount must be > 0")
        self._point_count = v

    def read_x_min(self):
        return float(self._x_min)

    def write_x_min(self, v):
        self._x_min = float(v)

    def read_x_max(self):
        return float(self._x_max)

    def write_x_max(self, v):
        self._x_max = float(v)

    def read_y_min(self):
        return float(self._y_min)

    def write_y_min(self, v):
        self._y_min = float(v)

    def read_y_max(self):
        return float(self._y_max)

    def write_y_max(self, v):
        self._y_max = float(v)

    def read_points(self):
        if self._points is None:
            return np.zeros((0, 2), dtype=float)
        return np.array(self._points)

    def read_route(self):
        if self._route is None:
            return np.zeros((0, 2), dtype=float)
        return np.array(self._route)

    def read_start_position(self):
        if self._start_position is None or self._start_position.size == 0:
            return np.zeros((0, 2), dtype=float)
        return np.array(self._start_position)

    @command()
    def start(self):
        """
        Start the random scan asynchronously. Returns immediately after scheduling the scan.
        The scan thread will set the device state to RUNNING while calculating the route,
        then to MOVING while performing the motion, and finally to ON on completion.
        If a motor reaches FAULT state at any time the device will go to FAULT.
        """
        if self.get_state() == DevState.FAULT:
            self.error_stream("Cannot start: device in FAULT state")
            raise Exception("Device is in FAULT state. Reset before starting.")

        with self._scan_lock:
            if self._scan_thread is not None and self._scan_thread.is_alive():
                self.info_stream("Scan already in progress")
                raise Exception("Scan already in progress")
            self._scan_thread = threading.Thread(target=self._run_scan, daemon=True)
            self._scan_thread.start()

    @command()
    def reset(self):
        """
        Reset device state from FAULT to ON.
        """
        if self.get_state() == DevState.FAULT:
            self.set_state(DevState.ON)
            self.set_status("Reset to ON")
            self.info_stream("Device reset to ON")
        else:
            self.info_stream("Reset called but device not in FAULT")

    def _run_scan(self):
        try:
            self.info_stream("Scan: calculating points and route")
            self.set_state(DevState.RUNNING)  # processing/calculation

            # Read current motor positions as starting point
            try:
                dp_x = DeviceProxy(self.motor_x)
                dp_y = DeviceProxy(self.motor_y)
                # read_attribute returns an Attr value object in DeviceProxy; access .value if present
                sx_attr = dp_x.read_attribute('position')
                sy_attr = dp_y.read_attribute('position')
                try:
                    sx = float(getattr(sx_attr, "value", sx_attr))
                except Exception:
                    sx = float(sx_attr)
                try:
                    sy = float(getattr(sy_attr, "value", sy_attr))
                except Exception:
                    sy = float(sy_attr)
            except Exception as e:
                self.error_stream("Unable to query motor positions: %s. Defaulting to 0,0" % str(e))
                sx, sy = 0.0, 0.0

            self._start_position = np.array([sx, sy], dtype=float)

            # Generate random points
            N = int(self._point_count)
            if N > 0:
                xs = np.random.random_sample(N) * (self._x_max - self._x_min) + self._x_min
                ys = np.random.random_sample(N) * (self._y_max - self._y_min) + self._y_min
                pts = np.column_stack((xs, ys))
            else:
                pts = np.zeros((0, 2), dtype=float)
            self._points = pts.copy()

            # Compute optimal route (order of indices into pts)
            self.info_stream("Scan: computing optimal route for %d points" % N)
            order = self._compute_optimal_order(pts, (sx, sy))
            route = pts[order] if len(order) > 0 else np.zeros((0, 2), dtype=float)
            self._route = route.copy()
            self.info_stream("Scan: route computed")

            # Execute moves
            self.set_state(DevState.MOVING)
            dp_x = DeviceProxy(self.motor_x)
            dp_y = DeviceProxy(self.motor_y)

            for idx, (x, y) in enumerate(route):
                if self.get_state() == DevState.FAULT:
                    self.error_stream("Scan aborted due to device FAULT")
                    return

                self.info_stream("Moving to point %d: (%.6f, %.6f)" % (idx, float(x), float(y)))
                # write targetPosition on both motors
                try:
                    dp_x.write_attribute('targetPosition', float(x))
                    dp_y.write_attribute('targetPosition', float(y))
                except Exception as e:
                    self.error_stream("Failed to write targetPosition: %s" % str(e))
                    self.set_state(DevState.FAULT)
                    return

                # Start motion: assume motor move command starts motion asynchronously
                try:
                    dp_x.command_inout('move')
                    dp_y.command_inout('move')
                except Exception as e:
                    self.error_stream("Failed to start motor move: %s" % str(e))
                    self.set_state(DevState.FAULT)
                    return

                # Poll until both motors are not MOVING
                while True:
                    try:
                        sx_state = dp_x.state()
                        sy_state = dp_y.state()
                    except Exception as e:
                        self.error_stream("Failed to read motor state: %s" % str(e))
                        self.set_state(DevState.FAULT)
                        return

                    if sx_state == DevState.MOVING or sy_state == DevState.MOVING:
                        # If either motor is in FAULT, abort
                        if sx_state == DevState.FAULT or sy_state == DevState.FAULT:
                            self.error_stream("Motor fault encountered, stopping scan")
                            self.set_state(DevState.FAULT)
                            return
                        time.sleep(0.01)
                        continue
                    else:
                        break

            self.info_stream("Scan finished successfully")
            self.set_state(DevState.ON)

        except Exception as e:
            self.error_stream("Unhandled exception during scan: %s" % str(e))
            self.set_state(DevState.FAULT)
            return

    def _compute_optimal_order(self, pts, start):
        """
        Compute an order (list of indices) that minimizes travel distance from 'start'
        through all pts (no return to start). Uses brute-force for small N (<=8) and
        nearest-neighbor + 2-opt for larger N.
        """
        pts = np.asarray(pts, dtype=float)
        n = 0 if pts.size == 0 else pts.shape[0]
        if n == 0:
            return []

        start = (float(start[0]), float(start[1]))

        def dist(a, b):
            return math.hypot(a[0] - b[0], a[1] - b[1])

        indices = list(range(n))

        # Brute force for small n
        if n <= 8:
            best_order = None
            best_len = float("inf")
            for perm in itertools.permutations(indices):
                total = dist(start, pts[perm[0]])
                for i in range(n - 1):
                    total += dist(pts[perm[i]], pts[perm[i + 1]])
                if total < best_len:
                    best_len = total
                    best_order = list(perm)
            return best_order

        # Nearest neighbor
        unvisited = set(indices)
        order = []
        current = start
        while unvisited:
            next_idx = min(unvisited, key=lambda i: dist(current, pts[i]))
            order.append(next_idx)
            unvisited.remove(next_idx)
            current = pts[next_idx]

        # 2-opt improvement (keep start fixed as the initial predecessor)
        def route_length(ordr):
            total = dist(start, pts[ordr[0]])
            for i in range(len(ordr) - 1):
                total += dist(pts[ordr[i]], pts[ordr[i + 1]])
            return total

        improved = True
        max_iter = 500
        it = 0
        while improved and it < max_iter:
            improved = False
            it += 1
            for i in range(0, n - 2):
                for j in range(i + 1, n - 1):
                    new_order = order[:i + 1] + list(reversed(order[i + 1:j + 1])) + order[j + 1:]
                    if route_length(new_order) + 1e-12 < route_length(order):
                        order = new_order
                        improved = True
            if not improved:
                break

        return order


if __name__ == "__main__":
    RandomScanDevice.run_server()