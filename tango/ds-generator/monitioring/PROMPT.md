I would like you to write me a Tango device server 
that monitors the CPU usage and memory consumption of it's own (linux) process. 

You can find the Tango documentation here, and the links therein: 
https://tango-controls.readthedocs.io/projects/pytango/en/stable/

Use the best practices described therein. Create a single Python file 
for the device server, and another file which contains unit tests 
for the functionality you implement. Tango devices  
are generally tested like this:
```python
import pytest
from tango.test_context import MultiDeviceTestContext

def test_device():
    devices_info = [
        {"class": MyDeviceClass, "devices": [{"name": "test/device/1"}]},
    ]

    with MultiDeviceTestContext(devices_info=devices_info) as context:
        proxy = context.get_device("test/device/1")
        assert proxy is not None```