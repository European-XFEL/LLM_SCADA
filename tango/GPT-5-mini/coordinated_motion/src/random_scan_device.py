"""RandomScanDevice Tango server.

The device generates random scan points within configurable x/y limits,
computes the optimal visiting order starting from the current motor
position, and executes the scan against two external motor devices.
"""

from __future__ import annotations

import math
import random
import threading
import time
from typing import Sequence

import tango
from tango.server import Device, attribute, command, device_property


Point = tuple[float, float]


def euclidean(a: Point, b: Point) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def path_cost(start: Point, points: Sequence[Point]) -> float:
    cost = 0.0
    prev = start
    for point in points:
        cost += euclidean(prev, point)
        prev = point
    return cost


def solve_optimal_scan_route(start: Point, points: Sequence[Point]) -> tuple[list[Point], float]:
    """Return the minimum-cost path visiting all points exactly once.

    The implementation uses exact dynamic programming (Held-Karp) and is
    suitable for the small point counts typical for this scan device.
    """

    ordered = list(points)
    if not ordered:
        return [], 0.0

    n = len(ordered)
    if n == 1:
        return ordered[:], euclidean(start, ordered[0])

    full_mask = (1 << n) - 1
    inf = float("inf")
    dp = [[inf] * n for _ in range(1 << n)]
    parent = [[-1] * n for _ in range(1 << n)]

    dist_from_start = [euclidean(start, p) for p in ordered]
    dist = [[euclidean(ordered[i], ordered[j]) for j in range(n)] for i in range(n)]

    for i in range(n):
        dp[1 << i][i] = dist_from_start[i]

    for mask in range(1 << n):
        for last in range(n):
            cur = dp[mask][last]
            if cur == inf:
                continue
            remaining = full_mask ^ mask
            while remaining:
                bit = remaining & -remaining
                nxt = bit.bit_length() - 1
                new_mask = mask | bit
                new_cost = cur + dist[last][nxt]
                if new_cost < dp[new_mask][nxt]:
                    dp[new_mask][nxt] = new_cost
                    parent[new_mask][nxt] = last
                remaining ^= bit

    end = min(range(n), key=lambda i: (dp[full_mask][i], i))
    best_cost = dp[full_mask][end]

    rev_indices = [end]
    mask = full_mask
    last = end
    while True:
        prev = parent[mask][last]
        if prev == -1:
            break
        mask ^= 1 << last
        last = prev
        rev_indices.append(last)
    rev_indices.reverse()

    return [ordered[i] for i in rev_indices], best_cost


class RandomScanDevice(Device):
    """Tango device that scans two motors over a set of random points."""

    motor_x_name = device_property(dtype=str)
    motor_y_name = device_property(dtype=str)
    x_min = device_property(dtype=float)
    x_max = device_property(dtype=float)
    y_min = device_property(dtype=float)
    y_max = device_property(dtype=float)

    pointCount = attribute(dtype=int, access=tango.AttrWriteType.READ_WRITE)

    def init_device(self):
        super().init_device()
        self._lock = threading.RLock()
        self._scan_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._point_count = 10
        self._last_generated_points: list[Point] = []
        self._last_route: list[Point] = []

        self._motor_x_name = self.motor_x_name or "test/motor/x"
        self._motor_y_name = self.motor_y_name or "test/motor/y"
        self._x_min = float(self.x_min) if self.x_min is not None else -1.0
        self._x_max = float(self.x_max) if self.x_max is not None else 1.0
        self._y_min = float(self.y_min) if self.y_min is not None else -1.0
        self._y_max = float(self.y_max) if self.y_max is not None else 1.0

        self._validate_limits()
        self.set_state(tango.DevState.ON)
        self.set_status("ACTIVE")

    def _validate_limits(self) -> None:
        if self._x_min >= self._x_max:
            raise ValueError("x_min must be strictly smaller than x_max")
        if self._y_min >= self._y_max:
            raise ValueError("y_min must be strictly smaller than y_max")

    def read_pointCount(self):
        return int(self._point_count)

    def write_pointCount(self, value):
        self._point_count = int(value)

    def is_start_allowed(self):
        return self.get_state() == tango.DevState.ON

    def is_reset_allowed(self):
        return self.get_state() == tango.DevState.FAULT

    @command()
    def reset(self):
        with self._lock:
            self._stop_event.set()
            self._scan_thread = None
            self.set_state(tango.DevState.ON)
            self.set_status("ACTIVE")

    @command()
    def start(self):
        with self._lock:
            if self._scan_thread and self._scan_thread.is_alive():
                raise RuntimeError("scan already running")
            self._stop_event.clear()
            self._scan_thread = threading.Thread(target=self._scan_worker, daemon=True)
            self._scan_thread.start()

    def _read_motor_position(self, proxy: tango.DeviceProxy) -> float:
        for attribute_name in ("position", "currentPosition", "targetPosition"):
            try:
                return float(proxy.read_attribute(attribute_name).value)
            except Exception:
                continue
        raise RuntimeError(f"{proxy.dev_name()} does not expose a readable position attribute")

    def _build_motor_proxy(self, device_name: str) -> tango.DeviceProxy:
        return tango.DeviceProxy(device_name)

    def _generate_random_points(self) -> list[Point]:
        count = max(0, int(self._point_count))
        return [
            (
                random.uniform(self._x_min, self._x_max),
                random.uniform(self._y_min, self._y_max),
            )
            for _ in range(count)
        ]

    def _scan_worker(self) -> None:
        try:
            self.set_state(tango.DevState.RUNNING)
            self.set_status("PROCESSING: generating points and calculating optimal route")

            points = self._generate_random_points()
            self._last_generated_points = points

            x_proxy = self._build_motor_proxy(self._motor_x_name)
            y_proxy = self._build_motor_proxy(self._motor_y_name)
            start = (self._read_motor_position(x_proxy), self._read_motor_position(y_proxy))

            route, _ = solve_optimal_scan_route(start, points)
            self._last_route = route

            self.set_state(tango.DevState.MOVING)
            self.set_status("MOVING: executing scan")

            for x, y in route:
                if self._stop_event.is_set():
                    break

                x_proxy.write_attribute("targetPosition", x)
                y_proxy.write_attribute("targetPosition", y)
                x_proxy.command_inout("move")
                y_proxy.command_inout("move")

                while True:
                    if self._stop_event.is_set():
                        break

                    x_state = x_proxy.state()
                    y_state = y_proxy.state()
                    if x_state == tango.DevState.FAULT or y_state == tango.DevState.FAULT:
                        raise RuntimeError("motor entered FAULT state")
                    if x_state != tango.DevState.MOVING and y_state != tango.DevState.MOVING:
                        break
                    time.sleep(0.01)

            self.set_state(tango.DevState.ON)
            self.set_status("ACTIVE")

        except Exception as exc:
            self.set_state(tango.DevState.FAULT)
            self.set_status(f"ERROR: {exc}")


if __name__ == "__main__":
    RandomScanDevice.run_server()
