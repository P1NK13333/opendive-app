from contextlib import contextmanager
import json
import threading
from types import SimpleNamespace as NS

import pytest
from PIL import Image

from opendive.brains.base import UiHooks
from opendive.brains.claude_brain import NOT_EXECUTED, ClaudeBrain
from opendive.brains.local_brain import LocalBrain, extract_json
from opendive.config import Settings
from opendive.executor import Cancelled, Executor, map_key, parse_combo
from opendive.screen import Frame, fit


class FakeCapturer:
    max_edge = 1280

    def __init__(self, phys=(2880, 1800), logical=(1440, 900)):
        self.phys, self.logical = phys, logical

    def capture(self):
        full = Image.new("RGB", self.phys, "white")
        return Frame(image=fit(full, self.max_edge), full=full, logical_size=self.logical)


class FakeBackend:
    def __init__(self):
        self.calls = []
        self.pos = (0, 0)

    def position(self):
        return self.pos

    def move(self, x, y, d):
        self.pos = (x, y)
        self.calls.append(("move", x, y))

    def click(self, x, y, button="left", clicks=1):
        self.calls.append(("click", button, clicks))

    def mouse_down(self):
        self.calls.append(("down",))

    def mouse_up(self):
        self.calls.append(("up",))

    def key_down(self, k):
        self.calls.append(("kd", k))

    def key_up(self, k):
        self.calls.append(("ku", k))

    def hotkey(self, keys):
        self.calls.append(("hotkey", tuple(keys)))

    def write(self, t, i):
        self.calls.append(("write", t))

    def paste(self, t):
        self.calls.append(("paste", t))

    def scroll(self, dx, dy):
        self.calls.append(("scroll", dx, dy))


def make_exec():
    be = FakeBackend()
    ex = Executor(FakeCapturer(), backend=be, speed="fast", pause_when_user_moves=False)
    return ex, be


