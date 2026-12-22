"""Turns a small SVG drawing into pen strokes the executor can trace with the mouse.

Models are good at describing pictures as SVG, so that is the language both brains use.
Here it becomes a list of strokes in screen points:

  * outlines are flattened into smooth polylines (circles and curves stay round);
  * a shape with a `fill` hides what was drawn before it, as in any SVG viewer;
  * darker fills (or shade="0..1") become pencil hatching;
  * text is written with a single-stroke font, so numbers on a clock are one pen line;
  * style "sketch" adds slightly wobbly, doubled lines, like a hand-drawn sketch.

Nothing here touches the mouse, so it can be tested without a screen.
"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import numpy as np

STYLES = ("clean", "sketch")
DEFAULT_VIEW = (0.0, 0.0, 1000.0, 1000.0)
STEP = 1.5                 # spacing (points) used while clipping
TOLERANCE = 0.35           # how far (points) a simplified stroke may be from the true curve
MAX_SEGMENT = 40.0         # longest single mouse hop
MAX_LENGTH = 150_000.0     # total pen travel (points)
MAX_ELEMENTS = 2000


# What the models are told about the svg they write
DRAW_DOC = (
    "Coordinates in the svg are its own: 0-1000 in both directions, y down (or set viewBox on <svg>, e.g. "
    "'0 0 1600 1000' for a wide picture). It is scaled to fit inside canvas and centered, and nothing is drawn "
    "outside canvas. Supported: line, polyline, polygon, rect, circle, ellipse, path (all commands), text, g, "
    "transform. Everything is a thin pen line; stroke colour and width come from the tool chosen in the app. "
    "A fill makes a shape hide what was drawn before it: use fill='white' for things in front, and grey to black "
    "fills (or shade='0.3') for pencil shading. No fill means see-through. Draw back to front. Use curved paths "
    "for natural shapes and add enough detail to be recognisable.")


class DrawingError(ValueError):
    """The drawing can't be used; the message is written for the model."""


@dataclass
class Plan:
    strokes: list = field(default_factory=list)   # each an int array of shape (n, 2), screen points
    skipped: list = field(default_factory=list)   # element names that were ignored
    clipped: bool = False                         # part of the drawing fell outside the canvas

    @property
    def points(self) -> int:
        return sum(len(s) for s in self.strokes)


# ---- small helpers -----------------------------------------------------------------
_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"


def _numbers(text: str) -> list[float]:
    return [float(n) for n in re.findall(_NUM, text or "")]


def _num(el, name: str, default: float = 0.0) -> float:
    found = _numbers(el.get(name, ""))
    return found[0] if found else default


def _identity():
    return np.eye(3)


def _transform(text: str):
    m = _identity()
    for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", text or ""):
        a = _numbers(args)
        t = _identity()
        if name == "translate" and a:
            t[0, 2], t[1, 2] = a[0], a[1] if len(a) > 1 else 0.0
        elif name == "scale" and a:
            t[0, 0], t[1, 1] = a[0], a[1] if len(a) > 1 else a[0]
        elif name == "rotate" and a:
            c, s = math.cos(math.radians(a[0])), math.sin(math.radians(a[0]))
            cx, cy = (a[1], a[2]) if len(a) > 2 else (0.0, 0.0)
            t = np.array([[c, -s, cx - c * cx + s * cy], [s, c, cy - s * cx - c * cy], [0, 0, 1]])
        elif name == "matrix" and len(a) == 6:
            t = np.array([[a[0], a[2], a[4]], [a[1], a[3], a[5]], [0, 0, 1]])
        elif name == "skewX" and a:
            t[0, 1] = math.tan(math.radians(a[0]))
        elif name == "skewY" and a:
            t[1, 0] = math.tan(math.radians(a[0]))
        m = m @ t
    return m


def _apply(m, pts):
    pts = np.asarray(pts, dtype=float)
    return pts @ m[:2, :2].T + m[:2, 2]


# ---- curves ------------------------------------------------------------------------
_CURVE_T = np.linspace(0, 1, 49)[1:, None]


def _cubic(p0, p1, p2, p3):
    t, u = _CURVE_T, 1 - _CURVE_T
    p0, p1, p2, p3 = (np.asarray(p, dtype=float) for p in (p0, p1, p2, p3))
    return (u ** 3 * p0 + 3 * u ** 2 * t * p1 + 3 * u * t ** 2 * p2 + t ** 3 * p3).tolist()


