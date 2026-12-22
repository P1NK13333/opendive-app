"""Find files shipped with the app, both from source and inside a PyInstaller bundle."""
from __future__ import annotations

import sys
from pathlib import Path


def resource_dir() -> Path:
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) if base else Path(__file__).resolve().parent.parent


def resource(*parts: str) -> Path:
    return resource_dir().joinpath(*parts)


def bundled_whisper(model: str) -> str | None:
    """Path of a speech model shipped inside the installer (so it works offline on first run)."""
    for p in (resource("models", f"faster-whisper-{model}"), resource("opendive", "models", f"faster-whisper-{model}")):
        if (p / "model.bin").exists():
            return str(p)
    return None


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))
