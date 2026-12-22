"""Start OpenDive when you log in (per user, no admin rights needed)."""
from __future__ import annotations

import plistlib
import sys
from pathlib import Path

LABEL = "dev.opendive.app"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _launch_command() -> list[str]:
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable)
        if sys.platform == "darwin":
            # .../OpenDive.app/Contents/MacOS/OpenDive -> open the .app bundle
            app = exe.parents[2]
            return ["/usr/bin/open", "-a", str(app)]
        return [str(exe)]
    py = Path(sys.executable)
    if sys.platform == "win32" and py.name.lower() == "python.exe":
        py = py.with_name("pythonw.exe")
    return [str(py), "-m", "opendive"]


def _plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def is_enabled() -> bool:
    if sys.platform == "darwin":
        return _plist_path().exists()
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.QueryValueEx(k, "OpenDive")
                return True
        except OSError:
            return False
    return (Path.home() / ".config" / "autostart" / "opendive.desktop").exists()


def set_enabled(on: bool) -> None:
    cmd = _launch_command()
    if sys.platform == "darwin":
        p = _plist_path()
        if on:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(plistlib.dumps({"Label": LABEL, "ProgramArguments": cmd, "RunAtLoad": True}))
        elif p.exists():
            p.unlink()
    elif sys.platform == "win32":
        import subprocess
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            if on:
                winreg.SetValueEx(k, "OpenDive", 0, winreg.REG_SZ, subprocess.list2cmdline(cmd))
            else:
                try:
                    winreg.DeleteValue(k, "OpenDive")
                except OSError:
                    pass
    else:
        p = Path.home() / ".config" / "autostart" / "opendive.desktop"
        if on:
            p.parent.mkdir(parents=True, exist_ok=True)
            import shlex
            p.write_text("[Desktop Entry]\nType=Application\nName=OpenDive\nIcon=opendive\n"
                         "Exec=" + " ".join(shlex.quote(c) for c in cmd) + "\n")
        elif p.exists():
            p.unlink()
