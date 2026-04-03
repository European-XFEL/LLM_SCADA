# file: image_processor_server.py
import numpy as np
from typing import Optional, Tuple

from tango import AttrWriteType
from tango import DeviceProxy
from tango.server import Device, attribute, command, device_property


def _compute_center_of_mass(image: np.ndarray) -> Tuple[float, float, float, float]:
    # image expected as 2D numpy array, dtype floatable
    img = np.asarray(image, dtype=float)
    if img.size == 0:
        return 0.0, 0.0, 0.0, 0.0
    # ensure non-negative weights
    weights = img.copy()
    weights -= weights.min()
    total = weights.sum()
    if total == 0:
        # fallback to geometric center
        ny, nx = img.shape
        cx = nx / 2.0
        cy = ny / 2.0
        return cx, cy, 0.0, 0.0
    ny, nx = weights.shape
    x_indices = np.arange(nx)
    y_indices = np.arange(ny)
    cx = (weights.sum(axis=0) * x_indices).sum() / total
    cy = (weights.sum(axis=1) * y_indices).sum() / total
    # variances
    var_x = (weights.sum(axis=0) * (x_indices - cx) ** 2).sum() / total
    var_y = (weights.sum(axis=1) * (y_indices - cy) ** 2).sum() / total
    std_x = float(np.sqrt(var_x))
    std_y = float(np.sqrt(var_y))
    return float(cx), float(cy), std_x, std_y


def _imprint_crosshair_uint8(img_uint8: np.ndarray, cx: float, cy: float) -> np.ndarray:
    out = img_uint8.copy()
    if out.ndim != 2:
        # if multi-channel, convert to grayscale by taking first channel for imprint mask
        out = out[..., 0].copy()
    ny, nx = out.shape
    half_len_x = max(1, int(round((nx / 10.0) / 2.0)))
    half_len_y = max(1, int(round((ny / 10.0) / 2.0)))
    cx_i = int(round(cx))
    cy_i = int(round(cy))
    # horizontal line
    x0 = max(0, cx_i - half_len_x)
    x1 = min(nx - 1, cx_i + half_len_x)
    y = cy_i
    if 0 <= y < ny:
        out[y, x0:x1 + 1] = 255
    # vertical line
    y0 = max(0, cy_i - half_len_y)
    y1 = min(ny - 1, cy_i + half_len_y)
    x = cx_i
    if 0 <= x < nx:
        out[y0:y1 + 1, x] = 255
    return out


class ImageProcessor(Device):
    """
    Tango Device Server that reads an image attribute from a source device,
    computes center of mass and standard deviations, imprints a crosshair
    on the image and optionally writes the processed image to a destination
    device attribute. The processed image and statistics are exposed as attributes.
    """

    source_device = device_property(dtype=str)
    source_attribute = device_property(dtype=str, default_value="image")
    dest_device = device_property(dtype=str, default_value="")
    dest_attribute = device_property(dtype=str, default_value="")

    processed_image = attribute(
        label="Processed Image",
        dtype=((np.uint8,),),
        max_dim_x=4096,
        max_dim_y=4096,
        fget="read_processed_image",
    )

    com_x = attribute(dtype=float, fget="get_com_x")
    com_y = attribute(dtype=float, fget="get_com_y")
    std_x = attribute(dtype=float, fget="get_std_x")
    std_y = attribute(dtype=float, fget="get_std_y")

    # internal state for last computed values
    _last_processed: Optional[np.ndarray] = None
    _last_com_x: float = 0.0
    _last_com_y: float = 0.0
    _last_std_x: float = 0.0
    _last_std_y: float = 0.0

    def init_device(self):
        super().init_device()
        self.set_state(self._default_state())
        self.info_stream("ImageProcessor initialized, source_device=%s source_attribute=%s dest_device=%s dest_attribute=%s"
                         % (self.source_device, self.source_attribute, self.dest_device, self.dest_attribute))

    def _default_state(self):
        return "ON"

    def _fetch_source_image(self) -> np.ndarray:
        if not self.source_device:
            raise RuntimeError("source_device property not configured")
        proxy = DeviceProxy(self.source_device)
        # read attribute value
        att = proxy.read_attribute(self.source_attribute)
        value = att.value
        arr = np.asarray(value)
        # Ensure 2D: if arrived with shape (ny, nx, channels), convert to grayscale by averaging channels
        if arr.ndim == 3:
            arr = arr.mean(axis=2)
        return arr

    def _process_image(self, src_image: np.ndarray) -> np.ndarray:
        # compute center of mass and std
        cx, cy, sx, sy = _compute_center_of_mass(src_image)
        self._last_com_x = cx
        self._last_com_y = cy
        self._last_std_x = sx
        self._last_std_y = sy
        # normalize and convert to uint8 for imprinting
        img = np.asarray(src_image, dtype=float)
        if img.max() > img.min():
            img_norm = (img - img.min()) / (img.max() - img.min())
        else:
            img_norm = np.zeros_like(img)
        img_uint8 = (img_norm * 255.0).astype(np.uint8)
        # imprint crosshair
        stamped = _imprint_crosshair_uint8(img_uint8, cx, cy)
        self._last_processed = stamped
        return stamped

    def _maybe_write_destination(self, processed: np.ndarray):
        if self.dest_device and self.dest_attribute:
            try:
                proxy = DeviceProxy(self.dest_device)
                # when writing image attribute via DeviceProxy.write_attribute, pass a tuple (array,)
                proxy.write_attribute(self.dest_attribute, processed)
            except Exception:
                self.error_stream("Failed to write processed image to destination device %s attribute %s"
                                  % (self.dest_device, self.dest_attribute))

    def read_processed_image(self):
        # Synchronously fetch source image, compute and return processed image
        src = self._fetch_source_image()
        processed = self._process_image(src)
        self._maybe_write_destination(processed)
        return processed

    def get_com_x(self):
        # ensure computed once
        if self._last_processed is None:
            self.read_processed_image()
        return self._last_com_x

    def get_com_y(self):
        if self._last_processed is None:
            self.read_processed_image()
        return self._last_com_y

    def get_std_x(self):
        if self._last_processed is None:
            self.read_processed_image()
        return self._last_std_x

    def get_std_y(self):
        if self._last_processed is None:
            self.read_processed_image()
        return self._last_std_y

    @command(dtype_in=str)
    def process_once(self, _=None):
        # explicit processing trigger
        self.info_stream("process_once called")
        self.read_processed_image()

if __name__ == "__main__":
    ImageProcessor.run_server()