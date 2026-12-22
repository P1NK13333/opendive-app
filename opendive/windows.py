"""Which windows are on screen, and which parts of the screen the model must not see.

Password managers are always blacked out in what the model gets, and so are any apps the user adds.
The user can also turn it around and let the model see one app only. Works on macOS, Windows and Xorg;
Wayland doesn't tell apps about each other's windows.
"""
from __future__ import annotations

import logging
import os
import re
import sys
import threading
from dataclasses import dataclass
from typing import Iterable

from PIL import Image, ImageChops, ImageDraw

log = logging.getLogger("opendive.windows")

# Names of the app or its program file. Not translated, unlike the name in the title bar.
PASSWORD_APPS = {
    "1password", "1password 7", "bitwarden", "passwords", "keychain access", "keepass", "keepassxc", "keepassium",
    "macpass", "strongbox", "dashlane", "lastpass", "enpass", "proton pass", "protonpass", "nordpass", "roboform",
    "keeper password manager", "keeperpasswordmanager", "buttercup", "seahorse", "org.gnome.seahorse.application",
    # the system's own password prompts
    "securityagent", "credentialuibroker", "consent", "gcr-prompter", "polkit-gnome-authentication-agent-1",
}
HIDDEN_COLOUR = (20, 20, 24)


class CannotTell(Exception):
    """This desktop doesn't say which windows are open."""


@dataclass
class Window:
    names: tuple[str, ...]                  # what the app is called, the clearest name first
    box: tuple[int, int, int, int]          # left, top, right, bottom in the points the mouse uses
    solid: bool = True                      # nothing behind it can be seen
    pid: int = 0


def norm(name: str) -> str:
    return re.sub(r"\.(exe|app)$", "", name.strip().lower())


def visible_windows() -> list[Window]:
    """The windows on screen, front to back."""
    if sys.platform == "darwin":
        return _mac()
    if sys.platform == "win32":
        return _win()
    from .platform_utils import linux_wayland_session
    if linux_wayland_session():
        raise CannotTell("Wayland")
    return _x11()


# ---- what to hide -----------------------------------------------------------------------------
class Privacy:
    """What the model may see. One shared object (`privacy`), set up from the settings."""

    def __init__(self):
        self.hide_passwords = True
        self.extra: set[str] = set()
        self.only = ""                      # show this app and nothing else
        self.list_windows = visible_windows
        self._warned = False

    def configure(self, hide_passwords: bool, extra: Iterable[str]) -> None:
        self.hide_passwords = hide_passwords
        self.extra = {norm(a) for a in extra if a.strip()}

    @property
    def active(self) -> bool:
        return bool(self.hide_passwords or self.extra or self.only)

    def _is_private(self, w: Window) -> bool:
        names = {norm(n) for n in w.names}
        return bool(names & self.extra or (self.hide_passwords and names & PASSWORD_APPS))

    def _is_only(self, w: Window) -> bool:
        return norm(self.only) in {norm(n) for n in w.names}

    def windows(self) -> list[Window] | None:
        """None when it can't be found out."""
        if not self.active:
            return []
        try:
            return self.list_windows()
        except Exception as e:
            if not self._warned:
                self._warned = True
                log.warning("can't list windows, so none can be hidden: %s: %s", type(e).__name__, e)
            return None

    def mask(self, size: tuple[int, int], windows: list[Window] | None) -> Image.Image | None:
        """White where the screen must be hidden, or None when all of it may be seen."""
        if windows is None:                 # when only one app may be seen, not knowing means showing nothing
            return Image.new("L", size, 255) if self.only else None
        m = Image.new("L", size, 255 if self.only else 0)
        d = ImageDraw.Draw(m)
        for w in reversed(windows):         # back to front, so a window over a hidden one stays visible
            if w.pid == os.getpid():
                continue
            shown = not self.only or self._is_only(w)
            hide = self._is_private(w) or not shown
            x0, y0, x1, y1 = w.box
            if x1 <= x0 or y1 <= y0:
                continue
            if hide:
                d.rectangle((x0 - 1, y0 - 1, x1, y1), fill=255)
            elif w.solid or self.only:
                d.rectangle((x0, y0, x1 - 1, y1 - 1), fill=0)
        return m if m.getbbox() else None

    def cover(self, size, before, after) -> Image.Image | None:
        """Hides a window that was there just before or just after the picture was taken."""
        a, b = self.mask(size, before), self.mask(size, after)
        return ImageChops.lighter(a, b) if a and b else a or b

    def why(self) -> str:
        if self.only:
            return f"the user only lets you see {self.only}"
        return "it belongs to a password manager or another private app"

    def keyboard_problem(self) -> str:
        """When only one app may be used, typing must not end up in another one."""
        if not self.only:
            return ""
        for w in self.windows() or []:
            if w.pid != os.getpid() and w.solid:
                if self._is_only(w):
                    return ""
                break
        return f"Not done: {self.only} isn't in front, and the user only lets you use that app. Click inside it first."


privacy = Privacy()


def open_apps(windows: list[Window]) -> list[str]:
    """Names to choose from, front to back."""
    out: list[str] = []
    for w in windows:
        if w.names and w.pid != os.getpid() and w.box[2] - w.box[0] > 80 and w.box[3] - w.box[1] > 80 \
                and w.names[0] not in out:
            out.append(w.names[0])
    return out


