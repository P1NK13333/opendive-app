"""Runs computer actions (the members of Claude's computer toolset) on the real machine.

Both brains (Claude and the local LLM) speak the same action vocabulary, so this one
executor serves both.
"""
from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from .screen import Frame, ScreenCapturer, screen_changed
from .windows import privacy

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"

SPEEDS = {
    #             move s, pause s, type interval s
    "deliberate": (0.35, 0.25, 0.03),
    "balanced":   (0.12, 0.08, 0.008),
    "fast":       (0.0, 0.02, 0.0),
}

# Drawing: seconds between mouse points. Apps read the mouse 60-120 times a second and skip
# what they miss, so going much faster cuts corners off curves.
DRAW_INTERVAL = {"deliberate": 0.016, "balanced": 0.008, "fast": 0.004}
DRAW_DWELL = 0.02        # rest at the start and end of a stroke
MAX_DRAW_SECONDS = 300

# Longer text is pasted. Typing takes about 0.02 s a letter, pasting 0.2 s in all.
TYPE_MAX = 60 if IS_MAC or IS_WIN else 200     # terminals on Linux don't paste with Ctrl+V

# After an action the screen needs a moment to react. Looking too soon costs a whole extra round with the
# model, so wait for it to come to rest, but not for long: videos and spinners never do.
SETTLE_FIRST = 0.12
SETTLE_AGAIN = 0.06
SETTLE_MAX = 0.6
SLOW_REACTION = 0.4      # look once more after this long when a click seems to have done nothing
CLICKS = ("left_click", "right_click", "middle_click", "double_click", "triple_click")
SAME_SPOT = 8            # points
MAX_DEAD_CLICKS = 2      # how often the same click may do nothing before it's refused

_KEY_ALIASES = {
    "return": "enter", "kp_enter": "enter", "enter": "enter",
    "escape": "esc", "esc": "esc",
    "control": "ctrl", "ctrl": "ctrl", "control_l": "ctrl", "control_r": "ctrl",
    "alt": "alt", "alt_l": "alt", "alt_r": "alt", "option": "option" if IS_MAC else "alt",
    "shift": "shift", "shift_l": "shift", "shift_r": "shift",
    "cmd": "command" if IS_MAC else "win", "command": "command" if IS_MAC else "win",
    "super": "command" if IS_MAC else "win", "super_l": "command" if IS_MAC else "win",
    "meta": "command" if IS_MAC else "win", "win": "command" if IS_MAC else "win",
    "windows": "command" if IS_MAC else "win",
    "backspace": "backspace", "back_space": "backspace",
    "delete": "delete", "del": "delete",
    "tab": "tab", "space": "space", " ": "space",
    "page_up": "pageup", "pageup": "pageup", "prior": "pageup",
    "page_down": "pagedown", "pagedown": "pagedown", "next": "pagedown",
    "home": "home", "end": "end", "insert": "insert",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "arrowup": "up", "arrowdown": "down", "arrowleft": "left", "arrowright": "right",
    "caps_lock": "capslock", "capslock": "capslock",
    "print": "printscreen", "minus": "-", "plus": "+", "equal": "=", "comma": ",",
    "period": ".", "slash": "/", "backslash": "\\", "semicolon": ";", "apostrophe": "'",
    "grave": "`", "bracketleft": "[", "bracketright": "]",
}


def map_key(name: str) -> str:
    k = name.strip()
    low = k.lower()
    if low in _KEY_ALIASES:
        return _KEY_ALIASES[low]
    if low.startswith("f") and low[1:].isdigit():
        return low
    if len(k) == 1:
        return k.lower() if k.isalpha() else k
    return low.replace("_", "")


def parse_combo(text: str) -> list[str]:
    parts = [p for p in text.replace(" ", "").split("+")] if text.strip() != "+" else ["+"]
    # "ctrl++" -> ["ctrl", "+"]
    if text.endswith("++"):
        parts = [p for p in text[:-2].split("+") if p] + ["+"]
    return [map_key(p) for p in parts if p]


