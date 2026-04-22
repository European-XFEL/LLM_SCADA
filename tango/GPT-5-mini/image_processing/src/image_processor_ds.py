"""
image_processor_ds.py

A PyTango device server that:
- Reads a 2D image from another Tango device's (read-only) image attribute.
- Computes center-of-mass (x, y) and their standard deviations (sigma_x, sigma_y).
- Imprints a crosshair at the center-of-mass location. The crosshair spans 1/10 of the
  image dimension on each axis (horizontal length = width/10, vertical length = height/10).
- Exposes the processed (annotated) image as an output image attribute.

Best-practice notes:
- Uses tango.server high-level API (TEP1).
- Device properties configure upstream device name and attribute name.
- Read methods do not mutate external devices; output is provided via attributes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np
import tango
from tango import DevFailed
from tango.server import Device, attribute, device_property, run


@dataclass(frozen=True)
class COMResult:
    com_x: float
    com_y: float
    std_x: float
    std_y: float


def _compute_center_of_mass_and_std(image: np.ndarray) -> COMResult:
    """
    Compute center of mass and standard deviations along x and y
    using pixel values as non-negative weights.

    Coordinates:
      - x increases along columns (axis=1)
      - y increases along rows    (axis=0)

    Returns:
      COMResult(com_x, com_y, std_x, std_y)

    Raises:
      ValueError if image is not 2D or if total mass is not positive.
    """
    if image.ndim != 2:
        raise ValueError(f"Expected a 2D image, got shape={image.shape}")

    img = np.asarray(image, dtype=np.float64)

    # Ensure non-negative weights (common for intensity images).
    # If there are small negatives due to noise, clamp them to 0.
    w = np.clip(img, 0.0, None)

    total = float(w.sum())
    if not np.isfinite(total) or total <= 0.0:
        raise ValueError("Total image mass must be positive and finite.")

    h, wdt = w.shape
    ys = np.arange(h, dtype=np.float64)
    xs = np.arange(wdt, dtype=np.float64)

    # Weighted sums
    sum_y = float((w.sum(axis=1) * ys).sum())
    sum_x = float((w.sum(axis=0) * xs).sum())

    com_y = sum_y / total
    com_x = sum_x / total

    # Weighted variances
    # E[(x - mx)^2] = (sum over x of (x-mx)^2 * marginal_x) / total
    marginal_x = w.sum(axis=0)
    marginal_y = w.sum(axis=1)

    var_x = float(((xs - com_x) ** 2 * marginal_x).sum() / total)
    var_y = float(((ys - com_y) ** 2 * marginal_y).sum() / total)

    std_x = float(np.sqrt(max(var_x, 0.0)))
    std_y = float(np.sqrt(max(var_y, 0.0)))

    return COMResult(com_x=com_x, com_y=com_y, std_x=std_x, std_y=std_y)


def _imprint_crosshair(
    image: np.ndarray, com_x: float, com_y: float, span_fraction: float = 0.1
) -> np.ndarray:
    """
    Return a copy of image with a crosshair imprinted at (com_x, com_y).

    - Horizontal line length is (width * span_fraction)
    - Vertical line length is (height * span_fraction)
    - Center is rounded to nearest integer pixel.

    The crosshair pixels are set to a value larger than the original max
    to make it unambiguous in tests and downstream viewing.
    """
    if image.ndim != 2:
        raise ValueError("Crosshair imprint expects a 2D image.")

    img = np.asarray(image, dtype=np.float32)
    out = img.copy()

    h, wdt = out.shape
    if h == 0 or wdt == 0:
        return out

    cx = int(np.rint(com_x))
    cy = int(np.rint(com_y))

    # Clamp to valid pixel indices
    cx = int(np.clip(cx, 0, wdt - 1))
    cy = int(np.clip(cy, 0, h - 1))

    half_hlen = max(1, int(np.rint((wdt * span_fraction) / 2.0)))
    half_vlen = max(1, int(np.rint((h * span_fraction) / 2.0)))

    x0 = max(0, cx - half_hlen)
    x1 = min(wdt - 1, cx + half_hlen)

    y0 = max(0, cy - half_vlen)
    y1 = min(h - 1, cy + half_vlen)

    # Choose a strong value for the crosshair.
    # Add a small offset based on std to avoid ties with existing max.
    vmax = float(np.nanmax(out)) if np.isfinite(out).any() else 0.0
    vstd = float(np.nanstd(out)) if np.isfinite(out).any() else 0.0
    cross_val = np.float32(vmax + 5.0 * vstd + 1e-3)

    # Horizontal line at y=cy from x0..x1
    out[cy, x0 : x1 + 1] = cross_val
    # Vertical line at x=cx from y0..y1
    out[y0 : y1 + 1, cx] = cross_val

    return out


class ImageCenterOfMassProcessor(Device):
    """
    Image processor Tango device.

    Configure input image source via device properties:
      - InputDeviceName: Tango device name that provides the image attribute.
      - InputAttributeName: attribute name on that device (e.g., "image").

    Exposed attributes:
      - processed_image (image): annotated image with crosshair
      - com_x, com_y (float): center of mass coordinates in pixel units
      - std_x, std_y (float): standard deviations in pixel units
    """

    # Device properties
    input_device_name = device_property(dtype=str, doc="Upstream Tango device name.")
    input_attribute_name = device_property(
        dtype=str, doc="Upstream image attribute name (e.g., 'image')."
    )

    # Output image attribute
    processed_image = attribute(
        dtype=np.float32,
        max_dim_x=8192,
        max_dim_y=8192,
        doc="Annotated image with a crosshair at the computed center of mass.",
    )

    # Scalar attributes
    com_x = attribute(dtype=float, doc="Center of mass X coordinate (columns).")
    com_y = attribute(dtype=float, doc="Center of mass Y coordinate (rows).")
    std_x = attribute(dtype=float, doc="Weighted standard deviation along X.")
    std_y = attribute(dtype=float, doc="Weighted standard deviation along Y.")

    def init_device(self) -> None:
        super().init_device()
        self._proxy: Optional[tango.DeviceProxy] = None
        self._last_result: Optional[COMResult] = None
        self._last_processed: Optional[np.ndarray] = None
        self._last_raw_shape: Optional[Tuple[int, int]] = None

        # Validate properties early
        if not self.input_device_name or not self.input_attribute_name:
            self.set_state(tango.DevState.FAULT)
            self.set_status(
                "Missing required device properties: input_device_name and/or input_attribute_name"
            )
            return

        self.set_state(tango.DevState.ON)
        self.set_status("Ready")

    def _get_proxy(self) -> tango.DeviceProxy:
        if self._proxy is None:
            self._proxy = tango.DeviceProxy(self.input_device_name)
        return self._proxy

    def _read_input_image(self) -> np.ndarray:
        proxy = self._get_proxy()
        # Read attribute by name; expect a 2D image.
        attr = proxy.read_attribute(self.input_attribute_name)
        img = np.asarray(attr.value)
        if img.ndim != 2:
            raise ValueError(
                f"Upstream attribute '{self.input_attribute_name}' is not 2D: shape={img.shape}"
            )
        return img

    def _compute(self) -> Tuple[np.ndarray, COMResult]:
        raw = self._read_input_image()
        result = _compute_center_of_mass_and_std(raw)
        processed = _imprint_crosshair(raw, result.com_x, result.com_y, span_fraction=0.1)
        return processed, result

    def _compute_if_needed(self) -> None:
        """
        Compute and cache latest results. We keep it simple: recompute on each read.
        If you want rate limiting/polling later, this is the hook.
        """
        processed, result = self._compute()
        self._last_processed = processed
        self._last_result = result
        self._last_raw_shape = processed.shape

    # Attribute read methods
    def read_processed_image(self) -> np.ndarray:
        try:
            self._compute_if_needed()
            assert self._last_processed is not None
            return self._last_processed
        except (DevFailed, Exception) as e:
            self.set_state(tango.DevState.FAULT)
            self.set_status(f"Failed to compute processed image: {e}")
            raise

    def read_com_x(self) -> float:
        self._compute_if_needed()
        assert self._last_result is not None
        return self._last_result.com_x

    def read_com_y(self) -> float:
        self._compute_if_needed()
        assert self._last_result is not None
        return self._last_result.com_y

    def read_std_x(self) -> float:
        self._compute_if_needed()
        assert self._last_result is not None
        return self._last_result.std_x

    def read_std_y(self) -> float:
        self._compute_if_needed()
        assert self._last_result is not None
        return self._last_result.std_y


# Allow running as a device server directly.
if __name__ == "__main__":
    run((ImageCenterOfMassProcessor,))