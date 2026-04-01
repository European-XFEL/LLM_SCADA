import threading
import time
import math
import itertools

import numpy as np
import pytest

from tango import DevState, AttrWriteType
from tango.test_context import MultiDeviceTestContext
from tango.server import Device, attribute, command

from random_scan_device import RandomScanDevice


class SimulatedMotor(Device):
    """
    Simulated motor with a 'position' attribute, a 'targetPosition' attribute
    and a 'move' command. The move command starts an asynchronous motion thread,
    during which the device state is MOVING. On completion the state is ON.
    """

    position = attribute(
        label="Position",
        dtype=float,
        access=AttrWriteType.READ_WRITE,
        fget="read_position",
        fset="write_position",
    )

    targetPosition = attribute(
        label="TargetPosition",
        dtype=float,
        access=AttrWriteType.READ_WRITE,
        fget="read_target",
        fset="write_target",
    )

    def init_device(self):
        super().init_device()
        self._position = 0.0
        self._target = 0.0
        self._move_thread = None
        self._lock = threading.Lock()
        self.set_state(DevState.ON)
        self.set_status("SimulatedMotor ready")

    def read_position(self):
        return float(self._position)

    def write_position(self, v):
        self._position = float(v)

    def read_target(self):
        return float(self._target)

    def write_target(self, v):
        self._target = float(v)

    @command()
    def move(self):
        # Start asynchronous motion if not already moving.
        with self._lock:
            if self._move_thread is not None and self._move_thread.is_alive():
                # already moving; nothing to do
                return
            self._move_thread = threading.Thread(target=self._do_move, daemon=True)
            self._move_thread.start()

    def _do_move(self):
        self.set_state(DevState.MOVING)
        start = float(self._position)
        target = float(self._target)
        dist = abs(target - start)
        speed = 5.0  # units per second (reasonable for tests)
        if dist <= 1e-9:
            time.sleep(0.01)
            self._position = target
            self.set_state(DevState.ON)
            return
        duration = dist / speed
        t0 = time.time()
        while True:
            elapsed = time.time() - t0
            if elapsed >= duration:
                break
            frac = elapsed / duration
            self._position = start + (target - start) * frac
            time.sleep(0.01)
        self._position = target
        self.set_state(DevState.ON)

    @command()
    def reset(self):
        self.set_state(DevState.ON)


def _length_from_start(start, ordered_pts):
    if len(ordered_pts) == 0:
        return 0.0
    total = math.hypot(start[0] - ordered_pts[0][0], start[1] - ordered_pts[0][1])
    for i in range(len(ordered_pts) - 1):
        total += math.hypot(ordered_pts[i][0] - ordered_pts[i + 1][0],
                            ordered_pts[i][1] - ordered_pts[i + 1][1])
    return total


def _brute_force_optimal_length(start, points):
    n = len(points)
    if n == 0:
        return 0.0
    best = float("inf")
    for perm in itertools.permutations(range(n)):
        total = math.hypot(start[0] - points[perm[0]][0], start[1] - points[perm[0]][1])
        for i in range(n - 1):
            total += math.hypot(points[perm[i]][0] - points[perm[i + 1]][0],
                                points[perm[i]][1] - points[perm[i + 1]][1])
        if total < best:
            best = total
    return best


def _read_attr(proxy, name):
    """
    Robust attribute read helper for DeviceProxy returned by MultiDeviceTestContext.
    """
    try:
        val = proxy.read_attribute(name)
        # PyTango returns an object with a .value property for attributes
        if hasattr(val, "value"):
            return np.array(val.value)
        return np.array(val)
    except Exception:
        # Fall back to attribute-style access if available
        try:
            val = getattr(proxy, name)
            return np.array(val)
        except Exception:
            raise


def test_scan_device():
    devices_info = [
        {"class": SimulatedMotor, "devices": [{"name": "test/motor/x"}]},
        {"class": SimulatedMotor, "devices": [{"name": "test/motor/y"}]},
        {"class": RandomScanDevice, "devices": [{"name": "test/scan/device"}]},
    ]

    with MultiDeviceTestContext(devices_info=devices_info) as context:
        motor_x = context.get_device("test/motor/x")
        motor_y = context.get_device("test/motor/y")
        scan = context.get_device("test/scan/device")

        # Configure a small scan for a quick test
        scan.pointCount = 5
        # Optionally set bounds (defaults are fine)
        scan.x_min = -5.0
        scan.x_max = 5.0
        scan.y_min = -5.0
        scan.y_max = 5.0

        # Start the scan asynchronously
        scan.start()

        # Wait until scanning completes (not MOVING nor RUNNING)
        # first wait until processing/moving is over
        while scan.state() == DevState.MOVING or scan.state() == DevState.RUNNING:
            time.sleep(0.05)

        assert scan.state() == DevState.ON

        # Read generated points, startPosition and route
        points = _read_attr(scan, "points")
        route = _read_attr(scan, "route")
        start_pos_arr = _read_attr(scan, "startPosition")
        # startPosition may be 1x2 array or flattened
        if start_pos_arr.size == 0:
            start_pos = (0.0, 0.0)
        else:
            start_pos = (float(start_pos_arr.flat[0]), float(start_pos_arr.flat[1]))

        assert points.shape[0] == 5
        assert route.shape[0] == 5

        # Convert route and points to list of tuples for length computations
        pts_list = [tuple(row) for row in points.tolist()]
        route_list = [tuple(row) for row in route.tolist()]

        route_len = _length_from_start(start_pos, route_list)
        brute_len = _brute_force_optimal_length(start_pos, pts_list)

        # They should be (numerically) identical because algorithm uses brute force for small N
        assert abs(route_len - brute_len) < 1e-8

        # Also verify the motors ended on the last route point
        final_expected = route_list[-1]
        # Read motor positions
        mx_pos = float(motor_x.read_attribute("position").value)
        my_pos = float(motor_y.read_attribute("position").value)
        assert abs(mx_pos - final_expected[0]) < 1e-6
        assert abs(my_pos - final_expected[1]) < 1e-6