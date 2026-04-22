I would like you to write me a Tango device server that 
implements an image processor that calculates and exposes the center of 
mass coordinates of the image, alongside their respective standard deviations.

The images are to be received through an image attribute from another device,
and are located at a read-only image attribute of another Tango device, accessed through a configured device name and attribute name. The device is then to imprint the center of 
mass location as a crosshair which span 1/10s of the image dimension on that 
axis. The altered image is then sent out using an image attribute.

You can find the Tango documentation here, and the links therein: 
https://tango-controls.readthedocs.io/projects/pytango/en/stable/

Use the best practices described therein. Create a single Python file 
for the device server, and another file which contains unit tests 
for the functionality you implement. For your test implement a
device server that produces the test images using a 2d Gaussian profile
and added noise, and a receiver device that receives the altered images. 
The test should check that the center of mass coordinates reasonably match 
the gaussian parameters, and that the imprinted crosshair corresponds to the 
evaluated center of mass coordinates.

Tango devices  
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