# ---- macOS --------------------------------------------------------------------------------------
def _mac() -> list[Window]:
    import Quartz
    infos = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements, Quartz.kCGNullWindowID)
    if infos is None:
        raise CannotTell("no window list")
    out = []
    for w in infos:
        b = w["kCGWindowBounds"]
        x, y = float(b["X"]), float(b["Y"])
        pid = int(w["kCGWindowOwnerPID"])
        alpha = float(w.get("kCGWindowAlpha", 1))
        if alpha <= 0.01:
            continue
        names = [n for n in (_mac_program(pid), str(w.get("kCGWindowOwnerName") or "")) if n]
        out.append(Window(tuple(names), (int(x), int(y), int(x + float(b["Width"]) + 0.99), int(y + float(b["Height"]) + 0.99)),
                          solid=int(w.get("kCGWindowLayer", 0)) == 0 and alpha > 0.99, pid=pid))
    return out


def _mac_program(pid: int) -> str:
    """'Passwords' for /System/Applications/Passwords.app/..., also when macOS shows it as 'Wachtwoorden'."""
    import ctypes
    try:
        lib = ctypes.CDLL("/usr/lib/libproc.dylib")
        buf = ctypes.create_string_buffer(4096)
        if lib.proc_pidpath(ctypes.c_int(pid), buf, ctypes.c_uint32(4096)) <= 0:
            return ""
    except OSError:
        return ""
    path = buf.value.decode("utf-8", "replace")
    m = re.search(r"/([^/]+)\.app/", path)
    return m.group(1) if m else path.rsplit("/", 1)[-1]


# ---- Windows -------------------------------------------------------------------------------------
def _win() -> list[Window]:
    import ctypes
    from ctypes import wintypes as wt
    user, dwm, kernel = ctypes.WinDLL("user32"), ctypes.WinDLL("dwmapi"), ctypes.WinDLL("kernel32")
    Callback = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    user.EnumWindows.argtypes = [Callback, wt.LPARAM]
    for f in (user.IsWindowVisible, user.IsIconic):
        f.argtypes = [wt.HWND]
    user.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
    user.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    dwm.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
    kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    names: dict[int, str] = {}

    def program(pid: int) -> str:
        if pid not in names:
            names[pid] = ""
            h = kernel.OpenProcess(0x1000, False, pid)      # PROCESS_QUERY_LIMITED_INFORMATION
            if h:
                buf, n = ctypes.create_unicode_buffer(1024), wt.DWORD(1024)
                if kernel.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                    names[pid] = re.sub(r"\.exe$", "", buf.value.rsplit("\\", 1)[-1], flags=re.I)
                kernel.CloseHandle(h)
        return names[pid]

    out: list[Window] = []

    def each(hwnd, _):
        if not user.IsWindowVisible(hwnd) or user.IsIconic(hwnd):
            return True
        cloaked, r, pid = wt.DWORD(0), wt.RECT(), wt.DWORD(0)
        dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)       # hidden by Windows, e.g. another desktop
        if cloaked.value:
            return True
        if dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:      # without the shadow
            user.GetWindowRect(hwnd, ctypes.byref(r))
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        style = user.GetWindowLongW(hwnd, -20)
        name = program(pid.value)
        if name.lower() == "applicationframehost":      # Store apps share one program; the title tells them apart
            title = ctypes.create_unicode_buffer(256)
            user.GetWindowTextW(wt.HWND(hwnd), title, 256)
            name = title.value or name
        out.append(Window((name,) if name else (), (r.left, r.top, r.right, r.bottom),
                          solid=not style & (0x80000 | 0x20), pid=pid.value))       # layered or click-through
        return True
    if not user.EnumWindows(Callback(each), 0):
        raise CannotTell("EnumWindows failed")
    return out


# ---- Linux with Xorg ------------------------------------------------------------------------------
_x_lock = threading.Lock()
_x_display = None


def _x11() -> list[Window]:
    global _x_display
    from Xlib import X, display, error
    with _x_lock:
        if _x_display is None:
            _x_display = display.Display()
        d = _x_display
        root = d.screen().root

        def prop(win, name):
            p = win.get_full_property(d.intern_atom(name), X.AnyPropertyType)
            return list(p.value) if p else None
        ids = prop(root, "_NET_CLIENT_LIST_STACKING")
        if ids is None:
            raise CannotTell("the window manager doesn't list its windows")
        desktop = prop(root, "_NET_CURRENT_DESKTOP")
        out = []
        for i in reversed(ids):
            w = d.create_resource_object("window", i)
            try:
                on = prop(w, "_NET_WM_DESKTOP")
                if (on and desktop and on[0] not in (desktop[0], 0xFFFFFFFF)) \
                        or w.get_attributes().map_state != X.IsViewable:
                    continue
                g = w.get_geometry()
                at = root.translate_coords(w, 0, 0)
                left, right, top, bottom = (prop(w, "_NET_FRAME_EXTENTS") or [0, 0, 0, 0])[:4]
                names = tuple(reversed(w.get_wm_class() or ()))
                pid = (prop(w, "_NET_WM_PID") or [0])[0]
            except (error.BadWindow, error.BadDrawable):     # closed meanwhile
                continue
            out.append(Window(names, (at.x - left, at.y - top, at.x + g.width + right, at.y + g.height + bottom),
                              solid=g.depth != 32, pid=pid))
        return out
