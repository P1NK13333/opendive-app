"""The buttons, links and fields of the window in front, by name, from the system's accessibility service.

With these "click Save" and "show numbers" work at once: no screenshot and no model. macOS and Windows only;
elsewhere, and in apps that don't name their controls, the brain finds the control on the screen as before.
"""
from __future__ import annotations

import logging
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable

from .windows import CannotTell, visible_windows

TIME_LIMIT = 1.2        # s to read a window; some web pages have thousands of controls
MAX_NODES = 3000
MAX_NUMBERS = 60
SHOWN_FOR = 20.0        # s the numbers stay up

log = logging.getLogger("opendive.elements")


@dataclass(frozen=True)
class Control:
    name: str
    box: tuple[int, int, int, int]      # left, top, right, bottom in the points the mouse uses

    @property
    def middle(self) -> tuple[int, int]:
        return (self.box[0] + self.box[2]) // 2, (self.box[1] + self.box[3]) // 2


def controls() -> list[Control]:
    """What can be clicked in the front window. Raises CannotTell when the system doesn't say."""
    read = _mac if sys.platform == "darwin" else _win if sys.platform == "win32" else None
    if read is None:
        raise CannotTell("no accessibility service")
    # On a thread of its own: an app that hangs must not take us with it
    out: list = []

    def work():
        try:
            out.append(read(time.monotonic() + TIME_LIMIT))
        except Exception as e:
            out.append(e)
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(TIME_LIMIT + 1.0)
    if not out:
        raise CannotTell("the app in front doesn't answer")
    if isinstance(out[0], Exception):
        raise CannotTell(f"{type(out[0]).__name__}: {out[0]}")
    return [c for c in out[0] if c.box[2] - c.box[0] >= 4 and c.box[3] - c.box[1] >= 4]


# ---- finding one ---------------------------------------------------------------------------------
def key(name: str) -> str:
    """'Save As…' and 'save as' are the same name."""
    return " ".join(re.sub(r"[^\w\s]|_", " ", name.lower()).split())


def _same_place(a: Control, b: Control) -> bool:
    """One inside the other, like a link and the picture in it."""
    (ax, ay), (bx, by) = a.middle, b.middle
    return (a.box[0] <= bx <= a.box[2] and a.box[1] <= by <= a.box[3]) or \
           (b.box[0] <= ax <= b.box[2] and b.box[1] <= ay <= b.box[3])


def find(name: str, among: list[Control]) -> Control | None:
    """The one control with exactly this name. None when there is none, or when it could be several."""
    hits = [c for c in among if key(c.name) == key(name)]
    if not hits or not all(_same_place(hits[0], h) for h in hits):
        return None
    return hits[0]