class Cancelled(Exception):
    pass


class ActionError(Exception):
    pass


class InputBackend:
    """Thin wrapper so tests can swap in a fake."""

    def __init__(self):
        import pyautogui
        pyautogui.FAILSAFE = True   # slam the mouse into a corner to abort
        pyautogui.PAUSE = 0
        self.g = pyautogui

    def position(self):
        p = self.g.position()
        return int(p[0]), int(p[1])

    def move(self, x, y, duration):
        self.g.moveTo(x, y, duration=duration)

    def click(self, x, y, button="left", clicks=1):
        if x is None:
            self.g.click(button=button, clicks=clicks, interval=0.05)
        else:
            self.g.click(x=x, y=y, button=button, clicks=clicks, interval=0.05)

    def drag(self, x, y, duration):
        """Move while the left button is held. macOS apps ignore plain moves here; they need drag events."""
        self.g.dragTo(x, y, duration=duration, button="left", mouseDownUp=False)

    def mouse_down(self):
        self.g.mouseDown()

    def mouse_up(self):
        # Letting go must always work, even in an emergency-stop corner; otherwise the button stays held.
        failsafe, self.g.FAILSAFE = self.g.FAILSAFE, False
        try:
            self.g.mouseUp()
        finally:
            self.g.FAILSAFE = failsafe

    def nudge(self):
        """One pixel aside and back: counts as someone using the mouse, but nobody sees it."""
        x, y = self.position()
        step = 1 if x <= 0 else -1      # away from the edge of the screen, where it wouldn't move
        if IS_WIN:
            # pyautogui moves with SetCursorPos, which Windows doesn't see as activity
            import ctypes
            for dx in (step, -step):
                ctypes.windll.user32.mouse_event(0x0001, dx, 0, 0, 0)    # MOUSEEVENTF_MOVE, relative
            return
        failsafe, self.g.FAILSAFE = self.g.FAILSAFE, False     # a mouse parked in a corner isn't an emergency
        try:
            self.g.moveTo(x + step, y)
            if self.position() == (x + step, y):     # else the user has just taken it
                self.g.moveTo(x, y)
        finally:
            self.g.FAILSAFE = failsafe

    def key_down(self, k):
        self.g.keyDown(k)

    def key_up(self, k):
        self.g.keyUp(k)

    def hotkey(self, keys):
        self.g.hotkey(*keys, interval=0.02)

    def write(self, text, interval):
        self.g.write(text, interval=interval)

    def paste(self, text):
        import pyperclip
        try:
            old = pyperclip.paste()
        except Exception:
            old = None
        pyperclip.copy(text)
        time.sleep(0.05)
        self.g.hotkey("command" if IS_MAC else "ctrl", "v", interval=0.02)
        time.sleep(0.15)
        if old is not None:
            try:
                pyperclip.copy(old)
            except Exception:
                pass

    def scroll(self, dx, dy):
        if dy:
            self.g.scroll(dy)
        if dx:
            if IS_WIN:
                # pyautogui has no horizontal scroll on Windows; Shift+wheel works in most apps
                self.g.keyDown("shift")
                try:
                    self.g.scroll(-dx * 120)
                finally:
                    self.g.keyUp("shift")
            else:
                self.g.hscroll(dx)


@dataclass
class ActionResult:
    text: str = "OK"
    image_b64: Optional[str] = None   # PNG, base64
    is_error: bool = False


