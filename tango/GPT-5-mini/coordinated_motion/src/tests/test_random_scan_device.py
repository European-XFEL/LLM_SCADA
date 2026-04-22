from __future__ import annotations

import math
import random
import time
from itertools import permutations

import pytest
import tango
from tango.server import Device, attribute, command
from tango.test_context import MultiDeviceTestContext

from random_scan_device import RandomScanDevice, path_cost, solve_optimal_scan_route


class SimulatedMotor(Device):
    """A tiny motor simulator for Tango tests."""

    targetPosition = attribute(dtype=float, access=tango.AttrWriteType.READ_WRITE)
    position = attribute(dtype=float, access=tango.AttrWriteType.READ_WRITE)

    def init_device(self):
        super().init_device()
        self._target_position = 0.0
        self._position = 0.0
        self._velocity = 5.0
        self._move_generation = 0
        self.set_state(tango.DevState.ON)
        self.set_status("READY")

    def read_targetPosition(self):
        return self._target_position

    def write_targetPosition(self, value):
        self._target_position = float(value)

    def read_position(self):
        return self._position

    def write_position(self, value):
        self._position = float(value)
        self._target_position = float(value)

    @command()
    def move(self):
        self._move_generation += 1
        generation = self._move_generation

        def worker():
            try:
                self.set_state(tango.DevState.MOVING)
                self.set_status("MOVING")
                travel = abs(self._target_position - self._position) / max(self._velocity, 1e-9)
                travel = max(travel, 0.01)
                time.sleep(travel)
                if generation != self._move_generation:
                    return
                self._position = self._target_position
                self.set_state(tango.DevState.ON)
                self.set_status("READY")
            except Exception:
                self.set_state(tango.DevState.FAULT)
                self.set_status("ERROR")

        import threading

        threading.Thread(target=worker, daemon=True).start()


def brute_force_optimal_cost(start, points):
    return min(path_cost(start, perm) for perm in permutations(points))


def test_scan_device_completes():
    devices_info = [
        {
            "class": SimulatedMotor,
            "devices": [
                {"name": "test/motor/x"},
                {"name": "test/motor/y"},
            ],
        },
        {
            "class": RandomScanDevice,
            "devices": [
                {
                    "name": "test/scan/device",
                    "properties": {
                        "motor_x_name": "test/motor/x",
                        "motor_y_name": "test/motor/y",
                        "x_min": "-2.0",
                        "x_max": "2.0",
                        "y_min": "-2.0",
                        "y_max": "2.0",
                    },
                }
            ],
        },
    ]

    with MultiDeviceTestContext(devices_info=devices_info) as context:
        motor_x = context.get_device("test/motor/x")
        motor_y = context.get_device("test/motor/y")
        scan = context.get_device("test/scan/device")

        # Non-trivial current motor positions, so the route must start from here.
        motor_x.position = 3.0
        motor_y.position = -1.5

        scan.pointCount = 6
        scan.start()

        deadline = time.time() + 10.0
        while True:
            state = scan.state()
            if state in (tango.DevState.ON, tango.DevState.FAULT):
                break
            if time.time() >= deadline:
                pytest.fail(f"scan did not finish, current state={state}")
            time.sleep(0.02)

        assert scan.state() == tango.DevState.ON
        assert motor_x.state() == tango.DevState.ON
        assert motor_y.state() == tango.DevState.ON


def test_optimal_route_is_truly_optimal_for_small_deterministic_set():
    start = (0.0, 0.0)
    points = [
        (2.0, 1.0),
        (-1.0, 3.0),
        (4.0, 0.0),
        (1.0, -2.0),
    ]

    ordered, cost = solve_optimal_scan_route(start, points)
    optimal_cost = brute_force_optimal_cost(start, points)

    assert len(ordered) == len(points)
    assert sorted(ordered) == sorted(points)
    assert cost == pytest.approx(optimal_cost)
    assert path_cost(start, ordered) == pytest.approx(optimal_cost)
