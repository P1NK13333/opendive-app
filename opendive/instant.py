"""Everyday commands that need no thinking: scroll, go back, new tab, look something up on the web.

They are done straight away instead of asking the brain, which has to look at the screen first. Only whole
sentences that can mean nothing else count, and only things that are easy to undo. All the rest, and
anything said after it, goes to the brain as usual.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import quote_plus

from .talk import request_key

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"
MOD = "cmd" if IS_MAC else "ctrl"


@dataclass
class Instant:
    done: str                   # "Scrolled down", for the status line and for the brain
    actions: tuple = ()         # (name, input) for the executor
    url: str = ""
    app: str = ""               # the browser they named, if any
    folder: str = ""
    control: str = ""           # "click", "point", "number", "show" or "hide": see elements.py
    target: str = ""            # the name of that control, or its number
    whole: bool = False         # only when the sentence is over: more words would change what it means
    way: str = ""               # which way it scrolled

    @property
    def certain(self) -> bool:
        """It will work. Whether a control exists is only known once we look."""
        return self.control not in ("click", "point")


def _key(combo: str, done: str, **more) -> Instant:
    return Instant(done, (("key", {"text": combo, **more}),))


def _scroll(way: str, amount: int = 6) -> Instant:
    return Instant(f"Scrolled {way}", (("scroll", {"scroll_direction": way, "scroll_amount": amount}),), way=way)


_BACK = "cmd+[" if IS_MAC else "alt+left"
_FORWARD = "cmd+]" if IS_MAC else "alt+right"
_TOP = "home" if IS_MAC else "ctrl+home"      # Cmd+Down would open the selected file in Finder
_BOTTOM = "end" if IS_MAC else "ctrl+end"

_COMMANDS: list[tuple[str, Instant]] = [
    (r"(?:scroll|go|page) down(?: a (?:bit|little))?|scroll (?:a (?:bit|little) )?(?:down|naar beneden|omlaag)", _scroll("down")),
    (r"(?:scroll|page) up(?: a (?:bit|little))?|scroll (?:a (?:bit|little) )?(?:up|naar boven|omhoog)", _scroll("up")),
    (r"scroll (?:all the way )?(?:down )?to the (?:bottom|end)(?: of (?:the|this) page)?|scroll (?:helemaal )?naar onder(?:en)?",
     _key(_BOTTOM, "Went to the end")),
    (r"scroll (?:all the way )?(?:back )?(?:up )?to the (?:top|start|beginning)(?: of (?:the|this) page)?",
     _key(_TOP, "Went to the top")),
    (r"go back(?: (?:a|one) page)?|(?:go to the )?previous page|ga terug", _key(_BACK, "Went back")),
    (r"go forward(?: (?:a|one) page)?|ga vooruit", _key(_FORWARD, "Went forward")),
    (r"(?:open )?(?:a )?new tab|(?:open )?(?:een )?nieuw tabblad", _key(f"{MOD}+t", "Opened a new tab")),
    (r"(?:go to (?:the )?|switch to (?:the )?)?next tab|volgende tabblad", _key("ctrl+tab", "Went to the next tab")),
    (r"(?:go to (?:the )?|switch to (?:the )?)?previous tab|vorige tabblad", _key("ctrl+shift+tab", "Went to the previous tab")),
    (r"(?:reopen|bring back) (?:the|that|my) (?:last |closed )?tab", _key(f"{MOD}+shift+t", "Reopened the tab")),
    (r"copy (?:that|this|it)|kopieer (?:dat|dit)", _key(f"{MOD}+c", "Copied")),
    (r"paste (?:that|this|it)(?: here)?|plak (?:dat|dit)", _key(f"{MOD}+v", "Pasted")),
    (r"select (?:all|everything)|selecteer alles", _key(f"{MOD}+a", "Selected everything")),
    (r"undo (?:that|this|it)|maak (?:dat|dit) ongedaan", _key(f"{MOD}+z", "Undone")),
    (r"redo (?:that|this|it)", _key(f"{MOD}+shift+z" if IS_MAC else "ctrl+y", "Redone")),
    (r"zoom in(?: a (?:bit|little))?", _key(f"{MOD}+=", "Zoomed in", repeat=2)),
    (r"zoom out(?: a (?:bit|little))?", _key(f"{MOD}+-", "Zoomed out", repeat=2)),
]
_NUMBER_KEY = "cmd" if IS_MAC else "ctrl" if IS_WIN else "alt"        # for going to a tab by its number
_COMMANDS += [
    (r"(?:go to |jump to |select )?(?:the )?address bar", _key(f"{MOD}+l", "Went to the address bar")),
    (r"find (?:on|in) (?:the |this )?page", _key(f"{MOD}+f", "Opened search on the page")),
    (r"reset (?:the )?zoom", _key(f"{MOD}+0", "Reset the zoom")),
    (r"(?:go to |switch to )?(?:the )?last tab|laatste tabblad", _key(f"{_NUMBER_KEY}+9", "Went to the last tab")),
    (r"(?:go to (?:the )?)?start of (?:the )?line", _key("cmd+left" if IS_MAC else "home", "Went to the start of the line")),
    (r"(?:go to (?:the )?)?end of (?:the )?line", _key("cmd+right" if IS_MAC else "end", "Went to the end of the line")),
    (r"select (?:the )?previous word", _key("alt+shift+left" if IS_MAC else "ctrl+shift+left", "Selected the previous word")),
    (r"select (?:the )?next word", _key("alt+shift+right" if IS_MAC else "ctrl+shift+right", "Selected the next word")),
    (r"(?:make (?:that|this|it|the selection) bold|bold (?:that|this|the selection))", _key(f"{MOD}+b", "Made it bold")),
    (r"(?:make (?:that|this|it|the selection) italic|italicize (?:that|this|the selection))", _key(f"{MOD}+i", "Made it italic")),
    (r"underline (?:that|this|it|the selection)", _key(f"{MOD}+u", "Underlined it")),
    (r"switch apps?|(?:go (?:back )?to |switch to )(?:the )?(?:previous|last) app|wissel van app",
     _key("cmd+tab" if IS_MAC else "alt+tab", "Switched to the previous app")),
    (r"(?:show|toon|laat) (?:the |de )?(?:numbers|nummers)(?: zien)?", Instant("Numbered the buttons", control="show")),
    (r"(?:hide|verberg) (?:the |de )?(?:numbers|nummers)", Instant("Hid the numbers", control="hide")),
]
_COMPILED = [(re.compile(p), c) for p, c in _COMMANDS]

_SEARCH = re.compile(r"(?:search (?:the web|the internet|online|google|on google|with google) for|google|"
                     r"zoek (?:online|op google|op het internet) naar)\s+(\S.*)")
_SEARCH_FOR = re.compile(r"(?:search(?: for)?|look up|zoek(?: naar)?)\s+(\S.*)")
_ADDRESS = r"(?:the (?:web)?site\s+)?(?:https?://)?((?:[a-z0-9-]+\.)+(?:com|org|net|be|nl|fr|de|eu|uk|io|ai|tv|edu|gov))"
_GO = r"(?:go to|open|visit|ga naar)"
_SITE = re.compile(rf"{_GO}\s+{_ADDRESS}")
_BROWSER = r"(safari|(?:google )?chrome|chromium|(?:mozilla )?firefox|(?:microsoft )?edge|brave|arc|opera|vivaldi|orion|duckduckgo)"
_IN_BROWSER = re.compile(rf"(.+?) (?:in|with|using|met) {_BROWSER}")
_BROWSER_FIRST = re.compile(rf"(?:open|start|launch) {_BROWSER},? (?:and (?:then )?|then |en )(.+)")

_MORE = re.compile(r"(?:(?:do (?:that|it) )?again|once more|(?:some )?more|further|keep (?:going|scrolling)|"
                   r"verder|(?:nog )?meer|nog (?:een keer|eens))")
_BIT_MORE = re.compile(r"(?:just )?a (?:bit|little)(?: bit)? (?:more|further)|nog (?:een beetje|wat)(?: verder)?")
_REVERSE = re.compile(r"(?:scroll |go )?back (?:up|down)|scroll back(?: (?:up|down))?|scroll terug")
_OPPOSITE = {"up": "down", "down": "up"}

_TAB = re.compile(r"(?:go to |switch to |open )?tab (?:number )?(\w+)")
_FOLDER = re.compile(r"(?:open|show)(?: up)? (?:my |the )?(downloads?|documents?|desktop|pictures|music|videos|movies)(?: folder)?")
_FOLDERS = {"download": "Downloads", "document": "Documents", "video": "Videos", "movies": "Movies"}
_NUMBERS = {w: i + 1 for i, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen twenty".split())}

_CLICK = re.compile(r"(?:click|press|tap|hit|klik)(?: on| op)?(?: the| de| het)? (.+?)(?P<kind> (?:button|link|tab|checkbox|"
                    r"icon|menu|field|knop))?")
_POINT = re.compile(r"(?:point (?:to|at)|show me|where is|where's|waar is|wijs)(?: the| de| het)? (.+?) "
                    r"(?:button|link|tab|checkbox|icon|menu|field|knop)")
_CLICK_NUMBER = re.compile(r"(?:(?:click|press|tap|klik)(?: on| op)? )?(?:(?:number|nummer) )?(\w+)")
_VAGUE = re.compile(r"\b(?:a|an|any|some|it|that|this|there|here|and|then|first|second|third|last|next|one|of|with|in|on|to|until|twice)\b")

_TYPE = re.compile(r"\W*(?:please )?type\s+(?:([\"\u201c])(.+)[\"\u201d]|(.+?))[.!]?\s*", re.I | re.S)
_NOT_LITERAL = set("a an the my your this that it some something in into to for with saying about reply email message "
                   "letter and then password address name date number text here".split())

# "press escape". Keys that can send, delete or close something are left to the brain.
_PRESS = re.compile(r"(?:press|hit|druk(?: op)?)(?: the)? (.+?)(?: keys?)?")
_MODIFIERS = {"cmd": "cmd", "command": "cmd", "ctrl": "ctrl", "control": "ctrl", "alt": "alt", "option": "alt",
              "shift": "shift"}
_KEYS = {"escape": "esc", "esc": "esc", "tab": "tab", "space": "space", "spacebar": "space", "home": "home", "end": "end",
         "up": "up", "down": "down", "left": "left", "right": "right", "pageup": "pageup", "pagedown": "pagedown"}
_CLOSING = {"q", "w", "f4", "x", "d"}


def _pressed(words: str) -> str:
    """'command shift t' -> 'cmd+shift+t', or "" when it isn't a key we press without thinking."""
    words = re.sub(r"\bpage (up|down)\b", r"page\1", words)
    words = re.sub(r"\b(up|down|left|right) arrow\b|\barrow (up|down|left|right)\b", lambda m: m[1] or m[2], words)
    parts = [p for p in re.split(r"\s*\+\s*|\s+(?:plus\s+)?", words) if p]
    if not parts:
        return ""
    *mods, last = parts
    if any(m not in _MODIFIERS for m in mods):
        return ""
    end = _KEYS.get(last) or (last if re.fullmatch(r"f(?:[1-9]|1[0-2])", last) or (mods and re.fullmatch(r"[a-z0-9]", last)) else "")
    if not end or (mods and end in _CLOSING):
        return ""
    return "+".join([_MODIFIERS[m] for m in mods] + [end])


