"""Wayland support (Ubuntu 22.04+ default session, the only one on 25.10 and 26.04).

On Wayland, apps can't read the screen or move the mouse of other apps directly. The
official route is the desktop portal:

  * RemoteDesktop + ScreenCast portal: one "Allow remote interaction" prompt, which the
    portal remembers (persist_mode=2 + restore_token), gives us a PipeWire video stream of
    the monitor and lets us send pointer and keyboard events.
  * GlobalShortcuts portal: registers the summon hotkey with the desktop (GNOME 48+, KDE).

Frames come out of PipeWire through a long-running `gst-launch-1.0` process (GStreamer's
pipewiresrc), which writes a JPEG a few times a second into a private temp folder.

Everything talks D-Bus through jeepney (pure Python), so nothing extra is compiled in.
"""
from __future__ import annotations

import logging
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from PIL import Image

from .screen import Frame, fit

log = logging.getLogger("opendive.wayland")

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
RD_IFACE = "org.freedesktop.portal.RemoteDesktop"
SC_IFACE = "org.freedesktop.portal.ScreenCast"
GS_IFACE = "org.freedesktop.portal.GlobalShortcuts"
REQ_IFACE = "org.freedesktop.portal.Request"

DEV_KEYBOARD, DEV_POINTER = 1, 2
SOURCE_MONITOR = 1
CURSOR_HIDDEN = 1
PERSIST_UNTIL_REVOKED = 2
BTN = {"left": 0x110, "right": 0x111, "middle": 0x112}   # linux/input-event-codes.h

# X keysyms (the portal's NotifyKeyboardKeysym takes these)
_KEYSYMS = {
    "enter": 0xFF0D, "esc": 0xFF1B, "tab": 0xFF09, "backspace": 0xFF08, "delete": 0xFFFF,
    "home": 0xFF50, "left": 0xFF51, "up": 0xFF52, "right": 0xFF53, "down": 0xFF54,
    "pageup": 0xFF55, "pagedown": 0xFF56, "end": 0xFF57, "insert": 0xFF63,
    "shift": 0xFFE1, "ctrl": 0xFFE3, "alt": 0xFFE9, "option": 0xFFE9,
    "win": 0xFFEB, "command": 0xFFEB, "capslock": 0xFFE5, "printscreen": 0xFF61,
    "space": 0x20, "menu": 0xFF67, "numlock": 0xFF7F, "scrolllock": 0xFF14, "pause": 0xFF13,
}


def keysym(name: str) -> int:
    """Key name (as executor.map_key returns it) or single character -> X keysym."""
    if name in _KEYSYMS:
        return _KEYSYMS[name]
    low = name.lower()
    if low in _KEYSYMS:
        return _KEYSYMS[low]
    if len(low) > 1 and low[0] == "f" and low[1:].isdigit() and 1 <= int(low[1:]) <= 35:
        return 0xFFBE + int(low[1:]) - 1
    if len(name) == 1:
        return char_keysym(name)
    raise ValueError(f"unknown key {name!r}")


def char_keysym(ch: str) -> int:
    if ch == "\n":
        return 0xFF0D
    if ch == "\t":
        return 0xFF09
    cp = ord(ch)
    if 0x20 <= cp <= 0x7E or 0xA0 <= cp <= 0xFF:
        return cp          # Latin-1 keysyms equal their code points
    return 0x01000000 | cp  # Unicode keysym


def shortcut_trigger(combo: str) -> str:
    """pynput combo '<ctrl>+<alt>+<space>' -> portal trigger 'CTRL+ALT+space'."""
    names = {"ctrl": "CTRL", "alt": "ALT", "shift": "SHIFT", "cmd": "LOGO", "super": "LOGO", "win": "LOGO",
             "esc": "Escape", "escape": "Escape", "enter": "Return", "return": "Return", "space": "space"}
    out = []
    for part in combo.split("+"):
        p = part.strip().strip("<>").lower()
        if p:
            out.append(names.get(p, p.upper() if len(p) > 1 and p[0] == "f" and p[1:].isdigit() else p))
    return "+".join(out)


def available() -> bool:
    """True when the RemoteDesktop portal is on the session bus."""
    try:
        from jeepney import DBusAddress, Properties
        from jeepney.io.blocking import open_dbus_connection
        with open_dbus_connection(bus="SESSION") as conn:
            addr = DBusAddress(PORTAL_PATH, bus_name=PORTAL_BUS, interface=RD_IFACE)
            from jeepney.low_level import MessageType
            reply = conn.send_and_get_reply(Properties(addr).get("version"), timeout=3)
            return reply.header.message_type != MessageType.error
    except Exception:
        return False


