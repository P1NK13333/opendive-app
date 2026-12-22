"""Favorite apps per category, so "send an email" always means *your* email app."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

# key, label, what it covers (shown to the model), suggestions on macOS, suggestions on Windows
CATEGORIES = [
    ("email", "Email", "sending, reading and replying to email",
     ["Mail", "Outlook", "Gmail (in browser)", "Spark", "Superhuman", "Thunderbird"],
     ["Outlook", "Mail", "Gmail (in browser)", "Thunderbird"]),
    ("calendar", "Calendar", "events, meetings, invites, scheduling",
     ["Calendar", "Outlook", "Google Calendar (in browser)", "Fantastical", "Notion Calendar"],
     ["Outlook", "Calendar", "Google Calendar (in browser)"]),
    ("browser", "Web browser", "opening websites and searching the web",
     ["Safari", "Google Chrome", "Arc", "Firefox", "Microsoft Edge", "Brave Browser"],
     ["Microsoft Edge", "Google Chrome", "Firefox", "Brave", "Arc"]),
    ("messaging", "Messaging / chat", "texting and chatting with people",
     ["Messages", "WhatsApp", "Slack", "Microsoft Teams", "Telegram", "Signal", "Discord"],
     ["WhatsApp", "Microsoft Teams", "Slack", "Telegram", "Signal", "Discord"]),
    ("work_chat", "Work chat", "messages to colleagues and channels",
     ["Slack", "Microsoft Teams", "Google Chat (in browser)", "Discord"],
     ["Microsoft Teams", "Slack", "Google Chat (in browser)"]),
    ("video_calls", "Video calls", "starting or joining calls and meetings",
     ["FaceTime", "Zoom", "Microsoft Teams", "Google Meet (in browser)", "Webex"],
     ["Microsoft Teams", "Zoom", "Google Meet (in browser)", "Webex"]),
    ("notes", "Notes", "quick notes, lists and jotting things down",
     ["Notes", "Notion", "Obsidian", "OneNote", "Bear", "Apple Freeform"],
     ["OneNote", "Notion", "Obsidian", "Sticky Notes"]),
    ("tasks", "To-dos / reminders", "tasks, reminders and to-do lists",
     ["Reminders", "Things 3", "Todoist", "Microsoft To Do", "TickTick", "OmniFocus"],
     ["Microsoft To Do", "Todoist", "TickTick"]),
    ("documents", "Documents", "writing and editing documents",
     ["Pages", "Microsoft Word", "Google Docs (in browser)"],
     ["Microsoft Word", "Google Docs (in browser)", "LibreOffice Writer"]),
    ("spreadsheets", "Spreadsheets", "tables, budgets and numbers",
     ["Numbers", "Microsoft Excel", "Google Sheets (in browser)"],
     ["Microsoft Excel", "Google Sheets (in browser)", "LibreOffice Calc"]),
    ("presentations", "Presentations", "slides and decks",
     ["Keynote", "Microsoft PowerPoint", "Google Slides (in browser)"],
     ["Microsoft PowerPoint", "Google Slides (in browser)"]),
    ("music", "Music", "playing music and podcasts",
     ["Music", "Spotify", "YouTube Music (in browser)", "Tidal", "Podcasts"],
     ["Spotify", "Apple Music", "YouTube Music (in browser)", "Tidal"]),
    ("video", "Video", "watching videos and films",
     ["YouTube (in browser)", "TV", "Netflix (in browser)", "VLC", "IINA"],
     ["YouTube (in browser)", "Netflix", "VLC", "Media Player"]),
    ("photos", "Photos (viewing)", "browsing and viewing photos",
     ["Photos", "Preview", "Lightroom"],
     ["Photos", "Lightroom"]),
    ("photo_editing", "Photo editing", "retouching, cropping and editing photos",
     ["Adobe Photoshop", "Adobe Lightroom Classic", "Lightroom", "Affinity Photo 2", "Pixelmator Pro",
      "Capture One", "darktable", "GIMP"],
     ["Adobe Photoshop", "Adobe Lightroom Classic", "Lightroom", "Affinity Photo 2", "Capture One",
      "darktable", "GIMP", "Paint.NET"]),
    ("drawing", "Drawing / sketching", "drawing pictures and freehand sketches",
     ["Excalidraw (in browser)", "Sketchbook", "Krita", "Adobe Photoshop", "Adobe Fresco", "Affinity Photo 2", "GIMP"],
     ["Paint", "Excalidraw (in browser)", "Krita", "Sketchbook", "Adobe Photoshop", "Adobe Fresco", "GIMP"]),
    ("cad", "CAD (3D design)", "designing parts and drawings in CAD",
     ["Autodesk Fusion", "Onshape (in browser)", "Shapr3D", "FreeCAD", "Rhino 8", "SketchUp",
      "AutoCAD", "Plasticity"],
     ["Autodesk Fusion", "SOLIDWORKS", "Onshape (in browser)", "FreeCAD", "Inventor", "AutoCAD",
      "Rhino 8", "SketchUp", "Shapr3D"]),
    ("cam", "CAM (machining)", "toolpaths and G-code for CNC machining",
     ["Autodesk Fusion", "FreeCAD", "Carbide Create", "Vectric VCarve", "MeshCAM"],
     ["Autodesk Fusion", "Mastercam", "SolidCAM", "FreeCAD", "Vectric Aspire", "Vectric VCarve",
      "Carbide Create", "Estlcam"]),
    ("slicer", "3D printing (slicer)", "slicing models and sending 3D prints",
     ["Bambu Studio", "PrusaSlicer", "OrcaSlicer", "UltiMaker Cura"],
     ["Bambu Studio", "PrusaSlicer", "OrcaSlicer", "UltiMaker Cura"]),
    ("files", "Files", "finding, moving and opening files",
     ["Finder", "Path Finder", "ForkLift"], ["File Explorer", "Total Commander"]),
    ("cloud", "Cloud storage", "sharing and syncing files",
     ["iCloud Drive", "Google Drive", "Dropbox", "OneDrive"], ["OneDrive", "Google Drive", "Dropbox"]),
    ("maps", "Maps", "directions and places",
     ["Maps", "Google Maps (in browser)"], ["Google Maps (in browser)", "Maps"]),
    ("code", "Code editor", "editing code", ["Visual Studio Code", "Xcode", "Cursor", "Zed", "PyCharm"],
     ["Visual Studio Code", "Cursor", "Visual Studio", "PyCharm"]),
    ("terminal", "Terminal", "running commands", ["Terminal", "iTerm", "Warp", "Ghostty"],
     ["Windows Terminal", "PowerShell", "Command Prompt"]),
    ("passwords", "Passwords", "where logins are kept (OpenDive never types passwords itself)",
     ["Passwords", "1Password", "Bitwarden", "Keychain Access"], ["1Password", "Bitwarden", "Microsoft Edge passwords"]),
]


def suggestions(key: str) -> list[str]:
    for k, _label, _what, mac, win in CATEGORIES:
        if k == key:
            return mac if sys.platform == "darwin" else win
    return []


def installed_app_paths() -> dict[str, Path]:
    """Name -> file of the apps installed on this machine."""
    found: dict[str, Path] = {}
    try:
        if sys.platform == "darwin":
            for d in ("/Applications", "/System/Applications", "/Applications/Utilities",
                      "/System/Applications/Utilities", str(Path.home() / "Applications")):
                p = Path(d)
                if p.is_dir():
                    for x in p.glob("*.app"):
                        found.setdefault(x.stem, x)
        elif sys.platform == "win32":
            roots = [Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Microsoft/Windows/Start Menu/Programs",
                     Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs"]
            for r in roots:
                if r.is_dir():
                    for lnk in r.rglob("*.lnk"):
                        n = lnk.stem
                        if not any(w in n.lower() for w in ("uninstall", "readme", "help", "documentation")):
                            found.setdefault(n, lnk)
    except OSError:
        pass
    return found


def installed_apps() -> list[str]:
    """Names of apps installed on this machine, for the pickers."""
    return sorted(installed_app_paths(), key=str.lower)


# Everyday words for the categories above, so "open my mail" finds the favorite
_WORDS = {
    "email": "email e-mail mail mails inbox emails", "calendar": "calendar agenda kalender calendrier",
    "browser": "browser navigateur", "messaging": "messages chat berichten", "notes": "notes notities notizen",
    "tasks": "reminders to-dos todos herinneringen", "music": "music muziek musique musik",
    "photos": "photos foto's fotos", "files": "files bestanden", "maps": "maps kaarten",
    "terminal": "terminal", "spreadsheets": "spreadsheets", "passwords": "passwords wachtwoorden",
}
_OPEN = re.compile(r"^(?:(?:can|could|would) you |please )*(?:open|start|launch|ouvre|\u00f6ffne|starte)(?: up)?\s+"
                   r"(?:(?:my|the|mijn|de|het|mon|ma|mes|le|la|les|mein|meine|den|die|das)\s+)?"
                   r"(.+?)(?:\s+(?:app|application))?(?:,?\s+please)?[\s.!?]*$", re.I)


def app_to_open(request: str, favorites: dict, installed: dict[str, Path]) -> str:
    """The installed app that "open my mail" means, or "" when the request is anything else."""
    m = _OPEN.match(request.strip())
    if not m:
        return ""
    want = m.group(1).lower()
    for key, words in _WORDS.items():
        fav = (favorites or {}).get(key, "")
        if fav and want in words.split():
            return fav if fav in installed else ""     # e.g. a web app: leave it to the brain
    names = {n.lower(): n for n in installed}
    if want in names:
        return names[want]
    # "chrome" -> "Google Chrome", but only when nothing else could be meant
    close = [n for low, n in names.items() if low.endswith(" " + want)]
    return close[0] if len(close) == 1 else ""


def open_app(name: str, installed: dict[str, Path]) -> bool:
    """Open it, or bring it to the front. Only apps from the installed list, never a path from speech."""
    path = installed.get(name)
    if path is None:
        return False
    try:
        if sys.platform == "darwin":
            return subprocess.run(["open", "-a", str(path)], timeout=10, capture_output=True).returncode == 0
        if sys.platform == "win32":
            os.startfile(str(path))
            return True
    except (OSError, subprocess.SubprocessError):
        pass
    return False


def favorites_prompt(favorites: dict) -> str:
    """Lines for the system prompt."""
    lines = []
    for k, label, what, _m, _w in CATEGORIES:
        app = (favorites or {}).get(k, "").strip()
        if app:
            lines.append(f"- {label} ({what}): {app}")
    if not lines:
        return ""
    return ("The user's favorite apps. Always use these for tasks in that category unless the user "
            "names a different app, and open the app if it isn't open yet. \"(in browser)\" means use the "
            "website in their browser:\n" + "\n".join(lines))
