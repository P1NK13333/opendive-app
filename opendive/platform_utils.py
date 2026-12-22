"""OS-specific helpers: permissions (macOS) and hiding our own windows from screenshots."""
from __future__ import annotations

import ctypes
import ctypes.util
import sys


def exclude_from_capture(win_id: int) -> bool:
    """Keep a Qt window out of screenshots so the model never sees (or clicks) our overlay."""
    try:
        if sys.platform == "win32":
            WDA_EXCLUDEFROMCAPTURE = 0x11  # Windows 10 2004+
            return bool(ctypes.windll.user32.SetWindowDisplayAffinity(ctypes.c_void_p(win_id), WDA_EXCLUDEFROMCAPTURE))
        if sys.platform == "darwin":
            objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
            objc.sel_registerName.restype = ctypes.c_void_p
            objc.sel_registerName.argtypes = [ctypes.c_char_p]
            send = objc.objc_msgSend
            send.restype = ctypes.c_void_p
            send.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            window = send(ctypes.c_void_p(win_id), objc.sel_registerName(b"window"))
            if not window:
                return False
            send_long = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long)(
                ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value)
            send_long(window, objc.sel_registerName(b"setSharingType:"), 0)  # NSWindowSharingNone
            return True
    except Exception:
        return False
    return False


def mac_permissions(prompt: bool = True) -> dict:
    """Check (and optionally request) Screen Recording and Accessibility on macOS."""
    out = {"screen_recording": True, "accessibility": True}
    if sys.platform != "darwin":
        return out
    try:
        cg = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cg.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
        cg.CGRequestScreenCaptureAccess.restype = ctypes.c_bool
        ok = cg.CGPreflightScreenCaptureAccess()
        if not ok and prompt:
            ok = cg.CGRequestScreenCaptureAccess()
        out["screen_recording"] = bool(ok)
    except Exception:
        pass
    try:
        ax = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        ax.AXIsProcessTrusted.restype = ctypes.c_bool
        out["accessibility"] = bool(ax.AXIsProcessTrusted())
        if not out["accessibility"] and prompt:
            import subprocess
            subprocess.Popen(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"])
    except Exception:
        pass
    return out


def screen_scale_for_qt() -> float:
    """pyautogui uses physical pixels on Windows (it makes the process DPI-aware) but points
    on macOS. Qt always uses logical pixels. Returns the divisor to go pyautogui -> Qt."""
    if sys.platform != "win32":
        return 1.0
    try:
        from PySide6.QtGui import QGuiApplication
        return float(QGuiApplication.primaryScreen().devicePixelRatio())
    except Exception:
        return 1.0


def linux_wayland_session() -> bool:
    """True when we run in a Wayland session (Ubuntu 22.04+ default, the only option on 25.10+).

    There, mss/pyautogui/pynput don't reach other apps, so opendive.wayland takes over."""
    import os
    if not sys.platform.startswith("linux"):
        return False
    return os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland" or bool(os.environ.get("WAYLAND_DISPLAY"))


WAYLAND_NOTE = (
    "This Wayland desktop has no remote-desktop portal, so OpenDive can't see the screen or "
    "control the mouse. Install xdg-desktop-portal-gnome (or -kde), or log in with an Xorg session."
)
