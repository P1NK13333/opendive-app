"""Zen mode: keep the computer awake with a mouse jiggle nobody sees.

Twice a minute the pointer goes one pixel aside and straight back. To the computer that is someone using the
mouse, so the screen stays on, nothing locks and it doesn't go to sleep. Off unless the user switches it on.
"""
from __future__ import annotations

import logging
import re
import threading
from typing import Callable

from .talk import request_key

log = logging.getLogger("opendive.zen")

INTERVAL = 30.0      # seconds; the shortest sleep and screen saver timers are a minute
GIVE_UP_AFTER = 3    # failures in a row

_ZEN = r"(?:the )?zen(?: ?mode| ?modus)"
_ON = re.compile(rf"{_ZEN}(?: on| aan)?|(?:turn|switch) (?:on {_ZEN}|{_ZEN} on)|(?:start|enable|activate|enter|go into) {_ZEN}|"
                 rf"zet {_ZEN} aan|(?:keep|hou) (?:the|my|this|mijn|de) (?:computer|mac|pc|laptop|screen|scherm) (?:awake|on|wakker|aan)")
_OFF = re.compile(rf"{_ZEN} (?:off|uit)|(?:turn|switch) (?:off {_ZEN}|{_ZEN} off)|"
                  rf"(?:stop|disable|deactivate|exit|leave|end) {_ZEN}|zet {_ZEN} uit")


def zen_command(text: str) -> bool | None:
    """True: switch it on. False: switch it off. None: these words are about something else."""
    said = re.sub(r",? please$", "", request_key(text))
    return True if _ON.fullmatch(said) else False if _OFF.fullmatch(said) else None


class ZenMode:
    def __init__(self, jiggle: Callable[[], None], on_trouble: Callable[[str], None] = lambda why: None,
                 interval: float = INTERVAL):
        self.jiggle = jiggle
        self.on_trouble = on_trouble     # it can't do its job and has switched itself off
        self.interval = interval
        self._off: threading.Event | None = None

    @property
    def on(self) -> bool:
        return self._off is not None and not self._off.is_set()

    def start(self) -> None:
        if not self.on:
            self._off = threading.Event()
            threading.Thread(target=self._work, args=(self._off,), daemon=True).start()

    def stop(self) -> None:
        if self._off:
            self._off.set()

    def _work(self, off: threading.Event) -> None:
        worked, failures = False, 0
        while not off.is_set():
            try:
                self.jiggle()
                worked, failures = True, 0
            except Exception as e:
                failures += 1
                log.warning("jiggle: %s: %s", type(e).__name__, e)
                # Never worked: most likely not allowed. Trying again could bring the same question up again.
                if not off.is_set() and (not worked or failures >= GIVE_UP_AFTER):
                    off.set()
                    self.on_trouble(str(e))
            off.wait(self.interval)
