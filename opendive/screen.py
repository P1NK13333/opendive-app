"""Screen capture and coordinate mapping.

Three coordinate spaces are involved:
  * physical pixels  - what mss captures (Retina / 150% scaling makes this larger)
  * logical points   - what pyautogui clicks in
  * screenshot space - the resized image the model sees, and the space its coordinates use
"""
from __future__ import annotations

import base64
import io
import math
from dataclasses import dataclass
from typing import Optional

from PIL import Image

from .windows import HIDDEN_COLOUR, privacy


@dataclass
class Frame:
    image: Image.Image            # resized image sent to the model
    full: Image.Image             # full-resolution capture (for zoom)
    logical_size: tuple[int, int]  # screen size in pyautogui points
    hidden: Optional[Image.Image] = None    # white where we blacked it out for privacy, in logical points

    def is_hidden(self, x: float, y: float) -> bool:
        if self.hidden is None:
            return False
        w, h = self.hidden.size
        return self.hidden.getpixel((min(max(int(x), 0), w - 1), min(max(int(y), 0), h - 1))) > 0

    @property
    def size(self) -> tuple[int, int]:
        return self.image.size

    def to_screen(self, x: float, y: float) -> tuple[int, int]:
        """Screenshot-space -> logical screen points."""
        sw, sh = self.image.size
        lw, lh = self.logical_size
        sx = min(max(x, 0), sw - 1) * lw / sw
        sy = min(max(y, 0), sh - 1) * lh / sh
        return int(round(sx)), int(round(sy))

    def from_screen(self, x: float, y: float) -> tuple[int, int]:
        sw, sh = self.image.size
        lw, lh = self.logical_size
        return int(round(x * sw / lw)), int(round(y * sh / lh))

    def zoom(self, region, max_edge: int) -> Image.Image:
        """Crop a screenshot-space region from the full-res capture."""
        x0, y0, x1, y1 = [float(v) for v in region]
        x0, x1 = sorted((x0, x1))
        y0, y1 = sorted((y0, y1))
        fw, fh = self.full.size
        sw, sh = self.image.size
        box = (
            max(0, int(x0 * fw / sw)), max(0, int(y0 * fh / sh)),
            min(fw, max(int(x1 * fw / sw), int(x0 * fw / sw) + 1)),
            min(fh, max(int(y1 * fh / sh), int(y0 * fh / sh) + 1)),
        )
        crop = self.full.crop(box)
        return fit(crop, max_edge)


def fit(img: Image.Image, max_edge: int, max_tokens: int = 4784) -> Image.Image:
    """Shrink so the long edge <= max_edge and visual tokens (28px tiles) stay in budget."""
    w, h = img.size
    scale = min(1.0, max_edge / max(w, h))
    while True:
        nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
        if math.ceil(nw / 28) * math.ceil(nh / 28) <= max_tokens:
            break
        scale *= 0.95
    if (nw, nh) != (w, h):
        # a rough shrink first makes this about twice as fast on high-resolution screens
        img = img.resize((nw, nh), Image.LANCZOS, reducing_gap=1.1)
    return img


def to_png_b64(img: Image.Image) -> str:
    buf = io.BytesIO()
    # level 1 encodes about twice as fast as the default, at much the same size for screenshots
    img.save(buf, format="PNG", compress_level=1)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def to_jpeg_b64(img: Image.Image, quality: int = 80, sharp: bool = False) -> str:
    """`sharp` keeps small coloured text readable. Still about half of a PNG, and ten times as quick to make."""
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality, subsampling=0 if sharp else 2)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def screen_changed(a: Frame, b: Frame, ignore: tuple | None = None, max_share: float = 0.01) -> bool:
    """Did the screen change enough that a plan made for `a` can't be trusted on `b`?

    Compares 16 px tiles, so a blinking caret or the clock doesn't count but a menu, a dialog or a
    scroll does. `ignore` is our own bar, as (left, top, right, bottom) fractions of the screen."""
    import numpy as np
    if a.size != b.size or a.logical_size != b.logical_size:
        return True
    diff = np.abs(np.asarray(a.image.convert("L"), dtype=np.int16)
                  - np.asarray(b.image.convert("L"), dtype=np.int16)) > 24
    h, w = diff.shape
    if ignore:
        x0, y0, x1, y1 = ignore
        diff[max(0, int(y0 * h)):max(0, int(y1 * h)), max(0, int(x0 * w)):max(0, int(x1 * w))] = False
    diff = np.pad(diff, ((0, -h % 16), (0, -w % 16)))
    tiles = diff.reshape(diff.shape[0] // 16, 16, diff.shape[1] // 16, 16).any(axis=(1, 3))
    return float(tiles.mean()) > max_share


class ScreenCapturer:
    """Captures the primary monitor."""

    def __init__(self, max_edge: int = 1280):
        self.max_edge = max_edge

    def _logical_size(self, phys: tuple[int, int]) -> tuple[int, int]:
        try:
            import pyautogui
            w, h = pyautogui.size()
            return int(w), int(h)
        except Exception:
            return phys

    def capture(self) -> Frame:
        import mss  # imported lazily so tests run headless

        # A fresh mss handle per capture: mss handles are thread-bound on Windows.
        factory = getattr(mss, "MSS", None) or mss.mss  # mss>=10 renamed the class
        before = privacy.windows()
        with factory() as sct:
            shot = sct.grab(sct.monitors[1])
        after = privacy.windows()
        full = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        logical = self._logical_size(full.size)
        hidden = privacy.cover(logical, before, after)
        if hidden is not None:
            full.paste(HIDDEN_COLOUR, mask=hidden.resize(full.size, Image.NEAREST))
        return Frame(image=fit(full, self.max_edge), full=full, logical_size=logical, hidden=hidden)
