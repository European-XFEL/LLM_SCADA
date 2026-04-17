import time
import math
import random

import pytest
import tango
from tango.test_context import MultiDeviceTestContext

# import the module under test (assumes it's on PYTHONPATH or same folder)
import random_scan_device as rsd
from random_scan_device import compute_optimal_path


# --- Simulated Motor device for tests ---
from tango.server import Device, attribute, command


class SimulatedMotor(Device):
    """
    Motor simulator exposing:
      - targetPosition attribute (read/write)
      - move() command: sets state to MOVING, waits simulated travel time, sets state to ON
    """

    targetPosition = attribute(dtype=float)

    def init_device(self):
        Device.init_device(self)
        self._pos = 0.0
        self._target = 0.0
        self._velocity = 1.0  # units per second
        try:
            self.set_state(tango.DevState.ON)
        except Exception:
            pass
        self._move_lock = False

    def read_targetPosition(self):
        return float(self._target)

    def write_targetPosition(self, value):
        self._target = float(value)

    @command()
    def move(self):
        # spawn worker thread to simulate motion asynchronously
        if getattr(self, "_move_lock", False):
            # already moving
            return

        def _do():
            try:
                self._move_lock = True
                self.set_state(tango.DevState.MOVING)
                dist = abs(self._target - self._pos)
                # travel time proportional to distance / velocity, add small jitter
                t = dist / max(1e-6, self._velocity)
                # minimal sleep to simulate tiny moves
                time.sleep(max(0.001, t))
                self._pos = self._target
                self.set_state(tango.DevState.ON)
            except Exception:
                try:
                    self.set_state(tango.DevState.FAULT)
                except Exception:
                    pass
            finally:
                self._move_lock = False

        import threading

        thr = threading.Thread(target=_do, daemon=True)
        thr.start()


# --- Tests ---


def test_scan_device_completes():
    devices_info = [
        {"class": SimulatedMotor, "devices": [{"name": "test/motor/x"}, {"name": "test/motor/y"}]},
        {"class": rsd.RandomScanDevice, "devices": [{"name": "test/scan/device"}]},
    ]

    with MultiDeviceTestContext(devices_info=devices_info) as context:
        motor_x = context.get_device("test/motor/x")
        motor_y = context.get_device("test/motor/y")
        scan = context.get_device("test/scan/device")

        # configure scan small and deterministic
        scan.pointCount = 5
        # start the scan
        scan.start()

        # Wait until scan is not in MOVING state (it will show MOVING while executing)
        # allow up to a few seconds for the test
        timeout = time.time() + 5.0
        while scan.state() == tango.DevState.MOVING and time.time() < timeout:
            time.sleep(0.02)

        # allow a small additional time for finalization
        time.sleep(0.05)

        # final device state should be ON (idle)
        assert scan.state() == tango.DevState.ON


def test_optimal_path_improves_naive_order():
    # Create a random point set
    random.seed(0)
    pts = [(random.uniform(-5, 5), random.uniform(-5, 5)) for _ in range(12)]

    # naive order (as generated)
    naive_order = list(range(len(pts)))
    naive_len = rsd.path_length(pts, naive_order)

    # compute optimized ordered point list
    ordered = compute_optimal_path(pts)
    # compute length of optimized order
    # compute index order from returned ordered points
    # build mapping: choose indices of points as matched
    # Because points could repeat we use a simple matching with consumed set
    rem = list(pts)
    actual_order = []
    for p in ordered:
        # find index of first matching remaining point
        for i, pr in enumerate(rem):
            if abs(pr[0] - p[0]) < 1e-9 and abs(pr[1] - p[1]) < 1e-9:
                actual_order.append(i)
                rem[i] = None
                break

    # fallback if mapping is imperfect; alternatively compute length directly from ordered
    optimized_len = 0.0
    for i in range(len(ordered) - 1):
        optimized_len += math.hypot(ordered[i][0] - ordered[i + 1][0], ordered[i][1] - ordered[i + 1][1])

    # The optimized length should be no longer than a naive ordering.
    assert optimized_len <= naive_len + 1e-9