def _number(word: str) -> int:
    return int(word) if word.isdigit() and len(word) < 3 else _NUMBERS.get(word, 0)


def instant_command(request: str, last: Instant | None = None, numbers: bool = False,
                    find_browser: Callable[[str], str] = lambda name: "") -> Instant | None:
    """The command these words stand for, or None when the brain has to look at it.

    `last`: the command done a moment ago, for "a bit more". `numbers`: there are numbers on the screen.
    `find_browser`: the installed app that a browser's name stands for."""
    said = re.sub(r",? please$", "", request_key(request))
    if not said:
        return None
    for pattern, command in _COMPILED:
        if pattern.fullmatch(said):
            return command
    if last is not None:
        again = _again(said, last)
        if again:
            return again
    if numbers:
        m = _CLICK_NUMBER.fullmatch(said)
        if m and _number(m.group(1)):
            return Instant(f"Clicked number {_number(m.group(1))}", control="number", target=str(_number(m.group(1))), whole=True)
    m = _TAB.fullmatch(said)
    if m and 1 <= _number(m.group(1)) <= 8:
        return _key(f"{_NUMBER_KEY}+{_number(m.group(1))}", f"Went to tab {_number(m.group(1))}")
    m = _FOLDER.fullmatch(said)
    if m:
        name = _FOLDERS.get(m.group(1).rstrip("s"), _FOLDERS.get(m.group(1), m.group(1).capitalize()))
        if name in ("Videos", "Movies"):
            name = "Movies" if IS_MAC else "Videos"
        path = Path.home() / name
        return Instant(f"Opened {name}", folder=str(path)) if path.is_dir() else None
    web = _web(said, find_browser)
    if web:
        return web
    m = _PRESS.fullmatch(said)
    if m and _pressed(m.group(1)):
        return Instant(f"Pressed {_pressed(m.group(1))}", (("key", {"text": _pressed(m.group(1))}),), whole=True)
    m = _TYPE.fullmatch(request)
    if m:
        text = m.group(2) or m.group(3)
        if "\n" not in text and (m.group(2) or (len(text.split()) <= 6 and not _NOT_LITERAL & set(text.lower().split()))):
            return Instant(f"Typed \u201c{text}\u201d", (("type", {"text": text}),), whole=True)
    m = _POINT.fullmatch(said)
    if m and not _VAGUE.search(m.group(1)):
        return Instant(f"Here is {m.group(1)}", control="point", target=m.group(1), whole=True)
    m = _CLICK.fullmatch(said)
    if m and len(m.group(1).split()) <= 6 and (m.group("kind") or not said.startswith(("press", "hit"))) \
            and not _VAGUE.search(m.group(1)):
        return Instant(f"Clicked {m.group(1)}", control="click", target=m.group(1), whole=True)
    return None