def _quad(p0, p1, p2):
    t, u = _CURVE_T, 1 - _CURVE_T
    p0, p1, p2 = (np.asarray(p, dtype=float) for p in (p0, p1, p2))
    return (u ** 2 * p0 + 2 * u * t * p1 + t ** 2 * p2).tolist()


def _arc(p0, rx, ry, rot, large, sweep, p1):
    """SVG elliptical arc, following the conversion in the SVG spec (appendix B.2.4)."""
    rx, ry = abs(rx), abs(ry)
    if rx == 0 or ry == 0 or p0 == p1:
        return [list(p1)]
    phi = math.radians(rot)
    c, s = math.cos(phi), math.sin(phi)
    dx, dy = (p0[0] - p1[0]) / 2, (p0[1] - p1[1]) / 2
    x, y = c * dx + s * dy, -s * dx + c * dy
    lam = (x / rx) ** 2 + (y / ry) ** 2
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    den = (rx * y) ** 2 + (ry * x) ** 2
    k = math.sqrt(max(0.0, ((rx * ry) ** 2 - den) / den)) * (-1 if large == sweep else 1)
    cx1, cy1 = k * rx * y / ry, -k * ry * x / rx
    cx = c * cx1 - s * cy1 + (p0[0] + p1[0]) / 2
    cy = s * cx1 + c * cy1 + (p0[1] + p1[1]) / 2
    a0 = math.atan2((y - cy1) / ry, (x - cx1) / rx)
    da = math.atan2((-y - cy1) / ry, (-x - cx1) / rx) - a0
    if sweep and da < 0:
        da += 2 * math.pi
    elif not sweep and da > 0:
        da -= 2 * math.pi
    out = []
    n = max(8, int(abs(da) / math.radians(3)))
    for i in range(1, n + 1):
        a = a0 + da * i / n
        ex, ey = rx * math.cos(a), ry * math.sin(a)
        out.append([c * ex - s * ey + cx, s * ex + c * ey + cy])
    out[-1] = list(p1)
    return out


def _ellipse(cx, cy, rx, ry):
    # starts at the top, like most people do
    a = np.linspace(-math.pi / 2, 1.5 * math.pi, 145)
    return np.column_stack([cx + rx * np.cos(a), cy + ry * np.sin(a)])


_ARG_COUNT = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7, "Z": 0}


def _path_args(cmd: str, text: str) -> list[float]:
    if cmd != "A":
        return _numbers(text)
    # arc flags may be written without separators ("a5 5 0 0110 10")
    out, pos = [], 0
    while True:
        pat = r"[\s,]*([01])" if len(out) % 7 in (3, 4) else rf"[\s,]*({_NUM})"
        m = re.compile(pat).match(text, pos)
        if not m:
            return out
        out.append(float(m.group(1)))
        pos = m.end()


