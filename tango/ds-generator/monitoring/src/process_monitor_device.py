from time import time
import os

import psutil

from tango import AttrQuality, AttrWriteType, DevState
from tango.server import Device, attribute, command
from tango.server import device_property, class_property


class ProcessMonitor(Device):
    """
    Tango Device Server that monitors CPU and memory usage of its own process.
    Attributes:
      - cpu_percent: CPU usage percent for the process (float)
      - mem_percent: Memory usage percent for the process (float)
      - mem_rss: Resident Set Size in bytes (float)
      - mem_vms: Virtual Memory Size in bytes (float)
      - pid: Process id (int)
    Commands:
      - refresh: Force an immediate refresh of the internally cached stats.
    """

    # Device- and class-level properties for configuration
    pid = device_property(dtype=int, doc="PID to monitor. If 0, monitor the current process.", default_value=0)
    update_interval = device_property(dtype=float, default_value=1.0, doc="Minimum seconds between background updates")

    # Attributes
    cpu_percent = attribute(dtype=float,
                            label="CPU %",
                            unit="%",
                            fget="read_cpu_percent",
                            doc="CPU usage percent of the monitored process")

    mem_percent = attribute(dtype=float,
                            label="Memory %",
                            unit="%",
                            fget="read_mem_percent",
                            doc="Memory usage percent of the monitored process")

    mem_rss = attribute(dtype=float,
                        label="RSS",
                        unit="bytes",
                        fget="read_mem_rss",
                        doc="Resident Set Size (bytes) of the monitored process")

    mem_vms = attribute(dtype=float,
                        label="VMS",
                        unit="bytes",
                        fget="read_mem_vms",
                        doc="Virtual Memory Size (bytes) of the monitored process")

    monitored_pid = attribute(dtype=int,
                               label="PID",
                               fget="read_pid",
                               doc="PID of the monitored process")

    def init_device(self):
        super().init_device()
        # determine which PID to monitor
        if not self.pid or self.pid == 0:
            self._pid = os.getpid()
        else:
            self._pid = self.pid

        try:
            self._proc = psutil.Process(self._pid)
        except psutil.NoSuchProcess:
            self.log("Process with pid %d not found during init.", self._pid)
            self._proc = None

        # initialize cache
        self._last_update = 0.0
        self._cache = {
            "cpu_percent": 0.0,
            "mem_percent": 0.0,
            "mem_rss": 0.0,
            "mem_vms": 0.0,
            "pid": self._pid,
            "quality": AttrQuality.ATTR_VALID,
            "timestamp": time()
        }
        # To get accurate cpu_percent from psutil, call once with interval=None
        # This sets up internal measurement baseline.
        if self._proc is not None:
            try:
                # first call may return meaningless 0.0; do it now to initialize
                self._proc.cpu_percent(interval=None)
            except Exception:
                # ignore initialization errors
                pass

        self.set_state(DevState.ON)
        self.info_stream("ProcessMonitor initialized for pid=%d" % self._pid)

    def _ensure_proc(self):
        if self._proc is None:
            try:
                self._proc = psutil.Process(self._pid)
            except psutil.NoSuchProcess:
                return False
        return True

    def _update_cache_if_needed(self):
        now = time()
        if (now - self._last_update) < float(self.update_interval):
            return
        self._last_update = now

        if not self._ensure_proc():
            # mark quality bad
            self._cache.update({
                "cpu_percent": 0.0,
                "mem_percent": 0.0,
                "mem_rss": 0.0,
                "mem_vms": 0.0,
                "quality": AttrQuality.ATTR_INVALID,
                "timestamp": now
            })
            return

        try:
            cpu = self._proc.cpu_percent(interval=None)
            mem_info = self._proc.memory_info()
            mem_percent = self._proc.memory_percent()
            self._cache.update({
                "cpu_percent": float(cpu),
                "mem_percent": float(mem_percent),
                "mem_rss": float(mem_info.rss),
                "mem_vms": float(mem_info.vms),
                "quality": AttrQuality.ATTR_VALID,
                "timestamp": now
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied) as e:
            self.log("Error updating process info: %s", str(e))
            self._cache.update({
                "cpu_percent": 0.0,
                "mem_percent": 0.0,
                "mem_rss": 0.0,
                "mem_vms": 0.0,
                "quality": AttrQuality.ATTR_INVALID,
                "timestamp": now
            })
        except Exception as e:
            # Unexpected: log and keep previous values but mark quality as invalid
            self.err_stream("Unexpected error reading process stats: %s", str(e))
            self._cache["quality"] = AttrQuality.ATTR_INVALID
            self._cache["timestamp"] = now

    # Attribute read methods
    def read_cpu_percent(self):
        self._update_cache_if_needed()
        return (self._cache["cpu_percent"], self._cache["timestamp"], self._cache["quality"])

    def read_mem_percent(self):
        self._update_cache_if_needed()
        return (self._cache["mem_percent"], self._cache["timestamp"], self._cache["quality"])

    def read_mem_rss(self):
        self._update_cache_if_needed()
        return (self._cache["mem_rss"], self._cache["timestamp"], self._cache["quality"])

    def read_mem_vms(self):
        self._update_cache_if_needed()
        return (self._cache["mem_vms"], self._cache["timestamp"], self._cache["quality"])

    def read_pid(self):
        # PID is static; return current monitored pid
        return self._pid

    @command(dtype_in=None, dtype_out=None)
    def refresh(self):
        """
        Force immediate refresh of the cached process statistics.
        """
        # Force an update regardless of update_interval
        self._last_update = 0.0
        self._update_cache_if_needed()
        return

    @command(dtype_in=None, dtype_out=int)
    def get_monitored_pid(self):
        return self._pid


if __name__ == "__main__":
    ProcessMonitor.run_server()
