II would like you to write me a Tango RandomScanDevice server that 
implements a random scan functionality on motion axes.  When "start" is clicked, 
it creates a user-configurable number of random locations between 
configurable x- and y- limits. It then calculates the optimum path to scan
all points, assuming motion sytems with a constant velocity. Finally, it 
performs the scan, controlling two motors. When idle or started, the 
device state is {ACTIVE}, when it's calculating, the state is {PROCESSING},
and when it's performing the scan, the state is {MOVING}.

The motors are individual devices in the distributed system. 
They have a common interface: a new position is set on the `targetPosition` 
float property, the motor is then issued a `move` command, which transitions 
it to the {MOVING} state, and the motor is done moving when it is not in 
the {MOVING} state anymore. If an error occurs the motor goes into an 
{ERROR} state. If this happens the scan is stopped, the device goes to 
{ERROR}, and it can be reset to {ACTIVE} using a `reset` command.

You can find the Pytango documentation here, and the links therein: 
https://tango-controls.readthedocs.io/projects/pytango/en/stable/

Use the best practices described therein. Create a single Python file 
for the RandomScanDevice, and another file which contains unit tests 
for the functionality you implement. For your test implement 2 simulated motors
with the above interface, and test that a scan completes, and also that an
optimal path is calculated.

Tango devices are generally tested like this:

```python
import pytest
from tango.test_context import MultiDeviceTestContext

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

        scan.pointCount = 5
        scan.start()

        while scan.state() == DevState.MOVING:
            time.sleep(0.05)

        assert scan.state() == DevState.ON```

Corrective prompt:

Please improve the implementation to better match the requirements and PyTango best practices. Make x/y scan limits configurable as Tango attributes or device properties, expose motor device names as configurable device properties instead of hard-coding them, and make the route calculation start from the current motor position rather than always from point index 0. Keep Tango-native states, but document the mapping clearly: treat `ON` as `{ACTIVE}` and `FAULT` as `{ERROR}`. Also strengthen the unit test for path quality so that it verifies true optimality for a small deterministic point set instead of only checking that the route is better than a naive order.