def parse_path(d: str) -> list[tuple[list, bool]]:
    """SVG path data -> [(points, closed), ...]"""
    subs: list[tuple[list, bool]] = []
    cur: list = []
    p = [0.0, 0.0]
    start = [0.0, 0.0]
    ctrl, prev = None, ""
    for letter, text in re.findall(r"([MmLlHhVvCcSsQqTtAaZz])([^MmLlHhVvCcSsQqTtAaZz]*)", d or ""):
        cmd, rel = letter.upper(), letter.islower()
        if cmd == "Z":
            if cur:
                subs.append((cur + [list(start)], True))
            cur, p, ctrl, prev = [], list(start), None, "Z"
            continue
        args, n = _path_args(cmd, text), _ARG_COUNT[cmd]
        if not args or len(args) % n:
            raise DrawingError(f"path command {letter} has the wrong number of values")
        for i in range(0, len(args), n):
            a = args[i:i + n]
            ox, oy = p if rel else (0.0, 0.0)
            if cmd == "M" and i == 0:
                if len(cur) > 1:
                    subs.append((cur, False))
                p = [a[0] + ox, a[1] + oy]
                start, cur = list(p), [list(p)]
                ctrl, prev = None, "M"
                continue
            if not cur:
                cur = [list(p)]
            if cmd in "ML":
                new = [[a[0] + ox, a[1] + oy]]
            elif cmd == "H":
                new = [[a[0] + ox, p[1]]]
            elif cmd == "V":
                new = [[p[0], a[0] + oy]]
            elif cmd in "CS":
                if cmd == "S":
                    c1 = [2 * p[0] - ctrl[0], 2 * p[1] - ctrl[1]] if ctrl and prev in ("C", "S") else p
                    a = [c1[0] - ox, c1[1] - oy] + a
                ctrl = [a[2] + ox, a[3] + oy]
                new = _cubic(p, [a[0] + ox, a[1] + oy], ctrl, [a[4] + ox, a[5] + oy])
            elif cmd in "QT":
                if cmd == "T":
                    c1 = [2 * p[0] - ctrl[0], 2 * p[1] - ctrl[1]] if ctrl and prev in ("Q", "T") else p
                    a = [c1[0] - ox, c1[1] - oy] + a
                ctrl = [a[0] + ox, a[1] + oy]
                new = _quad(p, ctrl, [a[2] + ox, a[3] + oy])
            else:
                new = _arc(p, a[0], a[1], a[2], bool(a[3]), bool(a[4]), [a[5] + ox, a[6] + oy])
            cur += new
            p, prev = list(new[-1]), cmd
    if len(cur) > 1:
        subs.append((cur, False))
    return subs


# ---- text ----------------------------------------------------------------------------
# Single-stroke letters on a 4 wide x 6 tall grid, y down, baseline at 6.
_GLYPHS = {
    "0": "M2 0C.5 0 0 1.5 0 3S.5 6 2 6 4 4.5 4 3 3.5 0 2 0Z", "1": "M.8 1.2L2.2 0V6",
    "2": "M.1 1.5C.2-.5 3.9-.5 3.8 1.7 3.7 3 1.5 4.3 0 6H4", "3": "M.2.9C1.2-.5 3.8-.2 3.7 1.5 3.6 2.6 2.5 2.8 1.5 2.8 2.8 2.8 4 3.2 4 4.4 4 6.4 1 6.6 0 5",
    "4": "M3 6V0L0 4H4", "5": "M3.6 0H.6L.3 2.6C1.5 1.8 4 2 4 4S1.2 6.6 0 5.2", "6": "M3.4 .2C1.5.2 0 2 0 4 0 5.3.8 6 2 6S4 5.2 4 4.1 3.2 2.4 2 2.4 0 3 0 4",
    "7": "M0 0H4L1.4 6", "8": "M2 2.8C-.2 2.4 0 0 2 0S4.2 2.4 2 2.8C-.6 3.2-.6 6 2 6S4.6 3.2 2 2.8", "9": "M4 2C4 3 3.2 3.6 2 3.6S0 3 0 1.9.8 0 2 0 4 .7 4 2C4 4 2.5 5.8.6 5.8",
    "A": "M0 6L2 0 4 6M.8 3.8H3.2", "B": "M0 6V0H2C4 0 4 2.8 2 2.8H0M2 2.8C4.6 2.8 4.6 6 2 6H0", "C": "M4 1C2.8-.6 0-.3 0 3S2.8 6.6 4 5",
    "D": "M0 0V6H1.5C4.8 6 4.8 0 1.5 0Z", "E": "M4 0H0V6H4M0 2.9H3", "F": "M4 0H0V6M0 2.9H3", "G": "M4 1C2.8-.6 0-.3 0 3S3 6.8 4 5V3.3H2.4",
    "H": "M0 0V6M4 0V6M0 3H4", "I": "M2 0V6", "J": "M3.4 0V4.4C3.4 6.6.2 6.5.2 4.4", "K": "M0 0V6M4 0L0 3.4M1.4 2.3L4 6", "L": "M0 0V6H3.8",
    "M": "M0 6V0L2 3.4 4 0V6", "N": "M0 6V0L4 6V0", "O": "M2 0C.5 0 0 1.5 0 3S.5 6 2 6 4 4.5 4 3 3.5 0 2 0Z", "P": "M0 6V0H2C4.6 0 4.6 3.2 2 3.2H0",
    "Q": "M2 0C.5 0 0 1.5 0 3S.5 6 2 6 4 4.5 4 3 3.5 0 2 0ZM2.6 4.4L4.2 6.4", "R": "M0 6V0H2C4.6 0 4.6 3.1 2 3.1H0M2 3.1L4 6",
    "S": "M3.8 .9C2.8-.5.2-.3.2 1.5.2 3.4 4 2.6 4 4.5 4 6.4 1 6.5 0 5", "T": "M0 0H4M2 0V6", "U": "M0 0V4C0 6.7 4 6.7 4 4V0", "V": "M0 0L2 6 4 0",
    "W": "M0 0L1 6 2 2 3 6 4 0", "X": "M0 0L4 6M4 0L0 6", "Y": "M0 0L2 3 4 0M2 3V6", "Z": "M0 0H4L0 6H4",
    ".": "M1.9 5.8L2.1 6", ",": "M2.2 5.6L1.6 6.9", "!": "M2 0V4M1.9 5.8L2.1 6", "?": "M.3 1.2C.6-.5 3.8-.4 3.7 1.5 3.6 2.8 2 2.7 2 4.2M1.9 5.8L2.1 6",
    "-": "M.8 3.2H3.2", "+": "M2 1.6V4.8M.4 3.2H3.6", "=": "M.5 2.4H3.5M.5 4H3.5", ":": "M1.9 2L2.1 2.2M1.9 5L2.1 5.2", "/": "M.4 6L3.6 0",
    "'": "M2 0V1.4", '"': "M1.4 0V1.4M2.6 0V1.4", "(": "M2.8-.4C1 1.5 1 4.5 2.8 6.4", ")": "M1.2-.4C3 1.5 3 4.5 1.2 6.4", "&": "M4 6L1 1.8C0 .2 2.8-.8 2.8 1.2 2.8 2.6 0 3 0 4.6 0 6.8 3.4 6.4 3.8 3.6",
    "%": "M3.8 0L.2 6M.9 0C-.2 0-.2 1.8.9 1.8S2 0 .9 0ZM3.1 4.2C2 4.2 2 6 3.1 6S4.2 4.2 3.1 4.2Z", "#": "M1.4 .5L.8 5.5M3.2.5L2.6 5.5M.2 2.1H4M0 3.9H3.8",
}
_ADVANCE = 5.4