def numbered(among: list[Control]) -> list[Control]:
    """The controls to put a number on, in reading order."""
    out: list[Control] = []
    for c in sorted(among, key=lambda c: (c.box[2] - c.box[0]) * (c.box[3] - c.box[1])):     # the smallest wins
        if len(out) < MAX_NUMBERS and not any(abs(c.box[0] - o.box[0]) < 14 and abs(c.box[1] - o.box[1]) < 14
                                              for o in out):
            out.append(c)
    return sorted(out, key=lambda c: (c.box[1] // 16, c.box[0]))


def still_there(c: Control, among: list[Control]) -> bool:
    return any(o.name == c.name and max(abs(a - b) for a, b in zip(o.box, c.box)) <= 6 for o in among)


# Words on a button that sends, buys or deletes: a yes first, like when the brain does it
_SERIOUS = re.compile(
    r"\b(?:send|submit|post|publish|reply|share|tweet|buy|pay|purchase|order|checkout|check out|book|subscribe|donate|"
    r"transfer|confirm|delete|remove|erase|discard|empty|trash|uninstall|reset|format|sign out|log ?out|install|"
    r"shut ?down|restart|don'?t save|unsubscribe|accept|agree|"
    r"verstuur\w*|verzend\w*|plaats\w*|deel|delen|koop|kopen|betaal|betalen|bestel\w*|bevestig\w*|verwijder\w*|wis|"
    r"wissen|afmelden|uitloggen|akkoord|installeer|installeren|"
    r"envoyer|publier|partager|acheter|payer|commander|confirmer|supprimer|effacer|"
    r"senden|absenden|teilen|kaufen|bezahlen|bestellen|best\u00e4tigen|l\u00f6schen|entfernen)\b", re.I)


def serious(name: str) -> bool:
    return bool(_SERIOUS.search(name))


class Controls:
    """Does "click Save", "show numbers" and "seven" for the controller."""

    def __init__(self, executor, ask: Callable[[str], bool], point: Callable[[int, int, str], None],
                 show: Callable[[list], None], read: Callable[[], list[Control]] = controls):
        self.executor, self.ask, self.point, self.show, self.read = executor, ask, point, show, read
        self._numbers: list[Control] = []
        self._until = 0.0

    @property
    def numbers_shown(self) -> bool:
        return bool(self._numbers) and time.monotonic() < self._until

    def hide(self) -> None:
        if self._numbers:
            self._numbers = []
            self.show([])

    def do(self, command) -> str:
        """What was done, for the status line. "" when the brain has to find it on the screen."""
        if command.control == "hide":
            self.hide()
            return command.done
        try:
            if command.control == "number":
                return self._number(int(command.target))
            found = self.read()
        except CannotTell as e:
            log.info("no list of controls: %s", e)
            if command.control in ("show", "number"):
                self.hide()
                return "This app doesn't say where its buttons are, so I can't number them"
            return ""
        if command.control == "show":
            self._numbers, self._until = numbered(found), time.monotonic() + SHOWN_FOR
            if not self._numbers:
                return "I found no buttons to number here"
            self.show(self._numbers)
            return "Say a number to click it"
        c = find(command.target, found)
        if c is None:
            return ""
        if command.control == "point":
            self.point(*c.middle, c.name)
            return command.done
        return self._click(c)

    def _number(self, n: int) -> str:
        shown = self._numbers
        self.hide()
        if not 1 <= n <= len(shown):
            return f"There is no number {n}"
        c = shown[n - 1]
        if not still_there(c, self.read()):
            return "The window changed. Say \u201cshow numbers\u201d again"
        return self._click(c)

    def _click(self, c: Control) -> str:
        name = " ".join(c.name.split())[:60]
        if serious(name):
            if not self.ask(f"Click \u201c{name}\u201d?"):
                return "Left it alone"
            if not still_there(c, self.read()):     # they may have taken a while to answer
                return "The window changed, so I didn't click"
        self.executor.click_at(c.middle, name)
        return f"Clicked {name}" if name else "Clicked it"


# ---- macOS -----------------------------------------------------------------------------------------
_MAC_ROLES = {"AXButton", "AXLink", "AXCheckBox", "AXRadioButton", "AXMenuButton", "AXPopUpButton", "AXTextField",
              "AXTextArea", "AXComboBox", "AXMenuItem", "AXMenuBarItem", "AXDisclosureTriangle", "AXSearchField", "AXSwitch"}
_MAC_ATTRS = ["AXRole", "AXTitle", "AXDescription", "AXPosition", "AXSize", "AXChildren", "AXPlaceholderValue"]


def _mac(deadline: float) -> list[Control]:
    import ApplicationServices as A
    if not A.AXIsProcessTrusted():
        raise CannotTell("Accessibility isn't allowed")
    front = next((w for w in visible_windows() if w.solid and w.pid != os.getpid()), None)
    if front is None:
        raise CannotTell("no window")
    app = A.AXUIElementCreateApplication(front.pid)
    A.AXUIElementSetMessagingTimeout(app, 0.5)
    A.AXUIElementSetAttributeValue(app, "AXManualAccessibility", True)      # Electron apps say nothing without it

    def one(el, attr):
        err, v = A.AXUIElementCopyAttributeValue(el, attr, None)
        return v if err == 0 else None

    def measure(v, kind):
        try:
            ok, p = A.AXValueGetValue(v, kind, None)
            return p if ok else None
        except (TypeError, ValueError):
            return None

    def read(el):
        err, vals = A.AXUIElementCopyMultipleAttributeValues(el, _MAC_ATTRS, 0, None)
        return dict(zip(_MAC_ATTRS, vals)) if err == 0 and vals else {}

    out: list[Control] = []
    window = one(app, "AXFocusedWindow") or one(app, "AXMainWindow")
    bar = one(app, "AXMenuBar")
    todo = [(el, front.box) for el in ([window] if window is not None else [])]
    if bar is not None:
        todo += [(el, None) for el in (one(bar, "AXChildren") or [])]
    seen = 0
    while todo and seen < MAX_NODES and time.monotonic() < deadline:
        el, clip = todo.pop(0)
        seen += 1
        a = read(el)
        role = a.get("AXRole")
        at, size = measure(a.get("AXPosition"), A.kAXValueCGPointType), measure(a.get("AXSize"), A.kAXValueCGSizeType)
        if role in _MAC_ROLES and at and size:
            name = next((v for v in (a.get("AXTitle"), a.get("AXDescription"), a.get("AXPlaceholderValue"))
                         if isinstance(v, str) and v.strip()), "")
            box = (int(at.x), int(at.y), int(at.x + size.width), int(at.y + size.height))
            c = Control(name, box)
            if clip is None or _inside(c, clip):
                out.append(c)
        children = a.get("AXChildren")
        if clip is not None and role not in ("AXButton", "AXTextField", "AXTextArea") and hasattr(children, "__len__"):
            todo += [(ch, clip) for ch in children]
    return out


def _inside(c: Control, box) -> bool:
    x, y = c.middle
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


# ---- Windows ---------------------------------------------------------------------------------------------
_WIN_TYPES = {50000, 50002, 50003, 50004, 50005, 50007, 50011, 50013, 50019, 50024, 50031}


def _win(deadline: float) -> list[Control]:
    import ctypes

    import comtypes
    import comtypes.client
    comtypes.CoInitialize()
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as U
    uia = comtypes.client.CreateObject("{ff48dba4-60ef-4201-aa87-54103eef594e}", interface=U.IUIAutomation)
    user = ctypes.WinDLL("user32")
    user.GetForegroundWindow.restype = ctypes.c_void_p
    hwnd = user.GetForegroundWindow()
    if not hwnd:
        raise CannotTell("no window")
    window = uia.ElementFromHandle(hwnd)
    if window.CurrentProcessId == os.getpid():
        raise CannotTell("our own window is in front")
    # everything is fetched in one go: asking the other app control by control takes far longer
    want = uia.CreateCacheRequest()
    for prop in (U.UIA_NamePropertyId, U.UIA_ControlTypePropertyId, U.UIA_BoundingRectanglePropertyId):
        want.AddProperty(prop)
    shown = uia.CreateAndCondition(uia.CreatePropertyCondition(U.UIA_IsOffscreenPropertyId, False),
                                   uia.CreatePropertyCondition(U.UIA_IsEnabledPropertyId, True))
    found = window.FindAllBuildCache(U.TreeScope_Descendants, shown, want)
    out = []
    for i in range(min(found.Length, MAX_NODES)):
        if time.monotonic() > deadline:
            break
        el = found.GetElement(i)
        if el.CachedControlType in _WIN_TYPES:
            r = el.CachedBoundingRectangle
            out.append(Control(el.CachedName or "", (r.left, r.top, r.right, r.bottom)))
    return out