def _again(said: str, last: Instant) -> Instant | None:
    if last.way and _BIT_MORE.fullmatch(said):
        return _scroll(last.way, 3)
    if last.way and (_REVERSE.fullmatch(said)):
        asked = re.search(r"\b(up|down)$", said)
        return _scroll(asked.group(1) if asked else _OPPOSITE.get(last.way, "up"))
    if last.actions and _MORE.fullmatch(said) and last.actions[0][0] in ("scroll", "key"):
        return _scroll(last.way) if last.way else last
    return None


def _web(said: str, find_browser: Callable[[str], str]) -> Instant | None:
    """A site or a search, in the browser they name or else in the usual one."""
    name = ""
    m = _BROWSER_FIRST.fullmatch(said)
    if m:
        name, said = m.group(1), m.group(2)
    else:
        m = _IN_BROWSER.fullmatch(said)
        if m and any(p.fullmatch(m.group(1)) for p in (_SITE, _SEARCH, _SEARCH_FOR)):
            said, name = m.group(1), m.group(2)
    app = find_browser(name) if name else ""
    if name and not app:
        return None         # not installed, or we can't tell: the brain sorts it out
    where = f" in {app}" if app else ""
    m = _SITE.fullmatch(said)
    if m:
        return Instant(f"Opened {m.group(1)}{where}", url=f"https://{m.group(1)}", app=app)
    m = _SEARCH.fullmatch(said) or (_SEARCH_FOR.fullmatch(said) if app else None)
    if m and not re.search(r"\b(?:and|then|en|dan)\b", m.group(1)):    # "... and open the first one" needs eyes
        return Instant(f"Searched the web for \u201c{m.group(1)}\u201d{where}",
                       url="https://www.google.com/search?q=" + quote_plus(m.group(1)), app=app)
    return None


def run_instant(command: Instant, executor, browser: Path | None = None) -> bool:
    """Do it. False: it didn't work, so let the brain try."""
    for name, inp in command.actions:
        executor.run(name, dict(inp))
    if command.folder:
        return open_folder(command.folder)
    return open_url(command.url, browser) if command.url else True


def open_folder(path: str) -> bool:
    try:
        if IS_WIN:
            os.startfile(path)
            return True
        return subprocess.run(["open" if IS_MAC else "xdg-open", path], timeout=10, capture_output=True).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def open_url(url: str, browser: Path | None) -> bool:
    try:
        if IS_MAC:
            cmd = ["open", "-a", str(browser), url] if browser else ["open", url]
            return subprocess.run(cmd, timeout=10, capture_output=True).returncode == 0
        if IS_WIN and browser:
            os.startfile(str(browser), "open", url)      # its Start menu shortcut, with the address added
            return True
        import webbrowser
        return webbrowser.open(url)
    except (OSError, subprocess.SubprocessError):
        return False
