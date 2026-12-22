"""Global keyboard shortcuts: the summon hotkey and double-Esc to stop."""
from __future__ import annotations

import time
from typing import Callable


class GlobalKeys:
    def __init__(self, combo: str, on_hotkey: Callable[[], None], on_double_esc: Callable[[], None]):
        self.combo = combo
        self.on_hotkey = on_hotkey
        self.on_double_esc = on_double_esc
        self._listener = None
        self._last_esc = 0.0

    def start(self) -> None:
        from pynput import keyboard

        hk = keyboard.HotKey(keyboard.HotKey.parse(self.combo), self.on_hotkey)

        def on_press(key):
            try:
                canon = self._listener.canonical(key)
            except Exception:
                canon = key
            hk.press(canon)
            if key == keyboard.Key.esc:
                now = time.monotonic()
                if now - self._last_esc < 1.0:
                    self._last_esc = 0.0
                    self.on_double_esc()
                else:
                    self._last_esc = now

        def on_release(key):
            try:
                canon = self._listener.canonical(key)
            except Exception:
                canon = key
            hk.release(canon)

        self._listener = keyboard.Listener(on_press=on_press, on_release=on_release)
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener:
            self._listener.stop()
            self._listener = None

    def restart(self, combo: str) -> None:
        self.stop()
        self.combo = combo
        self.start()