class Executor:
    def __init__(
        self,
        capturer: ScreenCapturer,
        backend: Optional[InputBackend] = None,
        speed: str = "balanced",
        pause_when_user_moves: bool = True,
        on_status: Callable[[str], None] = lambda s: None,
        before_capture: Callable[[], None] = lambda: None,
        after_capture: Callable[[], None] = lambda: None,
    ):
        self.capturer = capturer
        self._backend = backend
        self.speed = speed
        self.pause_when_user_moves = pause_when_user_moves
        self.on_status = on_status
        self.before_capture = before_capture
        self.after_capture = after_capture
        self.stop_event = threading.Event()
        self._acting = threading.Lock()     # held during an action, so zen mode's jiggle stays out of it
        self.frame: Optional[Frame] = None
        self._last_agent_pos: Optional[tuple[int, int]] = None
        self.log: list[str] = []   # short record of this task's actions, used for learning
        self.acted_at: Optional[float] = None    # when something was last done that no screenshot has seen
        self.ignore_area = None    # our own bar, which changes while we work
        self._clicks: list = []    # clicks no screenshot has seen the result of: (name, point)
        self._dead: list = []      # clicks that changed nothing: [name, point, times]

    @property
    def backend(self) -> InputBackend:
        if self._backend is None:
            self._backend = InputBackend()
        return self._backend

    def begin(self) -> None:
        """A new task: forget what the last one did."""
        self.stop_event.clear()
        self.acted_at = None
        self.log = []
        self._clicks, self._dead = [], []

    # ---- helpers -------------------------------------------------------
    def _timing(self):
        return SPEEDS.get(self.speed, SPEEDS["balanced"])

    def check_stop(self):
        if self.stop_event.is_set():
            raise Cancelled()

    def sleep(self, seconds: float):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.check_stop()
            time.sleep(min(0.05, max(0.0, end - time.monotonic())))

    def _yield_to_user(self):
        """If the person grabbed the mouse, wait until they let go."""
        if not self.pause_when_user_moves or self._last_agent_pos is None:
            return
        pos = self.backend.position()
        lx, ly = self._last_agent_pos
        if abs(pos[0] - lx) + abs(pos[1] - ly) < 12:
            return
        self.on_status("Paused - you're using the mouse")
        still_since = time.monotonic()
        last = pos
        while time.monotonic() - still_since < 1.5:
            self.check_stop()
            time.sleep(0.1)
            cur = self.backend.position()
            if abs(cur[0] - last[0]) + abs(cur[1] - last[1]) > 2:
                still_since = time.monotonic()
                last = cur
        self._last_agent_pos = last
        self.on_status("Resuming")

    def screenshot(self) -> Frame:
        self.before_capture()
        try:
            last = self.frame
            self.frame = self._settled() if self.acted_at is not None else self.capturer.capture()
            if self._clicks:
                clicks, self._clicks = self._clicks, []
                self._judge(clicks, last)
        finally:
            self.after_capture()
        return self.frame

    def _judge(self, clicks: list, last: Optional[Frame]) -> None:
        """Did these clicks do anything?"""
        if last is None:
            return
        if not screen_changed(last, self.frame, self.ignore_area, 0.0):
            self.sleep(SLOW_REACTION)       # some apps take a moment
            self.frame = self.capturer.capture()
        if screen_changed(last, self.frame, self.ignore_area, 0.0):
            self._dead = []
            return
        for name, xy in clicks:
            known = self._dead_click(name, xy)
            if known:
                known[2] += 1
            else:
                self._dead.append([name, xy, 1])

    def _dead_click(self, name: str, xy) -> Optional[list]:
        return next((d for d in self._dead if d[0] == name and abs(d[1][0] - xy[0]) <= SAME_SPOT
                     and abs(d[1][1] - xy[1]) <= SAME_SPOT), None)

    def click_at(self, xy: tuple[int, int], name: str = "") -> None:
        """Click a control whose place the system told us, without a screenshot."""
        self.check_stop()
        self._yield_to_user()
        problem = privacy.keyboard_problem()
        if problem:
            raise ActionError(problem)
        with self._acting:
            self._move(xy)
            self.backend.click(None, None)
        self.log.append(f"clicked {name}".strip())
        self.acted_at = time.monotonic()

    def screen_note(self) -> str:
        """What the model should know about the latest screenshot. Empty when there's nothing special."""
        notes = []
        if self._dead:
            notes.append("The screen looks exactly the same after your last click. It may have missed: check where "
                         "the target really is, or try a keyboard shortcut or another way, instead of repeating it.")
        if self.frame is not None and self.frame.hidden is not None:
            notes.append(f"The plain dark area is hidden from you on purpose, because {privacy.why()}. Don't try to "
                         "get around that; ask the user to do that part.")
        return " ".join(notes)

    def _settled(self) -> Frame:
        start, self.acted_at = self.acted_at, None
        self.sleep(max(0.0, start + SETTLE_FIRST - time.monotonic()))
        frame = self.capturer.capture()
        while time.monotonic() - start < SETTLE_MAX:
            self.sleep(SETTLE_AGAIN)
            last, frame = frame, self.capturer.capture()
            if not screen_changed(last, frame, self.ignore_area, 0.003):
                break
        return frame

    def zoom(self, inp: dict):
        if self.frame is None:
            self.screenshot()
        region = inp.get("region")
        if not region or len(region) != 4:
            raise ActionError("zoom needs region [x0, y0, x1, y1]")
        return self.frame.zoom(region, self.capturer.max_edge)

    def _xy(self, coord) -> Optional[tuple[int, int]]:
        if coord is None:
            return None
        if self.frame is None:
            self.screenshot()
        if not isinstance(coord, (list, tuple)) or len(coord) != 2:
            raise ActionError(f"coordinate must be [x, y], got {coord!r}")
        x, y = self.frame.to_screen(float(coord[0]), float(coord[1]))
        if self.frame.is_hidden(x, y):
            raise ActionError(f"that spot is hidden from you, because {privacy.why()}")
        # stay 2px off the exact corners, which are pyautogui's emergency-stop zones
        lw, lh = self.frame.logical_size
        return min(max(x, 2), lw - 3), min(max(y, 2), lh - 3)

    def _move(self, xy):
        move_t, _, _ = self._timing()
        self.backend.move(xy[0], xy[1], move_t)
        self._last_agent_pos = xy

    def _drag(self, xy, duration=0.0):
        """Move with the button held. Backends without a separate drag event just move."""
        getattr(self.backend, "drag", self.backend.move)(int(xy[0]), int(xy[1]), duration)

    def _draw(self, inp: dict) -> ActionResult:
        """Trace an SVG drawing with the mouse, inside one rectangle of the screen."""
        from .drawing import DrawingError, plan
        box = inp.get("canvas")
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            raise ActionError("draw needs canvas [x0, y0, x1, y1]")
        xs, ys = sorted((box[0], box[2])), sorted((box[1], box[3]))
        a, b = self._xy([xs[0], ys[0]]), self._xy([xs[1], ys[1]])
        if b[0] - a[0] < 20 or b[1] - a[1] < 20:
            raise ActionError("canvas is too small; give the whole blank drawing area")
        try:
            p = plan(str(inp.get("svg") or ""), (*a, *b), str(inp.get("style") or "clean"))
        except DrawingError as e:
            raise ActionError(str(e)) from None

        interval = DRAW_INTERVAL.get(self.speed, DRAW_INTERVAL["balanced"])
        estimate = p.points * max(interval, 0.012 if IS_MAC else 0) + len(p.strokes) * (2 * DRAW_DWELL + 0.02)
        if estimate > MAX_DRAW_SECONDS:
            raise ActionError(f"this would take about {estimate / 60:.0f} minutes; use fewer details or less "
                              "shading, or the app's fill bucket for solid areas")
        for i, stroke in enumerate(p.strokes):
            if i % 10 == 0:
                self.on_status(f"Drawing {i * 100 // len(p.strokes)}%")
            self._trace(stroke, interval)
        note = f"Drew {len(p.strokes)} strokes."
        if p.clipped:
            note += " Parts outside the canvas were left out."
        if p.skipped:
            note += f" Not supported, skipped: {', '.join(p.skipped)}."
        return ActionResult(text=note + " Take a screenshot to check it.")

    def _trace(self, stroke, interval: float):
        """One pen stroke. If the person takes the mouse, lift the pen, wait, and carry on from there."""
        i = 0
        while i < len(stroke):
            self.check_stop()
            self._yield_to_user()
            start = (int(stroke[i][0]), int(stroke[i][1]))
            self.backend.move(start[0], start[1], 0)
            self._last_agent_pos = start
            taken = False
            self.backend.mouse_down()
            try:
                self.sleep(DRAW_DWELL)
                if len(stroke) == 1:      # a dot: some apps need a little movement to leave a mark
                    self._drag((start[0] + 1, start[1]))
                    self._last_agent_pos = (start[0] + 1, start[1])
                i += 1
                while i < len(stroke):
                    self.check_stop()
                    if self._user_took_mouse(stroke[max(0, i - 6):i]):
                        taken = True
                        break
                    t = time.monotonic()
                    self._drag(stroke[i])
                    self._last_agent_pos = (int(stroke[i][0]), int(stroke[i][1]))
                    time.sleep(max(0.0, interval - (time.monotonic() - t)))
                    i += 1
                if not taken:
                    self.sleep(DRAW_DWELL)
            finally:
                self.backend.mouse_up()
            if taken:
                i -= 1       # resume from the last point that was drawn

    def _user_took_mouse(self, recent) -> bool:
        """The reported position can lag a few points behind, so compare with the last few."""
        if not self.pause_when_user_moves:
            return False
        x, y = self.backend.position()
        return all(abs(x - px) + abs(y - py) > 25 for px, py in recent)

    def _with_modifiers(self, mods: Optional[str], fn):
        keys = parse_combo(mods) if mods else []
        for k in keys:
            self.backend.key_down(k)
        try:
            fn()
        finally:
            for k in reversed(keys):
                self.backend.key_up(k)

    # ---- main entry ----------------------------------------------------
    def jiggle(self):
        """Zen mode: register as mouse activity, unless there is some already."""
        if not self._acting.acquire(blocking=False):
            return
        try:
            pos = self.backend.position()
            time.sleep(0.05)
            if self.backend.position() == pos:
                self.backend.nudge()
        finally:
            self._acting.release()

    def run(self, name: str, inp: dict) -> ActionResult:
        if name in ("screenshot", "zoom", "cursor_position", "wait"):
            return self._logged_run(name, inp)
        with self._acting:
            return self._logged_run(name, inp)

    def _logged_run(self, name: str, inp: dict) -> ActionResult:
        acts = name not in ("screenshot", "zoom", "cursor_position")
        if acts:
            detail = inp.get("text") or inp.get("scroll_direction") or ""
            self.log.append(f"{name}({str(detail)[:40]})" if detail else name)
        try:
            res = self._run(name, inp)
            if acts:
                self.acted_at = time.monotonic()
            return res
        except Exception as e:
            if type(e).__name__ == "FailSafeException":
                # the person slammed the mouse into a screen corner: emergency stop
                self.stop_event.set()
                raise Cancelled() from e
            raise

    def _run(self, name: str, inp: dict) -> ActionResult:
        self.check_stop()
        if name not in ("screenshot", "zoom", "cursor_position", "wait"):
            self._yield_to_user()
        if name in ("type", "key", "hold_key"):
            problem = privacy.keyboard_problem()
            if problem:
                raise ActionError(problem)
        _, pause, interval = self._timing()
        from .screen import to_png_b64

        if name == "screenshot":
            f = self.screenshot()
            return ActionResult(text=f"Screenshot {f.size[0]}x{f.size[1]}", image_b64=to_png_b64(f.image))

        if name == "zoom":
            return ActionResult(text="Zoomed", image_b64=to_png_b64(self.zoom(inp)))

        if name == "cursor_position":
            if self.frame is None:
                self.screenshot()
            x, y = self.backend.position()
            sx, sy = self.frame.from_screen(x, y)
            return ActionResult(text=f"X={sx},Y={sy}")

        if name in CLICKS:
            xy = self._xy(inp.get("coordinate"))
            if xy:
                dead = self._dead_click(name, xy)
                if dead and dead[2] >= MAX_DEAD_CLICKS:
                    raise ActionError(f"not done: this same click already changed nothing {dead[2]} times. "
                                      "Use another way, or tell the user what is in the way.")
                self._clicks.append((name, xy))
            button = {"right_click": "right", "middle_click": "middle"}.get(name, "left")
            clicks = {"double_click": 2, "triple_click": 3}.get(name, 1)

            def do():
                if xy:
                    self._move(xy)
                self.backend.click(None, None, button=button, clicks=clicks)
            self._with_modifiers(inp.get("text"), do)
            self.sleep(pause)
            return ActionResult()

        if name == "left_click_drag":
            a = self._xy(inp.get("start_coordinate"))
            b = self._xy(inp.get("coordinate"))
            if not a or not b:
                raise ActionError("left_click_drag needs start_coordinate and coordinate")

            def do():
                self._move(a)
                self.backend.mouse_down()
                try:
                    self._drag(b, max(0.25, self._timing()[0]))
                finally:
                    self.backend.mouse_up()
                self._last_agent_pos = b
            self._with_modifiers(inp.get("text"), do)
            self.sleep(pause)
            return ActionResult()

        if name == "draw":
            return self._draw(inp)

        if name == "mouse_move":
            xy = self._xy(inp.get("coordinate"))
            if not xy:
                raise ActionError("mouse_move needs coordinate")
            self._move(xy)
            return ActionResult()

        if name == "left_mouse_down":
            self.backend.mouse_down()
            return ActionResult()

        if name == "left_mouse_up":
            self.backend.mouse_up()
            return ActionResult()

        if name == "scroll":
            direction = inp.get("scroll_direction", "down")
            amount = int(inp.get("scroll_amount", 3) or 3)
            xy = self._xy(inp.get("coordinate"))
            # pyautogui units differ: Windows wants wheel delta (120 per notch),
            # macOS scrolls in lines, X11 in button clicks.
            notch = 120 if IS_WIN else (5 if IS_MAC else 1)
            dx = {"left": -amount, "right": amount}.get(direction, 0) * (5 if IS_MAC else 1)
            dy = {"up": amount, "down": -amount}.get(direction, 0) * notch

            def do():
                if xy:
                    self._move(xy)
                self.backend.scroll(dx, dy)
            self._with_modifiers(inp.get("text"), do)
            self.sleep(pause)
            return ActionResult()

        if name == "type":
            text = str(inp.get("text", ""))
            if not text:
                return ActionResult()
            if text.isascii() and len(text) <= TYPE_MAX and "\n" not in text:
                self.backend.write(text, interval)
            else:
                # Unicode and long text: paste through the clipboard (restored afterwards)
                self.backend.paste(text)
            self.sleep(pause)
            return ActionResult()

        if name == "key":
            combo = parse_combo(str(inp.get("text", "")))
            if not combo:
                raise ActionError("key needs text")
            repeat = max(1, min(100, int(inp.get("repeat", 1) or 1)))
            for _ in range(repeat):
                self.check_stop()
                self.backend.hotkey(combo)
            self.sleep(pause)
            return ActionResult()

        if name == "hold_key":
            combo = parse_combo(str(inp.get("text", "")))
            duration = min(300.0, float(inp.get("duration", 1) or 1))
            for k in combo:
                self.backend.key_down(k)
            try:
                self.sleep(duration)
            finally:
                for k in reversed(combo):
                    self.backend.key_up(k)
            return ActionResult()

        if name == "wait":
            self.sleep(min(300.0, float(inp.get("duration", 1) or 1)))
            return ActionResult()

        raise ActionError(f"Unknown action {name!r}")