def _text_paths(text: str, x: float, y: float, size: float, anchor: str, baseline: str) -> list[list]:
    import unicodedata
    plain = unicodedata.normalize("NFKD", " ".join(text.split())).upper()
    chars = [c for c in plain if not unicodedata.combining(c)]
    if not chars:
        return []
    k = size * 0.7 / 6                      # capital letters are about 70% of the font size
    width = (len(chars) * _ADVANCE - (_ADVANCE - 4)) * k
    x0 = x - {"middle": width / 2, "end": width}.get(anchor, 0.0)
    top = y - {"middle": 3 * k, "central": 3 * k, "hanging": 0.0}.get(baseline, 6 * k)
    out = []
    for i, ch in enumerate(chars):
        for pts, _closed in parse_path(_GLYPHS.get(ch, "")):
            out.append([[x0 + (px + i * _ADVANCE) * k, top + py * k] for px, py in pts])
    return out


# ---- SVG -> shapes ---------------------------------------------------------------------
@dataclass
class _Shape:
    paths: list          # arrays in viewBox units
    closed: bool = False
    outline: bool = True
    shade: float | None = None   # None: see-through, 0: hides what's behind it, 1: solid


_INHERITED = ("fill", "stroke", "shade", "font-size", "text-anchor", "dominant-baseline")
_CONTAINERS = ("svg", "g", "a")
_IGNORED = ("title", "desc", "defs", "style", "metadata")


def _tag(el) -> str:
    return str(el.tag).rsplit("}", 1)[-1]


def _darkness(color: str) -> float | None:
    color = (color or "none").strip().lower()
    if color in ("none", "transparent"):
        return None
    if color.startswith("url("):
        return 0.4
    from PIL import ImageColor
    try:
        r, g, b = ImageColor.getrgb(color)[:3]
    except ValueError:
        return 0.0
    return 1.0 - (0.299 * r + 0.587 * g + 0.114 * b) / 255


