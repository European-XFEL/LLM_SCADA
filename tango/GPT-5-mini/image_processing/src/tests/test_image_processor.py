import numpy as np
import pytest
import tango
from tango.server import Device, attribute, device_property
from tango.test_context import MultiDeviceTestContext

from image_processor_ds import ImageCenterOfMassProcessor


class GaussianImageSource(Device):
    """
    Test source device: provides a stable cached 2D Gaussian + noise image.

    The image is generated once at init_device and then returned unchanged,
    ensuring that multiple reads during processing/testing are consistent.
    """

    width = device_property(dtype=int, default_value=160)
    height = device_property(dtype=int, default_value=120)

    amplitude = device_property(dtype=float, default_value=200.0)
    x0 = device_property(dtype=float, default_value=70.2)
    y0 = device_property(dtype=float, default_value=55.7)
    sigma_x = device_property(dtype=float, default_value=9.5)
    sigma_y = device_property(dtype=float, default_value=7.0)

    noise_std = device_property(dtype=float, default_value=2.0)
    seed = device_property(dtype=int, default_value=2026)

    image = attribute(
        dtype=np.float32,
        dformat=tango.AttrDataFormat.IMAGE,
        max_dim_x=8192,
        max_dim_y=8192,
        access=tango.AttrWriteType.READ,
        doc="Stable 2D Gaussian test image (cached) with additive noise.",
    )

    def init_device(self):
        super().init_device()
        self._rng = np.random.default_rng(int(self.seed))
        self._cached = self._generate_image()
        self.set_state(tango.DevState.ON)
        self.set_status("Gaussian source ready")

    def _generate_image(self) -> np.ndarray:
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

        g = a * np.exp(-(((X - x0) ** 2) / (2 * sx**2) + ((Y - y0) ** 2) / (2 * sy**2)))
        noise = self._rng.normal(loc=0.0, scale=float(self.noise_std), size=(h, w)).astype(np.float32)

        return (g.astype(np.float32) + noise).astype(np.float32)

    def read_image(self):
        return self._cached


class ReceiverDevice(Device):
    """
    Downstream receiver: reads the processed image from the processor and exposes it
    as its own IMAGE attribute (for an end-to-end test chain).
    """

    source_device_name = device_property(dtype=str)
    source_attribute_name = device_property(dtype=str, default_value="processed_image")

    received_image = attribute(
        dtype=np.float32,
        dformat=tango.AttrDataFormat.IMAGE,
        max_dim_x=8192,
        max_dim_y=8192,
        access=tango.AttrWriteType.READ,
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
        da = p.read_attribute(self.source_attribute_name)
        return np.asarray(da.value, dtype=np.float32)


def _assert_is_image_attribute(devproxy: tango.DeviceProxy, attr_name: str) -> None:
    info = devproxy.get_attribute_config(attr_name)
    assert info.data_format == tango.AttrDataFormat.IMAGE, f"{attr_name} is not IMAGE"
    assert info.max_dim_x > 0 and info.max_dim_y > 0, f"{attr_name} missing max dims"


def _expected_crosshair_indices(shape, com_x, com_y, span_fraction=0.1):
    h, w = shape
    cx = int(np.clip(int(np.rint(com_x)), 0, w - 1))
    cy = int(np.clip(int(np.rint(com_y)), 0, h - 1))

    half_h = max(1, int(np.rint((w * span_fraction) / 2.0)))
    half_v = max(1, int(np.rint((h * span_fraction) / 2.0)))

    x0 = max(0, cx - half_h)
    x1 = min(w - 1, cx + half_h)
    y0 = max(0, cy - half_v)
    y1 = min(h - 1, cy + half_v)

    return cx, cy, x0, x1, y0, y1


def test_end_to_end_com_and_crosshair_and_image_declarations():
    # Ground truth Gaussian parameters
    width, height = 160, 120
    x0, y0 = 70.2, 55.7
    sigma_x, sigma_y = 9.5, 7.0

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

        # Verify robust IMAGE attribute declarations on all three devices
        _assert_is_image_attribute(source, "image")
        _assert_is_image_attribute(proc, "processed_image")
        _assert_is_image_attribute(recv, "received_image")

        # Read processor scalar results
        com_x = float(proc.com_x)
        com_y = float(proc.com_y)
        std_x = float(proc.std_x)
        std_y = float(proc.std_y)

        # COM should match Gaussian center within tolerance (noise + discretization)
        assert abs(com_x - x0) < 1.0
        assert abs(com_y - y0) < 1.0

        # Std dev should be close-ish to sigma (window truncation + noise)
        assert abs(std_x - sigma_x) < 2.0
        assert abs(std_y - sigma_y) < 2.0

        # Read processed image from processor and receiver; shapes and values must match exactly
        processed_direct = np.asarray(proc.read_attribute("processed_image").value, dtype=np.float32)
        processed_received = np.asarray(recv.read_attribute("received_image").value, dtype=np.float32)

        assert processed_direct.shape == (height, width)
        assert processed_received.shape == (height, width)
        np.testing.assert_array_equal(processed_direct, processed_received)

        # Verify crosshair imprint aligns with COM (rounded) and span = 1/10 of dimensions
        cx, cy, x0i, x1i, y0i, y1i = _expected_crosshair_indices(
            processed_direct.shape, com_x, com_y, span_fraction=0.1
        )

        cross_val = processed_direct.max()

        # Horizontal segment at y=cy
        assert np.allclose(processed_direct[cy, x0i : x1i + 1], cross_val)
        # Vertical segment at x=cx
        assert np.allclose(processed_direct[y0i : y1i + 1, cx], cross_val)

        # Crosshair should not flood the whole image
        frac_at_max = float(np.mean(processed_direct == cross_val))
        assert frac_at_max < 0.2