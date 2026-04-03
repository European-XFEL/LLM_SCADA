import pytest
from tango.test_context import MultiDeviceTestContext
from tango import AttrQuality

from process_monitor_device import ProcessMonitor
import time


def test_process_monitor_device():
    devices_info = [
        {"class": ProcessMonitor, "devices": [{"name": "test/process/1"}]},
    ]

    with MultiDeviceTestContext(devices_info=devices_info) as context:
        proxy = context.get_device("test/process/1")
        assert proxy is not None

        # Read PID attribute
        pid_attr = proxy.read_attribute("monitored_pid")
        assert pid_attr is not None
        pid = pid_attr.value
        assert isinstance(pid, int)
        assert pid > 0

        # Read CPU percent (should be a float)
        cpu_attr = proxy.read_attribute("cpu_percent")
        assert cpu_attr is not None
        cpu_val = cpu_attr.value
        assert isinstance(cpu_val, float) or isinstance(cpu_val, int)
        # quality should be present as well; read_attribute returns an AttributeValue object in test context
        # but we can call attribute_quality to check quality if available
        # The test ensures reasonable range
        assert 0.0 <= float(cpu_val) or float(cpu_val) >= 0.0

        # Read memory percent
        mem_attr = proxy.read_attribute("mem_percent")
        mem_val = mem_attr.value
        assert isinstance(mem_val, float) or isinstance(mem_val, int)
        assert 0.0 <= float(mem_val) or float(mem_val) >= 0.0

        # Read RSS and VMS
        rss_attr = proxy.read_attribute("mem_rss")
        vms_attr = proxy.read_attribute("mem_vms")
        rss = rss_attr.value
        vms = vms_attr.value
        assert isinstance(rss, float) or isinstance(rss, int)
        assert isinstance(vms, float) or isinstance(vms, int)
        assert rss >= 0
        assert vms >= 0

        # Call refresh command and ensure it completes
        proxy.refresh()
        # After refresh, read again
        cpu_attr2 = proxy.read_attribute("cpu_percent")
        assert cpu_attr2 is not None
        assert isinstance(cpu_attr2.value, float) or isinstance(cpu_attr2.value, int)