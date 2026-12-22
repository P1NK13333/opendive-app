"""'Check my computer': does everything OpenDive depends on work, and if not, what to do about it."""
from __future__ import annotations

import ctypes
import sys
import time
from dataclasses import dataclass

from .config import connection_help

SETTINGS = "System Settings \u203a Privacy & Security"


@dataclass
class Check:
    name: str
    ok: bool
    text: str


def run_checks(app) -> list[Check]:
    """`app` is the controller. Takes a few seconds; run it on a thread of its own."""
    out = []
    for name, fn in (("Seeing the screen", _screen), ("Mouse and keyboard", _control), ("Hotkey", _hotkey),
                     ("Microphone", _microphone), ("Brain", _brain), ("Listening filter", _filter),
                     ("Buttons by name", _buttons)):
        try:
            result = fn(app)
        except Exception as e:
            result = (False, f"{type(e).__name__}: {e}")
        if result:
            out.append(Check(name, *result))
    return out


def _screen(app):
    from .platform_utils import mac_permissions
    if not mac_permissions(prompt=False)["screen_recording"]:
        return False, f"Allow OpenDive under {SETTINGS} \u203a Screen Recording, then restart it."
    frame = app.capturer.capture()
    low, high = frame.full.convert("L").getextrema()
    if low == high and frame.hidden is None:
        return False, "The picture of the screen is completely blank. Something is blocking screen capture."
    return True, f"Works ({frame.full.size[0]}\u00d7{frame.full.size[1]})."


def _control(app):
    from .platform_utils import mac_permissions
    if not mac_permissions(prompt=False)["accessibility"]:
        return False, f"Allow OpenDive under {SETTINGS} \u203a Accessibility, then restart it."
    app.executor.backend.position()
    return True, "OpenDive may use them."


def _input_monitoring() -> bool:
    if sys.platform != "darwin":
        return True
    iokit = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/IOKit.framework/IOKit")
    iokit.IOHIDCheckAccess.restype = ctypes.c_uint32
    return iokit.IOHIDCheckAccess(ctypes.c_uint32(1)) == 0      # listening to the keyboard: granted


def _hotkey(app):
    if app.keys_problem:
        return False, f"It couldn't be set up ({app.keys_problem}). Try another one in Settings."
    if not _input_monitoring():
        return False, f"Allow OpenDive under {SETTINGS} \u203a Input Monitoring, then restart it."
    return True, f"{app._pretty_hotkey()} brings up OpenDive."


def _microphone(app):
    import numpy as np
    import sounddevice as sd
    from .voice import RATE
    try:
        sound = sd.rec(int(0.4 * RATE), samplerate=RATE, channels=1, dtype="float32")
        end = time.monotonic() + 3
        while sd.get_stream().active and time.monotonic() < end:
            time.sleep(0.05)
        sd.stop()
        name = sd.query_devices(kind="input")["name"]
    except Exception as e:
        return False, f"No microphone could be opened ({e}). Connect one, or type instead."
    if not np.any(sound):
        return False, (f"\u201c{name}\u201d gives only silence. It may be muted, or OpenDive may not be allowed to use it"
                       + (f": look under {SETTINGS} \u203a Microphone." if sys.platform == "darwin" else
                          ": look under Settings \u203a Privacy & security \u203a Microphone." if sys.platform == "win32" else "."))
    return True, f"Hears you through \u201c{name}\u201d."


def _local_model(settings):
    import httpx
    r = httpx.get(settings.local_base_url.rstrip("/") + "/models", timeout=5,
                  headers={"Authorization": f"Bearer {settings.local_api_key}"})
    r.raise_for_status()
    names = [m.get("id", "") for m in r.json().get("data", [])]
    if settings.local_model and settings.local_model not in names:
        return False, (f"The server answers, but doesn't have the model \u201c{settings.local_model}\u201d. "
                       "Load it there, or pick another with \u201cFind models\u201d in Settings.")
    return True, f"Your local model answers ({settings.local_model or names[0] if names else 'no model loaded'})."


def _claude_model(client, model: str):
    client.with_options(max_retries=0, timeout=10).models.retrieve(model)
    return True, f"Claude answers ({model})."


def _brain(app):
    s = app.s
    try:
        return _claude_model(app.brain().client, s.claude_model) if s.resolved_backend() == "claude" else _local_model(s)
    except Exception as e:
        return False, connection_help(e, s) or f"It doesn't answer ({type(e).__name__}: {e})."


def _filter(app):
    s = app.s
    if not s.always_listen:
        return None
    if s.intent_backend == "claude":
        if s.resolved_backend() == "claude" or s.claude_available():
            return True, "Uses Claude."
        return False, "It's set to Claude, but no Claude account is connected. Only the wake word works."
    try:
        return _local_model(s)
    except Exception:
        return False, (f"No local model answers at {s.local_base_url}. Until it does, start with "
                       f"\u201c{(s.wake_words or ['OpenDive'])[0]}\u201d, or set the filter to Claude in Settings.")


def _buttons(app):
    from .elements import controls
    from .windows import CannotTell
    if sys.platform not in ("darwin", "win32"):
        return None
    try:
        n = len(controls())
    except CannotTell as e:
        # not a fault: with only our own window open there's nothing to read
        return True, f"Nothing to read right now ({e}). Try again with another app in front."
    return True, f"\u201cClick Save\u201d and \u201cshow numbers\u201d work at once in the app in front ({n} found)."