class PortalError(RuntimeError):
    pass


class _Portal:
    """A D-Bus connection plus the portal's request/response dance."""

    def __init__(self, enable_fds: bool = False):
        from jeepney.io.blocking import open_dbus_connection
        self.conn = open_dbus_connection(bus="SESSION", enable_fds=enable_fds)
        self.lock = threading.RLock()
        self.sender = self.conn.unique_name[1:].replace(".", "_")

    def addr(self, iface: str):
        from jeepney import DBusAddress
        return DBusAddress(PORTAL_PATH, bus_name=PORTAL_BUS, interface=iface)

    def call(self, iface: str, method: str, signature: str, body: tuple, timeout: float = 10):
        from jeepney import new_method_call
        from jeepney.low_level import MessageType
        with self.lock:
            reply = self.conn.send_and_get_reply(new_method_call(self.addr(iface), method, signature, body), timeout=timeout)
        if reply.header.message_type == MessageType.error:
            raise PortalError(f"{method}: {reply.body[0] if reply.body else 'error'}")
        return reply.body

    def request(self, iface: str, method: str, signature: str, args: tuple, options: dict,
                timeout: float = 30) -> dict:
        """Call a portal method that answers through a Request object, and wait for the answer."""
        from jeepney import MatchRule, message_bus, new_method_call
        from jeepney.low_level import MessageType
        token = "opendive_" + secrets.token_hex(6)
        path = f"/org/freedesktop/portal/desktop/request/{self.sender}/{token}"
        rule = MatchRule(type="signal", interface=REQ_IFACE, member="Response", path=path)
        opts = dict(options)
        opts["handle_token"] = ("s", token)
        with self.lock:
            self.conn.send_and_get_reply(message_bus.AddMatch(rule), timeout=5)
            with self.conn.filter(rule) as queue:
                msg = new_method_call(self.addr(iface), method, signature, args + (opts,))
                reply = self.conn.send_and_get_reply(msg, timeout=10)
                if reply.header.message_type == MessageType.error:
                    raise PortalError(f"{method}: {reply.body[0] if reply.body else 'error'}")
                sig = self.conn.recv_until_filtered(queue, timeout=timeout)
        code, results = sig.body
        if code == 1:
            raise PortalError(f"{method}: you declined the request")
        if code != 0:
            raise PortalError(f"{method}: the request failed (code {code})")
        return {k: v[1] for k, v in results.items()}

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass


class RemoteSession:
    """One RemoteDesktop+ScreenCast portal session: screen stream + pointer/keyboard."""

    def __init__(self, get_token: Callable[[], str], save_token: Callable[[str], None]):
        self.get_token = get_token
        self.save_token = save_token
        self.portal: Optional[_Portal] = None
        self.session: Optional[str] = None
        self.stream: Optional[int] = None
        self.size: tuple[int, int] = (0, 0)      # logical size of the monitor (pointer coordinates)
        self.pos: tuple[int, int] = (0, 0)
        self._gst: Optional[subprocess.Popen] = None
        self._dir: Optional[Path] = None
        self._lock = threading.Lock()
        self.error: Optional[str] = None

    # ---- setup -------------------------------------------------------------
    def ensure(self) -> None:
        with self._lock:
            if self.session and self._gst and self._gst.poll() is None:
                return
            self._close_locked()
            try:
                self._start_locked()
                self.error = None
            except Exception as e:
                self.error = str(e)
                self._close_locked()
                raise

    def _start_locked(self) -> None:
        p = _Portal(enable_fds=True)
        self.portal = p
        res = p.request(RD_IFACE, "CreateSession", "a{sv}", (),
                        {"session_handle_token": ("s", "opendive_" + secrets.token_hex(4))})
        self.session = res["session_handle"]
        opts = {"types": ("u", DEV_KEYBOARD | DEV_POINTER), "persist_mode": ("u", PERSIST_UNTIL_REVOKED)}
        tok = self.get_token()
        if tok:
            opts["restore_token"] = ("s", tok)
        p.request(RD_IFACE, "SelectDevices", "oa{sv}", (self.session,), opts)
        p.request(SC_IFACE, "SelectSources", "oa{sv}", (self.session,),
                  {"types": ("u", SOURCE_MONITOR), "multiple": ("b", False), "cursor_mode": ("u", CURSOR_HIDDEN)})
        res = self._start(p)
        if res.get("restore_token"):
            self.save_token(res["restore_token"])
        streams = res.get("streams") or []
        if not streams:
            raise PortalError("the desktop didn't share a screen")
        node, props = streams[0]
        self.stream = int(node)
        size = props.get("size", ("(ii)", (0, 0)))[1]
        self.size = (int(size[0]), int(size[1]))
        fd = p.call(SC_IFACE, "OpenPipeWireRemote", "oa{sv}", (self.session, {}))[0]
        raw = fd.to_raw_fd() if hasattr(fd, "to_raw_fd") else int(fd)
        self._start_gst(raw, self.stream)
        log.info("Wayland session ready: stream %s, %sx%s", self.stream, *self.size)

    def _start(self, p: _Portal) -> dict:
        from jeepney import MatchRule, message_bus, new_method_call
        from jeepney.low_level import MessageType
        token = "opendive_" + secrets.token_hex(6)
        path = f"/org/freedesktop/portal/desktop/request/{p.sender}/{token}"
        rule = MatchRule(type="signal", interface=REQ_IFACE, member="Response", path=path)
        with p.lock:
            p.conn.send_and_get_reply(message_bus.AddMatch(rule), timeout=5)
            with p.conn.filter(rule) as queue:
                msg = new_method_call(p.addr(RD_IFACE), "Start", "osa{sv}", (self.session, "", {"handle_token": ("s", token)}))
                reply = p.conn.send_and_get_reply(msg, timeout=10)
                if reply.header.message_type == MessageType.error:
                    raise PortalError(f"Start: {reply.body[0] if reply.body else 'error'}")
                sig = p.conn.recv_until_filtered(queue, timeout=600)   # the person answers a dialog
        code, results = sig.body
        if code != 0:
            raise PortalError("screen sharing wasn't allowed" if code == 1 else f"Start failed (code {code})")
        return {k: v[1] for k, v in results.items()}

    def _start_gst(self, fd: int, node: int) -> None:
        gst = shutil.which("gst-launch-1.0")
        if not gst:
            raise PortalError("gst-launch-1.0 is missing (sudo apt install gstreamer1.0-tools gstreamer1.0-pipewire)")
        self._dir = Path(tempfile.mkdtemp(prefix="opendive-frames-"))
        os.chmod(self._dir, 0o700)
        cmd = [gst, "-q", "pipewiresrc", f"fd={fd}", f"path={node}", "always-copy=true", "keepalive-time=500",
               "!", "videoconvert", "!", "videorate", "!", "video/x-raw,framerate=4/1",
               "!", "jpegenc", "quality=92", "!", "multifilesink", f"location={self._dir}/f%08d.jpg", "max-files=4"]
        # bundled apps set LD_LIBRARY_PATH to their own libs; GStreamer must use the system ones
        env = dict(os.environ)
        for k in ("LD_LIBRARY_PATH", "GST_PLUGIN_PATH", "GST_PLUGIN_SYSTEM_PATH"):
            orig = env.pop(k + "_ORIG", None)
            if orig is not None:
                env[k] = orig
            elif k == "LD_LIBRARY_PATH":
                env.pop(k, None)
        self._gst = subprocess.Popen(cmd, pass_fds=(fd,), env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        os.close(fd)

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def _close_locked(self) -> None:
        if self._gst and self._gst.poll() is None:
            self._gst.terminate()
            try:
                self._gst.wait(2)
            except Exception:
                self._gst.kill()
        self._gst = None
        if self._dir:
            shutil.rmtree(self._dir, ignore_errors=True)
            self._dir = None
        if self.portal:
            if self.session:
                try:
                    from jeepney import DBusAddress, new_method_call
                    a = DBusAddress(self.session, bus_name=PORTAL_BUS, interface="org.freedesktop.portal.Session")
                    self.portal.conn.send(new_method_call(a, "Close"))
                except Exception:
                    pass
            self.portal.close()
        self.portal = None
        self.session = None

    # ---- frames ------------------------------------------------------------
    def grab(self, newer_than: float, timeout: float = 4.0) -> Image.Image:
        """The newest complete frame written after `newer_than` (time.time())."""
        self.ensure()
        end = time.monotonic() + timeout
        last_err = None
        while time.monotonic() < end:
            if self._gst is None or self._gst.poll() is not None:
                err = self._gst.stderr.read().decode(errors="replace")[-400:] if self._gst and self._gst.stderr else ""
                raise PortalError(f"the screen stream stopped. {err}".strip())
            files = sorted(self._dir.glob("f*.jpg")) if self._dir else []
            for f in reversed(files):
                try:
                    if f.stat().st_mtime < newer_than:
                        break
                    im = Image.open(f)
                    im.load()
                    return im.convert("RGB")
                except (OSError, ValueError) as e:   # still being written, or rotated away
                    last_err = e
                    continue
            time.sleep(0.05)
        raise PortalError(f"no screen frame arrived ({last_err or 'timeout'})")

    # ---- input -------------------------------------------------------------
    def _notify(self, method: str, signature: str, *args) -> None:
        self.ensure()
        try:
            self.portal.call(RD_IFACE, method, signature, (self.session, {}) + args)
        except Exception:
            # the session may have been closed (screen sharing stopped): start over once
            self.close()
            self.ensure()
            self.portal.call(RD_IFACE, method, signature, (self.session, {}) + args)

    def move(self, x: float, y: float) -> None:
        w, h = self.size
        x = min(max(float(x), 0), max(w - 1, 0))
        y = min(max(float(y), 0), max(h - 1, 0))
        self._notify("NotifyPointerMotionAbsolute", "oa{sv}udd", self.stream, x, y)
        self.pos = (int(x), int(y))

    def move_by(self, dx: float, dy: float) -> None:
        self._notify("NotifyPointerMotion", "oa{sv}dd", float(dx), float(dy))

    def button(self, name: str, pressed: bool) -> None:
        self._notify("NotifyPointerButton", "oa{sv}iu", BTN.get(name, BTN["left"]), 1 if pressed else 0)

    def axis(self, axis: int, steps: int) -> None:
        self._notify("NotifyPointerAxisDiscrete", "oa{sv}ui", axis, steps)

    def key(self, sym: int, pressed: bool) -> None:
        self._notify("NotifyKeyboardKeysym", "oa{sv}iu", sym, 1 if pressed else 0)


_shared: Optional[RemoteSession] = None
_shared_lock = threading.Lock()


def shared_session() -> RemoteSession:
    """One portal session for the whole app (screen capture, input, iPad remote)."""
    global _shared
    with _shared_lock:
        if _shared is None:
            from .config import Settings

            def get_token() -> str:
                return Settings.load().wayland_restore_token

            def save_token(tok: str) -> None:
                s = Settings.load()
                s.wayland_restore_token = tok
                s.save()

            _shared = RemoteSession(get_token, save_token)
        return _shared


class WaylandCapturer:
    """Drop-in for screen.ScreenCapturer."""

    def __init__(self, max_edge: int = 1280, session: Optional[RemoteSession] = None):
        self.max_edge = max_edge
        self.session = session or shared_session()

    def capture(self) -> Frame:
        full = self.session.grab(newer_than=time.time() - 0.05)
        img = fit(full, self.max_edge)
        logical = self.session.size if self.session.size[0] else full.size
        return Frame(image=img, full=full, logical_size=logical)


class WaylandInput:
    """Drop-in for executor.InputBackend, through the RemoteDesktop portal."""

    def __init__(self, session: Optional[RemoteSession] = None):
        self.s = session or shared_session()

    def position(self):
        # Wayland doesn't tell other apps where the pointer is; report where we last put it,
        # so "pause while you use the mouse" simply never triggers here.
        return self.s.pos

    def move(self, x, y, duration):
        if duration and duration > 0.02:
            x0, y0 = self.s.pos
            steps = max(2, int(duration / 0.016))
            for i in range(1, steps):
                t = i / steps
                t = t * t * (3 - 2 * t)
                self.s.move(x0 + (x - x0) * t, y0 + (y - y0) * t)
                time.sleep(duration / steps)
        self.s.move(x, y)

    def nudge(self):
        # relative, because we don't know where the user's pointer is
        self.s.move_by(-1, 0)
        self.s.move_by(1, 0)

    def click(self, x, y, button="left", clicks=1):
        if x is not None:
            self.s.move(x, y)
        for i in range(clicks):
            self.s.button(button, True)
            time.sleep(0.01)
            self.s.button(button, False)
            if i + 1 < clicks:
                time.sleep(0.05)

    def mouse_down(self):
        self.s.button("left", True)

    def mouse_up(self):
        self.s.button("left", False)

    def key_down(self, k):
        self.s.key(keysym(k), True)

    def key_up(self, k):
        self.s.key(keysym(k), False)

    def hotkey(self, keys):
        syms = [keysym(k) for k in keys]
        for s in syms:
            self.s.key(s, True)
            time.sleep(0.02)
        for s in reversed(syms):
            self.s.key(s, False)

    def write(self, text, interval):
        for ch in text:
            if ch == "\r":
                continue
            sym = char_keysym(ch)
            self.s.key(sym, True)
            self.s.key(sym, False)
            if interval:
                time.sleep(interval)

    def paste(self, text):
        # typing keysyms is reliable on Wayland and leaves the clipboard alone
        self.write(text, 0.002)

    def scroll(self, dx, dy):
        # pyautogui convention: positive dy scrolls up; the portal's positive steps scroll down
        if dy:
            self.s.axis(0, -int(dy))
        if dx:
            self.s.axis(1, int(dx))


class WaylandShortcuts:
    """Global hotkeys through the GlobalShortcuts portal. Same interface as hotkeys.GlobalKeys."""

    def __init__(self, combo: str, on_hotkey: Callable[[], None], on_stop: Callable[[], None]):
        self.combo = combo
        self.on_hotkey = on_hotkey
        self.on_stop = on_stop
        self._thread: Optional[threading.Thread] = None
        self._portal: Optional[_Portal] = None
        self._stop = threading.Event()

    def start(self) -> None:
        p = _Portal()
        res = p.request(GS_IFACE, "CreateSession", "a{sv}", (),
                        {"session_handle_token": ("s", "opendive_" + secrets.token_hex(4))})
        session = res["session_handle"]
        shortcuts = [
            ("summon", {"description": ("s", "Show OpenDive and start listening"),
                        "preferred_trigger": ("s", shortcut_trigger(self.combo))}),
            ("stop", {"description": ("s", "Stop what OpenDive is doing"),
                      "preferred_trigger": ("s", "CTRL+ALT+Escape")}),
        ]
        self._bind(p, session, shortcuts)
        self._portal = p
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, args=(p, session), daemon=True)
        self._thread.start()

    @staticmethod
    def _bind(p: _Portal, session: str, shortcuts) -> None:
        from jeepney import MatchRule, message_bus, new_method_call
        from jeepney.low_level import MessageType
        token = "opendive_" + secrets.token_hex(6)
        path = f"/org/freedesktop/portal/desktop/request/{p.sender}/{token}"
        rule = MatchRule(type="signal", interface=REQ_IFACE, member="Response", path=path)
        with p.lock:
            p.conn.send_and_get_reply(message_bus.AddMatch(rule), timeout=5)
            with p.conn.filter(rule) as queue:
                msg = new_method_call(p.addr(GS_IFACE), "BindShortcuts", "oa(sa{sv})sa{sv}",
                                      (session, shortcuts, "", {"handle_token": ("s", token)}))
                reply = p.conn.send_and_get_reply(msg, timeout=10)
                if reply.header.message_type == MessageType.error:
                    raise PortalError(f"BindShortcuts: {reply.body[0] if reply.body else 'error'}")
                sig = p.conn.recv_until_filtered(queue, timeout=600)
        if sig.body[0] != 0:
            raise PortalError("the keyboard shortcut wasn't allowed")

    def _loop(self, p: _Portal, session: str) -> None:
        from jeepney import MatchRule, message_bus
        rule = MatchRule(type="signal", interface=GS_IFACE, member="Activated", path=PORTAL_PATH)
        try:
            p.conn.send_and_get_reply(message_bus.AddMatch(rule), timeout=5)
            with p.conn.filter(rule) as queue:
                while not self._stop.is_set():
                    try:
                        sig = p.conn.recv_until_filtered(queue, timeout=1.0)
                    except TimeoutError:
                        continue
                    if sig.body[0] != session:
                        continue
                    if sig.body[1] == "summon":
                        self.on_hotkey()
                    elif sig.body[1] == "stop":
                        self.on_stop()
        except Exception as e:
            if not self._stop.is_set():
                log.warning("global shortcut listener stopped: %s", e)

    def stop(self) -> None:
        self._stop.set()
        if self._portal:
            self._portal.close()
            self._portal = None

    def restart(self, combo: str) -> None:
        self.stop()
        if self._thread:
            self._thread.join(2)
        self.combo = combo
        self.start()
