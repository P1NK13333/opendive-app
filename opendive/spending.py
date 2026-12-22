"""What Claude has cost today, on this computer, and the daily limit the user can set."""
from __future__ import annotations

import json
import threading
from datetime import date
from pathlib import Path

# $ per million tokens (input, output, cache read, cache write) - Claude API list prices
PRICES = {
    "claude-opus-5-5": (4.0, 20.0, 0.20, 5.0),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10, 2.5),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
    "claude-fable-5-2": (8.0, 40.0, 0.20, 10.0),
}


def cost_of(model: str, usage) -> float:
    """Dollars, estimated from the list prices."""
    if not usage:
        return 0.0
    pin, pout, pread, pwrite = PRICES.get(model, PRICES["claude-opus-5-5"])
    mult = 2.0 if getattr(usage, "speed", None) == "fast" else 1.0
    return (
        (usage.input_tokens or 0) * pin
        + (usage.output_tokens or 0) * pout
        + (getattr(usage, "cache_read_input_tokens", 0) or 0) * pread
        + (getattr(usage, "cache_creation_input_tokens", 0) or 0) * pwrite
    ) / 1e6 * mult


class LimitReached(Exception):
    pass


class Spending:
    def __init__(self, path: Path | None = None):
        """Without a path it's only kept in memory."""
        self.path = path
        self._lock = threading.Lock()
        self._day, self._spent = "", 0.0
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path else {}
            self._day, self._spent = str(data.get("day", "")), float(data.get("spent", 0))
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def _roll(self) -> None:
        today = date.today().isoformat()
        if self._day != today:
            self._day, self._spent = today, 0.0

    @property
    def today(self) -> float:
        with self._lock:
            self._roll()
            return self._spent

    def add(self, dollars: float) -> None:
        with self._lock:
            self._roll()
            self._spent += dollars
            if self.path:
                try:
                    self.path.write_text(json.dumps({"day": self._day, "spent": round(self._spent, 6)}), encoding="utf-8")
                except OSError:
                    pass

    def check(self, limit: float) -> None:
        """Called before each request. The one that crosses the limit is still finished."""
        if limit > 0 and self.today >= limit:
            raise LimitReached(f"Today's Claude limit of ${limit:.2f} is used up (about ${self.today:.2f} spent). "
                               "Raise it in Settings, switch to the local brain, or carry on tomorrow.")
