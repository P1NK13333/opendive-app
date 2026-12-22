"""Commands that can wreck a computer or run someone else's code. The model may only type them after a yes.

The model is told to ask by itself, but a web page or a weak model can talk it out of that; this can't be."""
from __future__ import annotations

import re

_SHELL = r"(?:sudo\s+)?(?:\S*/)?(?:ba|z|da|k|fi)?sh\b"
_RISKY = [re.compile(p, re.I | re.S) for p in (
    rf"\b(?:curl|wget)\b.*\|\s*{_SHELL}", rf"{_SHELL}[^\n]*(?:\$\(|<\(|`)\s*(?:curl|wget)\b",
    r"\b(?:iex|invoke-expression)\b", r"\bpowershell\b.*\s-e(?:nc|ncodedcommand|c)?\s",
    r"\brm\s+(?:-\S+\s+)*-(?:\w*[rf]\w*|-recursive|-force)\b", r"\bremove-item\b.*-(?:recurse|force)\b",
    r"\b(?:del|erase)\s+(?:/\w\s+)*/[sq]\b", r"\b(?:rd|rmdir)\s+(?:/\w\s+)*/s\b",
    r"^\s*sudo\s+\S", r"\bmkfs(?:\.\w+)?\s", r"\bdd\s+.*\bof=", r"\bdiskutil\s+(?:erase|partition|reformat)\w*",
    r"^\s*format\s+[a-z]:", r">\s*/dev/(?:sd|nvme|disk)", r":\(\)\s*\{", r"\bchmod\s+-R\s+777\b",
    r"\bgit\s+(?:push\b.*(?:\s-f\b|--force)|reset\s+--hard|clean\s+-\w*f)", r"\bdrop\s+(?:table|database)\s",
)]


def risky_command(text: str) -> bool:
    return any(p.search(text) for p in _RISKY)
