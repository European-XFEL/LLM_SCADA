import numpy as np
import pytest
import tango
from tango.server import Device, attribute, device_property
from tango.test_context import MultiDeviceTestContext

from image_processor_ds import (
    ImageCenterOfMassProcessor,
    _compute_center_of_mass_and_std,
)


class GaussianImageSource(Device):
    """
    Test image source: produces a 2D Gaussian + noise on a read-only image attribute.
    """

    width = device_property(dtype=int, default_value=128)
    height = device_property(dtype=int, default_value=96)

    amplitude = device_property(dtype=float, default_value=100.0)
    x0 = device_property(dtype=float, default_value=60.5)
    y0 = device_property(dtype=float, default_value=40.5)
    sigma_x = device_property(dtype=float, default_value=8.0)
    sigma_y = device_property(dtype=float, default_value=6.0)

    noise_std = device_property(dtype=float, default_value=1.5)
    seed = device_property(dtype=int, default_value=12345)

    image = attribute(
        dtype=np.float32,
        max_dim_x=8192,
        max_dim_y=8192,
        doc="2D Gaussian test image with additive noise.",
    )

    def init_device(self):
        super().init_device()
        self._rng = np.random.default_rng(int(self.seed))
        self.set_state(tango.DevState.ON)
        self.set_status("Gaussian source ready")

    def read_image(self):
        w = int(self.width)
        h = int(self.height)

        xs = np.arange(w, dtype=np.float32)
        ys = np.arange(h, dtype=np.float32)
        X, Y = np.meshgrid(xs, ys)

        a = float(self.amplitude)
        x0 = float(self.x0)
        y0 = float(self.y0)
        sx = float(self.sigma_x)
        sy = float(self.sigma_y)

        # Gaussian
        g = a * np.exp(-(((X - x0) ** 2) / (2 * sx**2) + ((Y - y0) ** 2) / (2 * sy**2)))

        # Noise
        nstd = float(self.noise_std)
        noise = self._rng.normal(loc=0.0, scale=nstd, size=(h, w)).astype(np.float32)

        img = g.astype(np.float32) + noise
        return img


class ReceiverDevice(Device):
    """
    Test receiver: reads the processed image from the processor device.
    This mimics a downstream consumer device without requiring events.
    """

    source_device_name = device_property(dtype=str)
    source_attribute_name = device_property(dtype=str, default_value="processed_image")

    received_image = attribute(
        dtype=np.float32,
        max_dim_x=8192,
        max_dim_y=8192,
        doc="Image read from the upstream processor's processed_image attribute.",
    )

    def init_device(self):
        super().init_device()
        self._proxy = None
        self.set_state(tango.DevState.ON)
        self.set_status("Receiver ready")

    def _get_proxy(self):
        if self._proxy is None:
            self._proxy = tango.DeviceProxy(self.source_device_name)
        return self._proxy

    def read_received_image(self):
        p = self._get_proxy()
        attr = p.read_attribute(self.source_attribute_name)
        return np.asarray(attr.value, dtype=np.float32)


def _expected_crosshair_indices(shape, com_x, com_y, span_fraction=0.1):
    h, w = shape
    cx = int(np.clip(int(np.rint(com_x)), 0, w - 1))
    cy = int(np.clip(int(np.rint(com_y)), 0, h - 1))

    half_hlen = max(1, int(np.rint((w * span_fraction) / 2.0)))
    half_vlen = max(1, int(np.rint((h * span_fraction) / 2.0)))

    x0 = max(0, cx - half_hlen)
    x1 = min(w - 1, cx + half_hlen)

    y0 = max(0, cy - half_vlen)
    y1 = min(h - 1, cy + half_vlen)

    return cx, cy, x0, x1, y0, y1


