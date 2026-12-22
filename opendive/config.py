"""Settings, stored as JSON in the user's config folder."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

APP_NAME = "OpenDive"


def is_portable() -> bool:
    """The portable Windows version: a portable.txt next to OpenDive.exe marks it."""
    return (sys.platform == "win32" and bool(getattr(sys, "frozen", False))
            and (Path(sys.executable).parent / "portable.txt").exists())


def portable_problem() -> str:
    """Why the portable version can't keep its files in its own folder ("" = it can)."""
    if not is_portable():
        return ""
    try:
        probe = config_dir() / "write-test.tmp"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
    except OSError:
        return (f"OpenDive can't save its settings in {Path(sys.executable).parent}. "
                "Unzip it to a folder or USB stick you can write to, and start it from there.")
    return ""


def config_dir() -> Path:
    if is_portable():
        d = Path(sys.executable).parent / "Data"
        d.mkdir(exist_ok=True)
        return d
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    d = base / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        # the API key, what was overheard and the log live here: keep other accounts on this computer out
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
    return d


def default_hotkey() -> str:
    # Ctrl+Space is input-source switching on many Macs, so use Ctrl+Option+Space there.
    return "<ctrl>+<alt>+<space>"


@dataclass
class Settings:
    # Which brain drives the computer: "claude", "local", or "auto" (Claude when a key is set, else local)
    backend: str = "auto"

    # Claude
    anthropic_api_key: str = ""          # leave empty to use ANTHROPIC_API_KEY or `ant auth login`
    claude_model: str = "claude-opus-5-5"
    claude_effort: str = "low"           # low is snappiest; raise to medium/high for hard tasks
    claude_fast_mode: bool = False       # premium-priced faster output (Opus 5.5 supports speed="fast")
    claude_fallbacks: bool = True        # server-side refusal fallback (beta)
    claude_daily_limit: float = 0.0      # dollars a day, estimated; 0 = no limit

    # Local LLM (any server with a /v1/chat/completions API: Ollama, LM Studio, llama.cpp server, vLLM)
    local_base_url: str = "http://localhost:1234/v1"    # LM Studio; Ollama: http://localhost:11434/v1
    local_model: str = "qwen3.5-35b-a3b"                 # fast MoE (~3B active) with strong screen grounding
    local_api_key: str = "local"
    local_coord_mode: str = "normalized_1000"  # Qwen3.x / most GUI models: 0-1000; older Qwen2.5-VL: "pixels"
    local_max_steps: int = 40

    # Screen
    screenshot_max_edge: int = 1280      # Claude's limit is 2576; smaller is faster and cheaper
    hide_overlay_from_capture: bool = True
    hide_password_apps: bool = True      # password managers are blacked out in what the model sees
    private_apps: list = field(default_factory=list)    # and so are these apps

    # Voice
    whisper_model: str = "base"          # tiny/base/small/medium/large-v3 (multilingual)
    language: str = ""                   # "" = auto-detect, or "en", "nl", "fr", ...
    speak_replies: bool = True
    input_mode: str = "voice"            # "voice" or "typing"

    # Behaviour
    hotkey: str = field(default_factory=default_hotkey)
    action_speed: str = "balanced"       # deliberate / balanced / fast
    zen_mode: bool = False               # an invisible mouse jiggle keeps the computer awake
    guide_only: bool = False             # never act, only point and explain
    pause_when_user_moves: bool = True
    custom_instructions: str = ""
    favorite_apps: dict = field(default_factory=dict)   # category key -> app name, see apps.py
    first_run_done: bool = False

    # Always listening: every utterance is transcribed locally, then a reasoning step decides
    # whether it was meant for OpenDive or was background conversation
    always_listen: bool = True
    wake_words: list = field(default_factory=lambda: ["OpenDive", "Open Dive", "Dive"])
    intent_backend: str = "local"        # "local" keeps overheard speech on this machine; or "claude"
    intent_claude_model: str = "claude-opus-5-5"
    intent_threshold: float = 0.7

    # Work out what you're going to ask while you're still talking, and have the first step ready.
    # Nothing is clicked or typed until you've finished and the words match.
    anticipate: bool = True
    # Go further and act on the first clear words, then follow along as you keep talking.
    # Anything that sends, buys or deletes still waits for the end of the sentence and your yes.
    live: bool = True

    # iPad / phone remote (web app on your local network, protected by a secret token)
    remote_enabled: bool = False
    remote_port: int = 8765
    wayland_restore_token: str = ""   # lets the desktop remember "allow remote interaction"
    remote_token: str = field(default_factory=lambda: __import__("secrets").token_urlsafe(18))

    @classmethod
    def path(cls) -> Path:
        return config_dir() / "settings.json"

    @classmethod
    def load(cls) -> "Settings":
        p = cls.path()
        s = cls()
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                known = {f.name for f in fields(cls)}
                for k, v in data.items():
                    if k in known:
                        setattr(s, k, v)
            except (OSError, ValueError):
                pass
        return s

    def save(self) -> None:
        p = self.path()
        p.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass

    def claude_available(self) -> bool:
        if self.anthropic_api_key or os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
            return True
        # `ant auth login` stores a profile the SDK picks up automatically
        return (Path.home() / ".config" / "anthropic").exists()

    def resolved_backend(self) -> str:
        if self.backend in ("claude", "local"):
            return self.backend
        return "claude" if self.claude_available() else "local"


def connection_help(e: Exception, settings) -> str:
    """What to tell someone whose Claude account or local model isn't connected yet ("" = another problem)."""
    name = type(e).__name__
    if name == "LimitReached":
        return str(e)
    if settings.resolved_backend() == "claude":
        if name == "AuthenticationError" or "authentication method" in str(e):
            return ("OpenDive needs your own Claude account. Add your API key in Settings, "
                    "or choose the local brain there.")
    elif name in ("ConnectError", "ConnectTimeout"):
        return (f"No local model answers at {settings.local_base_url}. Start your LM Studio or Ollama server, "
                "or add a Claude API key in Settings.")
    return ""
