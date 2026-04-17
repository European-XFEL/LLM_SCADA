import time
import pytest
from tango.test_context import MultiDeviceTestContext

# Import the class object from your device module
from process_monitor_device import ProcessMonitor


def test_device_basic_attributes():
    devices_info = [
        {"class": ProcessMonitor, "devices": [{"name": "test/process/1"}]},
    ]

    with MultiDeviceTestContext(devices_info=devices_info) as context:
        # get a proxy to the created device
        proxy = context.get_device("test/process/1")
        assert proxy is not None

        # give the background poller a little time to initialize and sample
        time.sleep(0.2)

        # Read attributes (names match those declared in the device)
        cpu_attr = proxy.read_attribute("CpuUsage")
        mem_pct_attr = proxy.read_attribute("MemoryPercent")
        mem_rss_attr = proxy.read_attribute("MemoryRSS")

        # DeviceProxy.read_attribute returns a DeviceAttribute; its value is in .value
        cpu = float(cpu_attr.value)
        mem_pct = float(mem_pct_attr.value)
        mem_rss = int(mem_rss_attr.value)

        # Basic sanity checks: cpu in 0..100, mem_pct 0..100, rss non-negative
        assert 0.0 <= cpu <= 100.0
        assert 0.0 <= mem_pct <= 100.0
        assert mem_rss >= 0

        # If you want, check that values change over time (non-deterministic)
        time.sleep(0.25)
        cpu2 = float(proxy.read_attribute("CpuUsage").value)
        assert isinstance(cpu2, float)