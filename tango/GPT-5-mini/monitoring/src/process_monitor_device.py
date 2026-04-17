"""
ProcessMonitor Tango device server
---------------------------------

Monitors *this process* CPU usage and memory utilization.

Attributes:
 - CpuUsage      (DevDouble)  : CPU percentage (0-100)
 - MemoryPercent (DevDouble)  : memory percentage used by this process
 - MemoryRSS     (DevULong)   : resident set size in bytes

Device property:
 - PollPeriodMs  (DevLong)    : polling interval in milliseconds (default 1000)

Implementation notes:
 - Uses a background thread that periodically samples psutil.Process(...)
   and stores values in a thread-safe manner.
 - The thread initializes psutil.cpu_percent() once (first value meaningless),
   then sleepers and samples at the chosen period (psutil docs recommend this).
 - On device deletion the thread is cleanly stopped.
 - Requires `psutil` and `pytango` installed.
Reference: PyTango high-level server API and testing helpers. :contentReference[oaicite:1]{index=1}
"""

from __future__ import annotations
import os
import threading
import time
import typing as t

try:
    import psutil
except Exception as exc:
    raise RuntimeError("This device server requires the 'psutil' package. "
                       "Install with `pip install psutil`.") from exc

from tango.server import Device, device_property, attribute, run, DevState


class ProcessMonitor(Device):
    # Device property: polling interval in milliseconds
    PollPeriodMs = device_property(dtype=int, default_value=1000)

    # Exposed attributes (explicit names to avoid name-mapping surprises)
    @attribute(name="CpuUsage", dtype=float)
    def cpu_usage(self) -> float:
        """Return last sampled CPU usage percentage (0-100)."""
        with self._lock:
            return float(self._cpu_percent)

    @attribute(name="MemoryPercent", dtype=float)
    def memory_percent(self) -> float:
        """Return last sampled process memory percent (0-100)."""
        with self._lock:
            return float(self._memory_percent)

    @attribute(name="MemoryRSS", dtype=int)
    def memory_rss(self) -> int:
        """Return last sampled RSS in bytes (resident set size)."""
        with self._lock:
            return int(self._memory_rss)

    def init_device(self) -> None:
        super().init_device()
        self.set_state(DevState.ON)
        self.set_status("ProcessMonitor initialized.")

        self._lock = threading.RLock()
        self._stop_event = threading.Event()

        # internal measurements
        self._cpu_percent: float = 0.0
        self._memory_percent: float = 0.0
        self._memory_rss: int = 0

        # psutil Process for the current PID
        self._proc = psutil.Process(os.getpid())

        # Poll period in seconds derived from device property
        try:
            poll_ms = int(self.PollPeriodMs or 1000)
        except Exception:
            poll_ms = 1000
        self._poll_period_s = max(0.05, poll_ms / 1000.0)  # at least 50ms

        # Start poller thread
        self._poller = threading.Thread(target=self._poller_loop, daemon=True)
        self._log("Starting process monitor poller (period: %s s)" % self._poll_period_s)
        # Initialize cpu_percent (first call returns meaningless 0.0 per psutil docs)
        try:
            self._proc.cpu_percent(interval=None)
        except Exception:
            # ignore: some platforms may fail on first call; we'll handle in loop
            pass
        self._poller.start()

    def delete_device(self) -> None:
        """Stop poller and clean up."""
        self._log("Stopping process monitor poller.")
        self._stop_event.set()
        if hasattr(self, "_poller") and self._poller.is_alive():
            self._poller.join(timeout=2.0)
        super().delete_device()

    def _poller_loop(self) -> None:
        """Background loop that samples psutil periodically."""
        # Note: psutil.cpu_percent(None) compares to the last call, so we call it once
        # (see init_device). After that, regular calls with interval=None are non-blocking
        # and return the percent over the elapsed time since last call.
        while not self._stop_event.is_set():
            try:
                # sample CPU percent (non-blocking; uses internal delta)
                cpu = self._proc.cpu_percent(interval=None)
                mem_info = self._proc.memory_info()
                mem_percent = self._proc.memory_percent()

                with self._lock:
                    # store values
                    self._cpu_percent = float(cpu)
                    self._memory_percent = float(mem_percent)
                    # memory_info().rss is resident set (bytes)
                    self._memory_rss = int(getattr(mem_info, "rss", 0))
            except Exception as e:
                # Don't crash the poller thread; record status and continue
                self.error(f"Exception in poller loop: {e}")
            # sleep with early wakeup support
            if self._stop_event.wait(self._poll_period_s):
                break

    # convenience logging wrapper
    def _log(self, msg: str) -> None:
        try:
            self.info(msg)
        except Exception:
            # fallback to print if logging not available (e.g., in some test contexts)
            print(msg)


if __name__ == "__main__":
    # Launch the device server standalone: the class name becomes the Tango class
    ProcessMonitor.run_server()