def _shade(attrs: dict) -> float | None:
    explicit = _numbers(str(attrs.get("shade", "")))
    if explicit:
        return min(1.0, max(0.0, explicit[0]))
    return _darkness(attrs.get("fill", "none"))


def _parse_svg(svg: str):
    text = re.sub(r"<\?xml.*?\?>", "", svg or "", flags=re.S).strip()
    if not text:
        raise DrawingError("svg is empty")
    if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        raise DrawingError("DOCTYPE and ENTITY are not allowed")
    if not re.match(r"<svg[\s>]", text):
        text = f"<svg>{text}</svg>"
    text = re.sub(r"\sxmlns(:\w+)?\s*=\s*(\"[^\"]*\"|'[^']*')", "", text)
    text = re.sub(r"\bxlink:", "", text)
    try:
        return ET.fromstring(text)
    except ET.ParseError as e:
        raise DrawingError(f"the svg is not valid XML: {e}") from None


def _shapes(root):
    shapes: list[_Shape] = []
    skipped: list[str] = []
    seen = 0

    def visit(el, m, inherited):
        nonlocal seen
        seen += 1
        if seen > MAX_ELEMENTS:
            raise DrawingError(f"too many elements (limit {MAX_ELEMENTS}); split the drawing into several calls")
        name = _tag(el)
        if name in _IGNORED:
            return
        attrs = dict(inherited)
        attrs.update({k: el.get(k) for k in _INHERITED if el.get(k) is not None})
        for key, value in re.findall(r"([\w-]+)\s*:\s*([^;]+)", el.get("style", "")):
            if key in _INHERITED:
                attrs[key] = value.strip()
        m = m @ _transform(el.get("transform", ""))
        if name in _CONTAINERS:
            for child in el:
                visit(child, m, attrs)
            return

        paths, closed = [], False
        if name == "line":
            paths = [[[_num(el, "x1"), _num(el, "y1")], [_num(el, "x2"), _num(el, "y2")]]]
        elif name in ("polyline", "polygon"):
            n = _numbers(el.get("points", ""))
            pts = [[n[i], n[i + 1]] for i in range(0, len(n) - 1, 2)]
            closed = name == "polygon"
            if len(pts) > 1:
                paths = [pts + ([pts[0]] if closed else [])]
        elif name in ("circle", "ellipse"):
            r = _num(el, "r")
            rx, ry = (r, r) if name == "circle" else (_num(el, "rx"), _num(el, "ry"))
            closed = True
            if rx > 0 and ry > 0:
                paths = [_ellipse(_num(el, "cx"), _num(el, "cy"), rx, ry)]
        elif name == "rect":
            x, y, w, h = (_num(el, k) for k in ("x", "y", "width", "height"))
            closed = True
            if w > 0 and h > 0:
                rx = _num(el, "rx", _num(el, "ry"))
                r = min(max(rx, 0), w / 2, h / 2)
                if r:
                    d = (f"M{x + r} {y}H{x + w - r}A{r} {r} 0 0 1 {x + w} {y + r}V{y + h - r}"
                         f"A{r} {r} 0 0 1 {x + w - r} {y + h}H{x + r}A{r} {r} 0 0 1 {x} {y + h - r}"
                         f"V{y + r}A{r} {r} 0 0 1 {x + r} {y}Z")
                    paths = [parse_path(d)[0][0]]
                else:
                    paths = [[[x, y], [x + w, y], [x + w, y + h], [x, y + h], [x, y]]]
        elif name == "path":
            subs = parse_path(el.get("d", ""))
            paths = [p for p, _c in subs]
            closed = bool(subs)   # SVG fills open paths too; fill defaults to none here
        elif name == "text":
            size = (_numbers(str(attrs.get("font-size", ""))) or [40.0])[0]
            paths = _text_paths("".join(el.itertext()), _num(el, "x"), _num(el, "y"), size,
                                attrs.get("text-anchor", "start"), attrs.get("dominant-baseline", "auto"))
            attrs = {"stroke": "black"}   # a fill on text is just its colour
        else:
            skipped.append(name)
            return
        paths = [_apply(m, p) for p in paths if len(p)]
        if paths:
            shapes.append(_Shape(paths, closed, attrs.get("stroke", "black").strip().lower() != "none",
                                 _shade(attrs) if closed else None))

    visit(root, _identity(), {})
    return shapes, skipped


