"""
image_processor_ds.py

PyTango device server implementing an image processor that:
- reads a 2D image from an upstream device attribute (configured by properties),
- computes center-of-mass (COM) and standard deviations along x/y,
- imprints a crosshair at the COM location (spans 1/10 of image dimension on each axis),
- exposes processed image and COM/stddev attributes.

This file is meant to be imported by tests and may also be run directly as a DS.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np
import tango
from tango.server import Device, attribute, device_property, run


@dataclass(frozen=True)
class COMResult:
    com_x: float
    com_y: float
    std_x: float
    std_y: float


def compute_center_of_mass_and_std(image_2d: np.ndarray) -> COMResult:
    """
    Compute center of mass and weighted standard deviations of a 2D image.

    Coordinate convention:
      - x: columns (axis=1), increasing to the right
      - y: rows    (axis=0), increasing downward

    Weights are intensity values, clamped to non-negative to handle small negative noise.

    Raises ValueError if input is not 2D or has non-positive total mass.
    """
    img = np.asarray(image_2d, dtype=np.float64)
    if img.ndim != 2:
        raise ValueError(f"Expected 2D image, got shape={img.shape}")

    w = np.clip(img, 0.0, None)
    total = float(w.sum())
    if not np.isfinite(total) or total <= 0.0:
        raise ValueError("Total image mass must be positive and finite.")

    h, wdt = w.shape
    ys = np.arange(h, dtype=np.float64)
    xs = np.arange(wdt, dtype=np.float64)

    # Marginals
    my = w.sum(axis=1)  # length h
    mx = w.sum(axis=0)  # length wdt

    com_y = float((my * ys).sum() / total)
    com_x = float((mx * xs).sum() / total)

    var_x = float((((xs - com_x) ** 2) * mx).sum() / total)
    var_y = float((((ys - com_y) ** 2) * my).sum() / total)

    std_x = float(np.sqrt(max(var_x, 0.0)))
    std_y = float(np.sqrt(max(var_y, 0.0)))

    return COMResult(com_x=com_x, com_y=com_y, std_x=std_x, std_y=std_y)


def imprint_crosshair(
    image_2d: np.ndarray,
    com_x: float,
    com_y: float,
    span_fraction: float = 0.1,
) -> np.ndarray:
    """
    Return a copy of image_2d with a crosshair imprinted at (com_x, com_y).

    Crosshair spans 1/10 of the image dimension on that axis:
      - horizontal segment length ≈ width * 0.1
      - vertical segment length   ≈ height * 0.1

    Center pixel is rounded to nearest integer index and clamped into bounds.

    Crosshair pixels are set to a value guaranteed to be above the original max
    (max + 5*std + epsilon), so tests can reliably detect the imprint.
    """
    img = np.asarray(image_2d, dtype=np.float32)
    if img.ndim != 2:
        raise ValueError("Crosshair imprint expects a 2D image.")

    out = img.copy()
    h, wdt = out.shape
    if h == 0 or wdt == 0:
        return out

    cx = int(np.rint(com_x))
    cy = int(np.rint(com_y))
    cx = int(np.clip(cx, 0, wdt - 1))
    cy = int(np.clip(cy, 0, h - 1))

    # Total span is dimension * span_fraction; use half-span per side.
    half_h = max(1, int(np.rint((wdt * span_fraction) / 2.0)))
    half_v = max(1, int(np.rint((h * span_fraction) / 2.0)))

    x0 = max(0, cx - half_h)
    x1 = min(wdt - 1, cx + half_h)
    y0 = max(0, cy - half_v)
    y1 = min(h - 1, cy + half_v)

    vmax = float(np.nanmax(out)) if np.isfinite(out).any() else 0.0
    vstd = float(np.nanstd(out)) if np.isfinite(out).any() else 0.0
    cross_val = np.float32(vmax + 5.0 * vstd + 1e-3)

    # Horizontal line at row cy
    out[cy, x0 : x1 + 1] = cross_val
    # Vertical line at column cx
    out[y0 : y1 + 1, cx] = cross_val

    return out


class ImageCenterOfMassProcessor(Device):
    """
    Processor device.

    Properties:
      - input_device_name: upstream Tango device name
      - input_attribute_name: upstream read-only image attribute name

    Attributes:
      - processed_image (IMAGE): processed 2D image with crosshair
      - com_x, com_y (SCALAR): center-of-mass coords in pixels
      - std_x, std_y (SCALAR): weighted standard deviations in pixels
    """

    input_device_name = device_property(dtype=str, doc="Upstream Tango device name.")
    input_attribute_name = device_property(dtype=str, doc="Upstream image attribute name.")

    # Robust IMAGE declaration for numpy-returned 2D image attributes:
    # Provide dformat=IMAGE and max_dim_x/max_dim_y. (Recommended in docs.)
    processed_image = attribute(
        dtype=np.float32,
        dformat=tango.AttrDataFormat.IMAGE,
        max_dim_x=8192,
        max_dim_y=8192,
        access=tango.AttrWriteType.READ,
        doc="Processed image with a crosshair at the computed center of mass.",
    )

    com_x = attribute(dtype=float, access=tango.AttrWriteType.READ, doc="Center of mass X (columns).")
    com_y = attribute(dtype=float, access=tango.AttrWriteType.READ, doc="Center of mass Y (rows).")
    std_x = attribute(dtype=float, access=tango.AttrWriteType.READ, doc="Weighted std dev along X.")
    std_y = attribute(dtype=float, access=tango.AttrWriteType.READ, doc="Weighted std dev along Y.")

    def init_device(self) -> None:
        super().init_device()
        self._proxy: Optional[tango.DeviceProxy] = None

        self._last_raw_shape: Optional[Tuple[int, int]] = None
        self._last_result: Optional[COMResult] = None
        self._last_processed: Optional[np.ndarray] = None

        if not self.input_device_name or not self.input_attribute_name:
            self.set_state(tango.DevState.FAULT)
            self.set_status("Missing required properties: input_device_name and/or input_attribute_name")
            return

        self.set_state(tango.DevState.ON)
        self.set_status("Ready")

    def _get_proxy(self) -> tango.DeviceProxy:
        if self._proxy is None:
            self._proxy = tango.DeviceProxy(self.input_device_name)
        return self._proxy

    def _read_upstream_image(self) -> np.ndarray:
        proxy = self._get_proxy()
        da = proxy.read_attribute(self.input_attribute_name)
        img = np.asarray(da.value)
        if img.ndim != 2:
            raise ValueError(f"Upstream attribute is not 2D IMAGE: shape={img.shape}")
        return img

    def _compute_and_cache(self) -> None:
        raw = self._read_upstream_image()
        res = compute_center_of_mass_and_std(raw)
        proc = imprint_crosshair(raw, res.com_x, res.com_y, span_fraction=0.1)

        self._last_raw_shape = proc.shape
        self._last_result = res
        self._last_processed = proc

    # --- Attribute read methods ---

    def read_processed_image(self) -> np.ndarray:
        try:
            self._compute_and_cache()
            assert self._last_processed is not None
            return self._last_processed
        except Exception as e:
            # Avoid masking original traceback for debugging, but set Tango state.
            self.set_state(tango.DevState.FAULT)
            self.set_status(f"Failed to process image: {e}")
            raise

    def read_com_x(self) -> float:
        self._compute_and_cache()
        assert self._last_result is not None
        return float(self._last_result.com_x)

    def read_com_y(self) -> float:
        self._compute_and_cache()
        assert self._last_result is not None
        return float(self._last_result.com_y)

    def read_std_x(self) -> float:
        self._compute_and_cache()
        assert self._last_result is not None
        return float(self._last_result.std_x)

    def read_std_y(self) -> float:
        self._compute_and_cache()
        assert self._last_result is not None
        return float(self._last_result.std_y)


if __name__ == "__main__":
    run((ImageCenterOfMassProcessor,))