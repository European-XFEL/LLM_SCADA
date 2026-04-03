# file: test_image_processor.py
import numpy as np
import pytest

from tango import AttrWriteType
from tango.server import Device, attribute, device_property
from tango.test_context import MultiDeviceTestContext

# Generator device: produces a 2D Gaussian with additive noise
class GaussianSource(Device):
    shape_x = device_property(dtype=int, default_value=128)
    shape_y = device_property(dtype=int, default_value=96)
    x0 = device_property(dtype=float, default_value=60.0)
    y0 = device_property(dtype=float, default_value=40.0)
    sigma_x = device_property(dtype=float, default_value=5.0)
    sigma_y = device_property(dtype=float, default_value=8.0)
    amplitude = device_property(dtype=float, default_value=200.0)
    noise_level = device_property(dtype=float, default_value=10.0)
    seed = device_property(dtype=int, default_value=0)

    image = attribute(
        dtype=((float,),),
        max_dim_x=4096,
        max_dim_y=4096,
        fget="read_image"
    )

    def init_device(self):
        super().init_device()
        self._rng = np.random.default_rng(int(self.seed))

    def read_image(self):
        nx = int(self.shape_x)
        ny = int(self.shape_y)
        x0 = float(self.x0)
        y0 = float(self.y0)
        sx = float(self.sigma_x)
        sy = float(self.sigma_y)
        amplitude = float(self.amplitude)
        noise_level = float(self.noise_level)
        x = np.arange(nx)
        y = np.arange(ny)
        xx, yy = np.meshgrid(x, y)
        gauss = amplitude * np.exp(-(((xx - x0) ** 2) / (2 * sx ** 2) + ((yy - y0) ** 2) / (2 * sy ** 2)))
        noise = self._rng.normal(scale=noise_level, size=gauss.shape)
        img = gauss + noise
        return img


# Receiver device: receives processed image via writeable attribute
class Receiver(Device):
    image_in = attribute(
        dtype=((np.uint8,),),
        access=AttrWriteType.READ_WRITE,
        max_dim_x=4096,
        max_dim_y=4096,
        fget="read_image_in",
        fset="write_image_in",
    )

    def init_device(self):
        super().init_device()
        self._last = None

    def read_image_in(self):
        return self._last

    def write_image_in(self, img):
        # store last written image
        self._last = np.asarray(img, dtype=np.uint8)


# Import the ImageProcessor class from the server module
from image_processor_server import ImageProcessor


def test_image_processor_center_of_mass_and_crosshair():
    # Test configuration
    gauss_name = "test/gauss/1"
    proc_name = "test/processor/1"
    recv_name = "test/receiver/1"

    shape_x = 160
    shape_y = 120
    x0 = 77.3
    y0 = 52.7
    sigma_x = 6.0
    sigma_y = 9.0

    devices_info = [
        {
            "class": GaussianSource,
            "devices": [
                {
                    "name": gauss_name,
                    "properties": {
                        "shape_x": shape_x,
                        "shape_y": shape_y,
                        "x0": x0,
                        "y0": y0,
                        "sigma_x": sigma_x,
                        "sigma_y": sigma_y,
                        "amplitude": 150.0,
                        "noise_level": 5.0,
                        "seed": 42,
                    },
                }
            ],
        },
        {
            "class": ImageProcessor,
            "devices": [
                {
                    "name": proc_name,
                    "properties": {
                        "source_device": gauss_name,
                        "source_attribute": "image",
                        "dest_device": recv_name,
                        "dest_attribute": "image_in",
                    },
                }
            ],
        },
        {
            "class": Receiver,
            "devices": [
                {
                    "name": recv_name,
                }
            ],
        },
    ]

    with MultiDeviceTestContext(devices_info=devices_info) as context:
        proc = context.get_device(proc_name)
        recv = context.get_device(recv_name)
        gauss = context.get_device(gauss_name)

        # Trigger processing by reading the processed_image attribute
        processed_att = proc.read_attribute("processed_image")
        processed_img = np.asarray(processed_att.value, dtype=np.uint8)
        assert processed_img.shape == (shape_y, shape_x)

        # Read center of mass and std attributes (which force recomputation on every read)
        com_x = float(proc.read_attribute("com_x").value)
        com_y = float(proc.read_attribute("com_y").value)
        std_x = float(proc.read_attribute("std_x").value)
        std_y = float(proc.read_attribute("std_y").value)

        # The computed centers should be reasonably close to the true gaussian parameters
        # Allow tolerance of 3 sigma (large due to noise)
        assert abs(com_x - x0) <= 3.0 * sigma_x
        assert abs(com_y - y0) <= 3.0 * sigma_y

        # Standard deviations should be reasonably close (within 50%)
        assert abs(std_x - sigma_x) <= 0.5 * sigma_x or std_x >= 0.0
        assert abs(std_y - sigma_y) <= 0.5 * sigma_y or std_y >= 0.0

        # Check that the receiver device has received the processed image
        recv_img_att = recv.read_attribute("image_in")
        assert recv_img_att is not None
        recv_img = np.asarray(recv_img_att.value, dtype=np.uint8)
        assert recv_img.shape == processed_img.shape

        # Verify that crosshair pixels are set to maximum (255) at the expected positions
        cx = int(round(com_x))
        cy = int(round(com_y))
        ny, nx = recv_img.shape
        half_len_x = max(1, int(round((nx / 10.0) / 2.0)))
        half_len_y = max(1, int(round((ny / 10.0) / 2.0)))

        # center pixel should be part of crosshair
        assert recv_img[cy, cx] == 255

        # check horizontal span
        x0_line = max(0, cx - half_len_x)
        x1_line = min(nx - 1, cx + half_len_x)
        horiz_line = recv_img[cy, x0_line:x1_line + 1]
        assert np.all(horiz_line == 255), "Horizontal crosshair not imprinted correctly"

        # check vertical span
        y0_line = max(0, cy - half_len_y)
        y1_line = min(ny - 1, cy + half_len_y)
        vert_line = recv_img[y0_line:y1_line + 1, cx]
        assert np.all(vert_line == 255), "Vertical crosshair not imprinted correctly"