# ---- geometry on dense strokes -----------------------------------------------------------
def _length(p) -> float:
    return float(np.hypot(*np.diff(p, axis=0).T).sum()) if len(p) > 1 else 0.0


def _resample(p, step: float = STEP):
    """Evenly spaced points along a polyline, keeping its corners."""
    out = [p[:1]]
    for a, b in zip(p[:-1], p[1:]):
        n = max(1, int(math.ceil(math.hypot(*(b - a)) / step)))
        out.append(a + (b - a) * (np.arange(1, n + 1) / n)[:, None])
    return np.vstack(out)


def _inside(pts, polys):
    """Even-odd test: which points are inside the closed polygons."""
    res = np.zeros(len(pts), dtype=bool)
    x, y = pts[:, 0], pts[:, 1]
    for poly in polys:
        ring = np.vstack([poly, poly[:1]])
        for (x0, y0), (x1, y1) in zip(ring[:-1], ring[1:]):
            if y0 == y1:
                continue
            res ^= ((y0 > y) != (y1 > y)) & (x < (x1 - x0) * (y - y0) / (y1 - y0) + x0)
    return res


def _keep(p, mask):
    """Split a stroke into the runs where mask is True."""
    if mask.all():
        return [p]
    edges = np.flatnonzero(np.diff(np.concatenate([[0], mask.astype(np.int8), [0]])))
    return [p[a:b] for a, b in zip(edges[::2], edges[1::2]) if b - a > 1]


def _hatch(polys, spacing: float, angle: float):
    """Parallel lines filling the polygons (even-odd), alternating direction like a pencil."""
    c, s = math.cos(math.radians(-angle)), math.sin(math.radians(-angle))
    rot = np.array([[c, -s], [s, c]])
    turned = [np.vstack([p, p[:1]]) @ rot.T for p in polys]
    lo = min(p[:, 1].min() for p in turned)
    hi = max(p[:, 1].max() for p in turned)
    out = []
    for i, y in enumerate(np.arange(lo + spacing / 2, hi, spacing)):
        xs = []
        for p in turned:
            y0, y1 = p[:-1, 1], p[1:, 1]
            hit = (y0 > y) != (y1 > y)
            xs += (p[:-1, 0][hit] + (y - y0[hit]) * (p[1:, 0][hit] - p[:-1, 0][hit]) / (y1[hit] - y0[hit])).tolist()
        xs.sort()
        row = [np.array([[a, y], [b, y]]) @ rot for a, b in zip(xs[::2], xs[1::2]) if b - a > 1]
        out += [seg[::-1] for seg in reversed(row)] if i % 2 else row
    return out


def _wobble(p, rng, amount: float, overshoot: float = 0.0):
    """A hand-drawn version of a dense stroke: slow drift plus an optional overshoot."""
    length = _length(p)
    if length < 8:
        return p
    if overshoot and np.hypot(*(p[0] - p[-1])) > 1:
        k = min(len(p) - 1, 6)
        a, b = p[0] - p[k], p[-1] - p[-1 - k]
        ends = []
        for d in (a, b):
            n = math.hypot(*d)
            ends.append(d / n * overshoot * rng.uniform(0.2, 1.0) if n else d * 0)
        p = np.vstack([p[0] + ends[0], p, p[-1] + ends[1]])
        p = _resample(p)
    amount = min(amount, length * 0.02)
    knots = max(3, int(length / 70) + 2)
    at = np.linspace(0, knots - 1, len(p))
    i = np.minimum(at.astype(int), knots - 2)
    f = (at - i)[:, None]
    f = f * f * (3 - 2 * f)
    drift = rng.uniform(-amount, amount, (knots, 2))
    return p + drift[i] * (1 - f) + drift[i + 1] * f