def test_center_of_mass_and_crosshair_end_to_end():
    # Ground-truth Gaussian parameters
    width = 160
    height = 120
    x0 = 70.2
    y0 = 55.7
    sigma_x = 9.5
    sigma_y = 7.0

    devices_info = [
        {
            "class": GaussianImageSource,
            "devices": [
                {
                    "name": "test/source/1",
                    "properties": {
                        "width": width,
                        "height": height,
                        "amplitude": 200.0,
                        "x0": x0,
                        "y0": y0,
                        "sigma_x": sigma_x,
                        "sigma_y": sigma_y,
                        "noise_std": 2.0,
                        "seed": 2026,
                    },
                }
            ],
        },
        {
            "class": ImageCenterOfMassProcessor,
            "devices": [
                {
                    "name": "test/processor/1",
                    "properties": {
                        "input_device_name": "test/source/1",
                        "input_attribute_name": "image",
                    },
                }
            ],
        },
        {
            "class": ReceiverDevice,
            "devices": [
                {
                    "name": "test/receiver/1",
                    "properties": {
                        "source_device_name": "test/processor/1",
                        "source_attribute_name": "processed_image",
                    },
                }
            ],
        },
    ]

    with MultiDeviceTestContext(devices_info, process=True) as context:
        source = context.get_device("test/source/1")
        proc = context.get_device("test/processor/1")
        recv = context.get_device("test/receiver/1")

        assert source is not None
        assert proc is not None
        assert recv is not None

        # Read computed COM from processor
        com_x = float(proc.com_x)
        com_y = float(proc.com_y)
        std_x = float(proc.std_x)
        std_y = float(proc.std_y)

        # The COM should match the Gaussian center within a small tolerance.
        # Tolerance is a bit looser due to noise + discretization.
        assert abs(com_x - x0) < 1.0
        assert abs(com_y - y0) < 1.0

        # Std dev should be in the rough neighborhood of sigma_x/y.
        # Note: Gaussian sigma and measured std dev can differ slightly due to truncation window & noise.
        assert abs(std_x - sigma_x) < 2.0
        assert abs(std_y - sigma_y) < 2.0

        # Read processed image directly and via receiver (should match)
        processed_direct = np.asarray(proc.processed_image, dtype=np.float32)
        processed_received = np.asarray(recv.received_image, dtype=np.float32)

        assert processed_direct.shape == (height, width)
        assert processed_received.shape == (height, width)
        np.testing.assert_allclose(processed_direct, processed_received, rtol=0, atol=0)

        # Verify crosshair imprint corresponds to evaluated COM (rounded to nearest pixel)
        cx, cy, x0i, x1i, y0i, y1i = _expected_crosshair_indices(
            processed_direct.shape, com_x, com_y, span_fraction=0.1
        )

        # The crosshair pixels are set to a value strictly above original max,
        # so they should be among the maxima in the processed image.
        cross_val = processed_direct.max()

        # Horizontal line segment at y=cy
        horiz = processed_direct[cy, x0i : x1i + 1]
        assert np.allclose(horiz, cross_val)

        # Vertical line segment at x=cx
        vert = processed_direct[y0i : y1i + 1, cx]
        assert np.allclose(vert, cross_val)

        # Sanity: outside the crosshair, not *everything* should be at cross_val
        # (i.e., crosshair is not filling the image).
        frac_at_max = float(np.mean(processed_direct == cross_val))
        assert frac_at_max < 0.2  # should be a small fraction


def test_compute_center_of_mass_helper_matches_gaussian_no_noise():
    # A pure Gaussian without noise should yield COM extremely close to the configured center.
    width = 100
    height = 80
    x0 = 45.3
    y0 = 33.8
    sx = 6.2
    sy = 4.7
    amp = 100.0

    xs = np.arange(width, dtype=np.float64)
    ys = np.arange(height, dtype=np.float64)
    X, Y = np.meshgrid(xs, ys)

    img = amp * np.exp(-(((X - x0) ** 2) / (2 * sx**2) + ((Y - y0) ** 2) / (2 * sy**2)))

    res = _compute_center_of_mass_and_std(img)

    assert abs(res.com_x - x0) < 0.2
    assert abs(res.com_y - y0) < 0.2
    assert abs(res.std_x - sx) < 0.5
    assert abs(res.std_y - sy) < 0.5