# ---- screen / keys -----------------------------------------------------------
def test_fit_respects_limits():
    img = fit(Image.new("RGB", (5120, 2880)), 2576)
    w, h = img.size
    assert max(w, h) <= 2576
    assert -(-w // 28) * -(-h // 28) <= 4784


def test_retina_mapping():
    f = FakeCapturer().capture()
    assert f.size == (1280, 800)
    assert f.to_screen(640, 400) == (720, 450)      # middle maps to middle in points
    assert f.from_screen(720, 450) == (640, 400)


def test_keys():
    assert map_key("Return") == "enter"
    assert map_key("Page_Down") == "pagedown"
    assert parse_combo("ctrl+shift+t") == ["ctrl", "shift", "t"]
    assert parse_combo("ctrl++") == ["ctrl", "+"]


# ---- executor ------------------------------------------------------------------
def test_click_maps_coordinates_and_modifiers():
    ex, be = make_exec()
    ex.screenshot()
    ex.run("left_click", {"coordinate": [1280 - 1, 0], "text": "shift"})
    assert ("kd", "shift") in be.calls and ("ku", "shift") in be.calls
    mv = [c for c in be.calls if c[0] == "move"][0]
    assert mv[1] == 1437 and mv[2] == 2   # clamped off the emergency-stop corner
    assert ("click", "left", 1) in be.calls


def test_type_unicode_uses_paste():
    ex, be = make_exec()
    ex.run("type", {"text": "héllo"})
    ex.run("type", {"text": "plain"})
    assert ("paste", "héllo") in be.calls and ("write", "plain") in be.calls


def test_screenshot_and_zoom_return_images():
    ex, _ = make_exec()
    r = ex.run("screenshot", {})
    assert r.image_b64
    r = ex.run("zoom", {"region": [0, 0, 100, 100]})
    assert r.image_b64


def test_stop_cancels():
    ex, _ = make_exec()
    ex.stop_event.set()
    with pytest.raises(Cancelled):
        ex.run("key", {"text": "a"})


def test_yields_when_user_moves_mouse():
    ex, be = make_exec()
    ex.pause_when_user_moves = True
    ex.screenshot()
    ex.run("mouse_move", {"coordinate": [10, 10]})
    be.pos = (500, 500)  # the person grabbed the mouse, then holds still
    statuses = []
    ex.on_status = statuses.append
    ex.run("left_click", {"coordinate": [20, 20]})
    assert statuses[0].startswith("Paused")


# ---- Claude brain ------------------------------------------------------------------
def tool_use(id_, name, inp, toolset="computer"):
    return NS(type="tool_use", id=id_, name=name, input=inp, toolset_name=toolset)


def resp(content, stop="tool_use"):
    return NS(content=content, stop_reason=stop,
              usage=NS(input_tokens=1000, output_tokens=100, cache_read_input_tokens=0,
                       cache_creation_input_tokens=0, speed=None))


DUMPS = json.dumps     # the fakes below have arguments called json


class FakeStream:
    """Hands over an answer block by block, like the SDK's stream."""

    def __init__(self, message, between=lambda i: None):
        self.message, self.between = message, between
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True

    def __iter__(self):
        for i, b in enumerate(self.message.content):
            self.between(i)
            yield NS(type="content_block_start")
            yield NS(type="content_block_stop", content_block=b)

    def get_final_message(self):
        return self.message


class FakeAnthropic:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.messages = NS(create=self._create)
        self.messages.stream = lambda **kw: FakeStream(self.messages.create(**kw))
        self.beta = NS(messages=self.messages)

    def _create(self, **kw):
        # snapshot messages: the brain mutates its list later
        self.requests.append({**kw, "messages": json.loads(json.dumps(kw["messages"], default=str))})
        return self.responses.pop(0)


def test_claude_loop_batch_and_results():
    ex, be = make_exec()
    client = FakeAnthropic([
        resp([NS(type="thinking", thinking="Opening search"),
              tool_use("t1", "key", {"text": "cmd+space"}),
              tool_use("t2", "type", {"text": "Notes"}),
              tool_use("t3", "screenshot", {})]),
        resp([NS(type="text", text="Notes is open.")], stop="end_turn"),
    ])
    replies, progress = [], []
    brain = ClaudeBrain(ex, UiHooks(reply=replies.append, progress=progress.append), Settings(), client=client)
    brain.run("open notes")
    assert replies == ["Notes is open."]
    assert progress == ["Opening search"]
    req0 = client.requests[0]
    assert req0["tools"][0] == {"type": "computer_toolset_20260801"}
    assert req0["model"] == "claude-opus-5-5"
    assert req0["thinking"] == {"type": "adaptive", "display": "updates"}
    assert req0["fallbacks"] == "default"
    results = client.requests[1]["messages"][-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["t1", "t2", "t3"]
    assert all(r["toolset_name"] == "computer" for r in results)
    assert results[2]["content"][0]["type"] == "image"


def test_claude_failure_marks_rest_not_executed():
    ex, _ = make_exec()
    client = FakeAnthropic([
        resp([tool_use("a", "zoom", {"region": [1, 2]}),  # invalid -> error
              tool_use("b", "type", {"text": "x"})]),
        resp([NS(type="text", text="ok")], stop="end_turn"),
    ])
    brain = ClaudeBrain(ex, UiHooks(), Settings(), client=client)
    brain.run("x")
    results = client.requests[1]["messages"][-1]["content"]
    assert results[0]["is_error"] is True
    assert results[1]["content"] == NOT_EXECUTED


def test_claude_ask_user_and_point():
    ex, _ = make_exec()
    client = FakeAnthropic([
        resp([tool_use("q", "ask_user", {"question": "Send it?"}, toolset=None),
              tool_use("p", "point_at", {"x": 640, "y": 400, "label": "Send"}, toolset=None)]),
        resp([NS(type="text", text="done")], stop="end_turn"),
    ])
    points = []
    brain = ClaudeBrain(ex, UiHooks(ask=lambda q: True, point=lambda x, y, l: points.append((x, y, l))),
                        Settings(), client=client)
    brain.run("send")
    results = client.requests[1]["messages"][-1]["content"]
    assert "toolset_name" not in results[0]
    assert results[0]["content"][0]["text"] == "yes"
    assert points == [(720, 450, "Send")]


def test_guide_only_disables_actions():
    s = Settings(guide_only=True)
    brain = ClaudeBrain(make_exec()[0], UiHooks(), s, client=FakeAnthropic([]))
    cfg = brain._tools()[0]["configs"]
    assert cfg["left_click"] == {"enabled": False} and "screenshot" not in cfg


def test_interjection_is_appended():
    ex, _ = make_exec()
    client = FakeAnthropic([
        resp([tool_use("a", "wait", {"duration": 0})]),
        resp([NS(type="text", text="ok")], stop="end_turn"),
    ])
    brain = ClaudeBrain(ex, UiHooks(), Settings(), client=client)
    brain.interject("use Outlook instead")
    brain.run("email Ann")
    last = client.requests[1]["messages"][-1]["content"]
    assert last[-1] == {"type": "text", "text": "The user just said: use Outlook instead"}


# ---- local brain -----------------------------------------------------------------------
def test_extract_json_tolerant():
    assert extract_json('<think>hmm {no}</think> Sure! ```json\n{"a": {"b": "}"}}\n```') == {"a": {"b": "}"}}


class FakeHttp:
    def __init__(self, replies):
        self.replies = list(replies)
        self.bodies = []

    def post(self, url, json=None, headers=None):
        self.bodies.append(json)
        content = self.replies.pop(0)
        return NS(status_code=200, text="", raise_for_status=lambda: None,
                  json=lambda: {"choices": [{"message": {"content": content}}]})

    @contextmanager
    def stream(self, method, url, json=None, headers=None):
        content = self.post(url, json=json, headers=headers).json()["choices"][0]["message"]["content"]
        parts = [content[i:i + 7] for i in range(0, len(content), 7)]
        yield NS(status_code=200, extensions={}, iter_lines=lambda: iter(
            ["data: " + DUMPS({"choices": [{"delta": {"content": x}}]}) for x in parts] + ["data: [DONE]"]))


def test_local_brain_normalized_coords():
    ex, be = make_exec()
    http = FakeHttp([
        '{"actions":[{"action":"left_click","coordinate":[500,500]}],"done":false}',
        '{"actions":[],"done":true,"reply":"Clicked."}',
    ])
    replies = []
    brain = LocalBrain(ex, UiHooks(reply=replies.append), Settings(), http=http)
    brain.run("click the middle")
    assert replies == ["Clicked."]
    mv = [c for c in be.calls if c[0] == "move"][0]
    assert (mv[1], mv[2]) == (720, 450)
    body = http.bodies[0]
    assert body["model"] == "qwen3.5-35b-a3b"
    assert body["messages"][1]["content"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_local_brain_recovers_from_bad_json():
    ex, _ = make_exec()
    http = FakeHttp(["I think I should click", '{"done":true,"reply":"ok"}'])
    replies = []
    LocalBrain(ex, UiHooks(reply=replies.append), Settings(), http=http).run("x")
    assert replies == ["ok"]
    assert "not valid JSON" in http.bodies[1]["messages"][1]["content"][1]["text"]


def test_failsafe_becomes_stop():
    ex, be = make_exec()

    class FailSafeException(Exception):
        pass

    def boom(*a, **k):
        raise FailSafeException()
    be.hotkey = boom
    with pytest.raises(Cancelled):
        ex.run("key", {"text": "a"})
    assert ex.stop_event.is_set()


def test_remote_server_auth_and_routes():
    import urllib.request, urllib.error, socket
    from opendive.remote import RemoteServer
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    said, clicks = [], []
    srv = RemoteServer("secret", port, get_state=lambda: {"status": "Ready"}, on_say=said.append,
                       on_stop=lambda: None, on_new=lambda: None, on_answer=lambda ok: None,
                       on_click=lambda x, y: clicks.append((x, y)), grab_jpeg=lambda: b"\xff\xd8jpg")
    srv.start()
    base = f"http://127.0.0.1:{port}"
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/state?t=wrong")
        assert e.value.code == 403
        assert json.loads(urllib.request.urlopen(base + "/state?t=secret").read()) == {"status": "Ready"}
        assert b"OpenDive" in urllib.request.urlopen(base + "/?t=secret").read()
        post = lambda path, obj: urllib.request.urlopen(urllib.request.Request(
            base + path + "?t=secret", data=json.dumps(obj).encode(), headers={"Content-Type": "application/json"}))
        post("/say", {"text": "open mail"})
        post("/click", {"x": 0.5, "y": 0.25})
        post("/click", {"x": 5, "y": 0.25})   # out of range: ignored
        assert said == ["open mail"] and clicks == [(0.5, 0.25)]
    finally:
        srv.stop()


# ---- always listening -------------------------------------------------------------
from opendive.intent import IntentGate  # noqa: E402


def gate_with(replies):
    http = FakeHttp(replies)
    return IntentGate(Settings(), http=http), http


def test_wake_word_and_stop():
    g, http = gate_with([])
    d = g.decide("Hey OpenDive, open my mail", working=False)
    assert (d.kind, d.instruction) == ("command", "open my mail")
    d = g.decide("dive: scroll down", working=False)
    assert (d.kind, d.instruction) == ("command", "scroll down")
    assert g.decide("Stop!", working=True).kind == "stop"
    assert g.decide("uh huh", working=False).kind == "ignore"  # too short, no model call
    assert http.bodies == []
    assert g.decide("my computer is slow today", working=False).kind == "ignore"  # model says no


def test_model_filter_decides():
    g, http = gate_with([
        '{"addressed": false, "confidence": 0.9, "instruction": "", "reason": "talking to Tom"}',
        '{"addressed": true, "confidence": 0.85, "instruction": "Reply to Ann saying yes", "reason": "imperative"}',
        '{"addressed": true, "confidence": 0.4, "instruction": "open it", "reason": "unsure"}',
    ])
    assert g.decide("Tom, did you see the match last night", working=False).kind == "ignore"
    d = g.decide("reply to her saying yes", working=False)
    assert (d.kind, d.instruction) == ("command", "Reply to Ann saying yes")
    assert g.decide("maybe open it", working=False).kind == "ignore"   # below threshold
    ctx = http.bodies[1]["messages"][1]["content"]
    assert "Tom, did you see the match" in ctx and 'LATEST utterance: "reply to her saying yes"' in ctx


def test_filter_down_reports():
    class Boom:
        def post(self, *a, **k):
            raise httpx_err()
    import httpx

    def httpx_err():
        return httpx.ConnectError("refused")
    g = IntentGate(Settings(), http=Boom())
    assert g.decide("open the calendar please", working=False).reason.startswith("filter unavailable")


def test_listener_segments_speech():
    import numpy as np
    from opendive.voice import ContinuousListener, RATE
    got = []
    done = threading.Event()

    def on_utt(a):
        got.append(len(a) / RATE)
        done.set()
    lis = ContinuousListener(on_utt)
    n = RATE // 10
    quiet = np.zeros(n, dtype=np.float32) + 0.001
    t = np.arange(n) / RATE
    loud = (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    chunks = [quiet] * 10 + [loud] * 10 + [quiet] * 10 + [loud] * 1 + [quiet] * 10 + [None]
    it = iter(chunks)
    lis.process(lambda: next(it))
    done.wait(2)
    assert len(got) == 1 and 1.0 <= got[0] <= 2.2   # one utterance; the 0.1 s click is dropped

    got.clear()
    lis.muted.set()
    it = iter([loud] * 10 + [quiet] * 10 + [None])
    lis.process(lambda: next(it))
    assert got == []


# ---- self-improvement ----------------------------------------------------------------
from opendive.learning import Memory, extract_lessons, describe_episode  # noqa: E402


def test_memory_threshold_and_precedents(tmp_path):
    m = Memory(tmp_path / "m.json")
    base = 0.7
    for i in range(3):
        m.add_intent_example(f"we should open the window number {i}", False, "not_for_you")
    assert m.threshold(base) == 0.79          # 3 false triggers -> stricter
    m.add_intent_example("dim the screen a bit", True, "repeated_after_miss")
    assert m.threshold(base) == 0.76
    # persisted
    assert Memory(tmp_path / "m.json").data["intent_examples"][-1]["text"] == "dim the screen a bit"

    http = FakeHttp(['{"addressed": true, "confidence": 0.75, "instruction": "x", "reason": "r"}'])
    g = IntentGate(Settings(), http=http, memory=m)
    d = g.decide("should we open the window", working=False)
    ctx = http.bodies[0]["messages"][1]["content"]
    assert "past corrections" in ctx and "NOT for the assistant" in ctx
    assert d.kind == "ignore"                  # 0.75 < learned 0.76


def test_not_for_you_rule(tmp_path):
    g = IntentGate(Settings(), http=FakeHttp([]), memory=Memory(tmp_path / "m.json"))
    assert g.decide("no I wasn't talking to you", working=True).kind == "not_for_you"


def test_lessons_dedupe_relevance_and_reward(tmp_path):
    m = Memory(tmp_path / "m.json")
    assert m.add_lesson("Use Outlook for email, not Apple Mail", "email Ann")
    assert not m.add_lesson("Use Outlook for email, not Apple Mail.", "email Bob")   # reinforced
    m.add_lesson("Spotify search is Cmd+L", "play some jazz")
    assert m.data["lessons"][0]["score"] == 2
    top = m.relevant_lessons("send an email to Tom")
    assert top[0].startswith("Use Outlook")
    m.reward_lessons(["Spotify search is Cmd+L"], good=False)
    assert all("Spotify" not in l["text"] for l in m.data["lessons"])   # score hit 0 -> dropped


def test_extract_lessons_local(tmp_path):
    http = FakeHttp(['{"lessons": ["Prefer Outlook for email"]}'])
    ep = describe_episode("email Ann", ["key(cmd+space)", "type(Mail)"], ["no, use Outlook"], "completed")
    s = Settings(backend="local")
    assert extract_lessons(s, ep, http=http) == ["Prefer Outlook for email"]
    assert "no, use Outlook" in http.bodies[0]["messages"][1]["content"]


def test_lessons_reach_system_prompt():
    ex, _ = make_exec()
    client = FakeAnthropic([resp([NS(type="text", text="ok")], stop="end_turn")])
    brain = ClaudeBrain(ex, UiHooks(), Settings(), client=client)
    brain.lessons = ["Use Outlook"]
    brain.run("email Ann")
    assert "- Use Outlook" in client.requests[0]["system"]


# ---- favorite apps --------------------------------------------------------------------
def test_favorites_reach_both_brains():
    s = Settings(favorite_apps={"email": "Outlook", "music": "Spotify"})
    ex, _ = make_exec()
    client = FakeAnthropic([resp([NS(type="text", text="ok")], stop="end_turn")])
    ClaudeBrain(ex, UiHooks(), s, client=client).run("email Ann")
    sysmsg = client.requests[0]["system"]
    assert "- Email (sending, reading and replying to email): Outlook" in sysmsg
    assert "- Music (playing music and podcasts): Spotify" in sysmsg and "Calendar" not in sysmsg
    http = FakeHttp(['{"done":true,"reply":"ok"}'])
    LocalBrain(ex, UiHooks(), s, http=http).run("play jazz")
    assert "Spotify" in http.bodies[0]["messages"][0]["content"]


def test_no_favorites_no_section():
    from opendive.brains.base import system_prompt
    assert "favorite apps" not in system_prompt(False, "", None, {})


# ---- everyone brings their own connection -----------------------------------------------
def test_no_connection_is_built_in(tmp_path, monkeypatch):
    from pathlib import Path
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    s = Settings()
    assert s.anthropic_api_key == ""
    assert s.local_api_key == "local"          # placeholder, not a credential
    assert s.local_base_url.startswith("http://localhost:")
    assert not s.claude_available()
    assert s.remote_token != Settings().remote_token   # random for each install


@pytest.mark.skipif(__import__("sys").platform == "win32", reason="POSIX permissions")
def test_settings_are_private_to_the_user(tmp_path, monkeypatch):
    from pathlib import Path
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    Settings(anthropic_api_key="x").save()
    p = Settings.path()
    assert p.stat().st_mode & 0o777 == 0o600
    assert p.parent.stat().st_mode & 0o777 == 0o700


def test_settings_dialog_saves_local_server_key(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    from PySide6.QtWidgets import QApplication
    from opendive.ui import SettingsDialog
    monkeypatch.setattr(Settings, "path", classmethod(lambda cls: tmp_path / "settings.json"))
    app = QApplication.instance() or QApplication([])
    asked = []
    s = Settings()
    dlg = SettingsDialog(s, lambda url, key: asked.append((url, key)) or ["m"])
    dlg._refresh()
    dlg.local_key.setText(" my-server-key ")
    dlg._refresh()
    dlg.apply()
    assert [k for _, k in asked] == ["local", "my-server-key"]
    assert s.local_api_key == "my-server-key"
    del app


def test_missing_connection_is_explained(tmp_path, monkeypatch):
    import anthropic
    import httpx
    from pathlib import Path
    from opendive.config import connection_help
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    s = Settings(backend="claude")
    with pytest.raises(Exception) as e:   # fails before anything is sent
        anthropic.Anthropic().messages.create(model="m", max_tokens=1, messages=[{"role": "user", "content": "hi"}])
    assert "your own Claude account" in connection_help(e.value, s)
    s = Settings(backend="local", local_base_url="http://localhost:9/v1")
    assert "http://localhost:9/v1" in connection_help(httpx.ConnectError("refused"), s)
    assert connection_help(ValueError("x"), s) == ""