def _simplify(p, tol: float = TOLERANCE):
    """Ramer-Douglas-Peucker, then no hop longer than MAX_SEGMENT."""
    keep = np.zeros(len(p), dtype=bool)
    keep[[0, -1]] = True
    stack = [(0, len(p) - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        d, rel = p[b] - p[a], p[a + 1:b] - p[a]
        n2 = float(d @ d)
        t = np.clip(rel @ d / n2, 0, 1)[:, None] if n2 else np.zeros((len(rel), 1))
        dist = np.hypot(*(rel - t * d).T)
        k = int(dist.argmax())
        if dist[k] > tol:
            keep[a + 1 + k] = True
            stack += [(a, a + 1 + k), (a + 1 + k, b)]
    return _resample(p[keep], MAX_SEGMENT)


# ---- main entry --------------------------------------------------------------------------
def plan(svg: str, canvas, style: str = "clean", seed: int = 7) -> Plan:
    """SVG text + canvas rectangle (x0, y0, x1, y1 in screen points) -> strokes in screen points."""
    if style not in STYLES:
        raise DrawingError(f"style must be one of {', '.join(STYLES)}")
    x0, y0, x1, y1 = canvas
    root = _parse_svg(svg)
    view = _numbers(root.get("viewBox", ""))
    vx, vy, vw, vh = view if len(view) == 4 and view[2] > 0 and view[3] > 0 else DEFAULT_VIEW
    # fit the whole view inside the canvas, centered, so circles stay round
    k = min((x1 - x0) / vw, (y1 - y0) / vh)
    off = np.array([(x0 + x1 - vw * k) / 2 - vx * k, (y0 + y1 - vh * k) / 2 - vy * k])
    shapes, skipped = _shapes(root)

    rng = np.random.default_rng(seed)
    sketch = style == "sketch"
    unit = min(vw, vh) * k                       # drawing size on screen
    amount = min(3.0, max(0.8, unit * 0.004))
    done: list = []                              # (dense stroke, is hatching)
    total = 0.0

    def add(p, hatching):
        nonlocal total
        total += _length(p)
        if not math.isfinite(total) or total > MAX_LENGTH:
            raise DrawingError("the drawing has too much pen travel; make it smaller, use less shading "
                               "(or the app's fill bucket), or split it into several calls")
        done.append((_resample(p), hatching))

    for sh in shapes:
        paths = [p * k + off for p in sh.paths]
        if sh.closed and sh.shade is not None:
            areas = [p for p in paths if len(p) > 2]
            if areas:
                visible = []
                lo = np.min([p.min(0) for p in areas], axis=0)
                hi = np.max([p.max(0) for p in areas], axis=0)
                for p, h in done:                # the shape covers what is behind it
                    if (p.max(0) < lo).any() or (p.min(0) > hi).any():
                        visible.append((p, h))
                    else:
                        visible += [(q, h) for q in _keep(p, ~_inside(p, areas))]
                done[:] = visible
                if sh.shade > 0.04:
                    # solid at 1, airy at 0; small shapes get tighter lines so they still read as shaded
                    gap = 2.0 if sh.shade >= 0.95 else 4.0 + 12.0 * (1 - sh.shade)
                    gap = max(2.0, min(gap, float(min(hi - lo)) / 4))
                    if float(np.prod(hi - lo)) / gap > MAX_LENGTH * 2:
                        add(np.array([[0.0, 0.0], [MAX_LENGTH * 2, 0.0]]), True)   # raises the "too much" error
                    for angle in (-45, 45) if 0.6 < sh.shade < 0.95 else (-45,):
                        for seg in _hatch(areas, gap, angle):
                            add(seg, True)
        if sh.outline:
            for p in paths:
                add(p, False)

    out = Plan(skipped=sorted(set(skipped)))
    lo, hi = np.array([x0, y0]), np.array([x1, y1])
    for p, hatching in done:
        passes = [p]
        if sketch:
            passes = [_wobble(p, rng, amount * (0.6 if hatching else 1.0), 0 if hatching else amount * 2)]
            if not hatching and _length(p) > 40:
                passes.append(_wobble(p, rng, amount * 1.3, amount * 2))
        if ((p < lo - 0.5) | (p > hi + 0.5)).any():
            out.clipped = True
        for q in passes:
            for part in _keep(q, ((q >= lo - 0.5) & (q <= hi + 0.5)).all(axis=1)):
                r = np.rint(np.clip(_simplify(part), lo, hi)).astype(int)
                moved = np.concatenate([[True], (np.diff(r, axis=0) != 0).any(axis=1)])
                out.strokes.append(r[moved])
    if not out.strokes:
        raise DrawingError("nothing to draw: no visible shapes inside the canvas")
    return out
