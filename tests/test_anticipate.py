"""Anticipation: understanding speech early, using the head start, and dropping wrong guesses."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace as NS

import numpy as np
import pytest
from PIL import ImageDraw

from opendive.anticipate import Anticipator, looks_like_request, request_key
from opendive.brains.base import Prepared, UiHooks
from opendive.brains.claude_brain import ClaudeBrain
from opendive.brains.local_brain import LocalBrain
from opendive.config import Settings
from opendive.executor import Cancelled
from opendive.intent import IntentGate
from opendive.learning import Memory
from opendive.screen import screen_changed
from opendive.voice import RATE, ContinuousListener
from test_core import FakeAnthropic, FakeCapturer, FakeHttp, make_exec, resp, tool_use


def until(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False


def verdict(addressed=True, conf=0.95, instruction="", complete=False, predicted="", pconf=0.0):
    return json.dumps({"addressed": addressed, "confidence": conf, "instruction": instruction, "reason": "r",
                       "complete": complete, "predicted": predicted, "predicted_confidence": pconf})


class Plan:
    def __init__(self, request):
        self.request, self.cancelled = request, False

    def cancel(self):
        self.cancelled = True


class Rig:
    """Anticipator where the 'audio' is simply the text said so far."""

    def __init__(self, tmp_path, replies=(), **kw):
        self.http = FakeHttp(list(replies))
        self.memory = Memory(tmp_path / "m.json")
        self.gate = IntentGate(Settings(), http=self.http, memory=self.memory)
        self.plans, self.transcribed, self.shown = [], [], []
        self.a = Anticipator(self._transcribe, self.gate, self.memory, prepare=self._prepare,
                             working=lambda: False, on_guess=lambda s, r: self.shown.append((s, r)), **kw)

    def _transcribe(self, audio):
        self.transcribed.append(audio)
        return audio

    def _prepare(self, request):
        self.plans.append(Plan(request))
        return self.plans[-1]


# ---- what counts as the same request ------------------------------------------------
@pytest.mark.parametrize("a,b", [
    ("Open my mail.", "open my mail"),
    ("Um, can you please open my mail?", "open my mail"),
])
def test_same_request(a, b):
    assert request_key(a) == request_key(b)


@pytest.mark.parametrize("a,b", [
    ("send it to Ann", "send it to Anna"),
    ("send it", "don't send it"),
    ("reply saying yes", "reply saying yes please"),
    ("set it to 1.5", "set it to 15"),
    ("delete the file", "delete the files"),
])
def test_different_request(a, b):
    assert request_key(a) != request_key(b)


def test_openers():
    assert looks_like_request("Can you open the") and looks_like_request("stuur een mail")
    assert not looks_like_request("yesterday we went to")


# ---- the anticipator ------------------------------------------------------------------
def test_right_guess_is_used(tmp_path):
    r = Rig(tmp_path, [verdict(predicted="open my mail and write to Ann", pconf=0.9)])
    u = r.a.begin()
    r.a.partial(u, "open my mail and", 8, False)
    assert until(lambda: r.plans)
    assert r.plans[0].request == "open my mail and write to Ann"
    assert until(lambda: r.shown) and r.shown[-1] == ("open my mail and", "write to Ann")
    u.mark = 15
    text = r.a.finish(u, "Open my mail and write to Ann.")
    d = r.gate.decide(text, False, early=lambda: r.a.decision(u, text))
    assert d.kind == "command" and len(r.http.bodies) == 1     # no second model call
    assert r.a.take_plan(u, d.instruction) is r.plans[0] and not r.plans[0].cancelled


def test_wrong_guess_is_dropped_and_real_words_are_judged(tmp_path):
    r = Rig(tmp_path, [verdict(predicted="open my mail and write to Ann", pconf=0.9),
                       verdict(instruction="Open my mail and delete the draft")])
    u = r.a.begin()
    r.a.partial(u, "open my mail and", 8, False)
    assert until(lambda: r.plans)
    u.mark = 15
    text = r.a.finish(u, "open my mail and delete the draft")
    d = r.gate.decide(text, False, early=lambda: r.a.decision(u, text))
    assert d.instruction == "Open my mail and delete the draft" and len(r.http.bodies) == 2
    assert r.a.take_plan(u, d.instruction) is None
    assert r.plans[0].cancelled


def test_wrong_guess_is_dropped_mid_sentence(tmp_path):
    r = Rig(tmp_path, [verdict(predicted="open my mail and write to Ann", pconf=0.9)])
    u = r.a.begin()
    r.a.partial(u, "open my mail and", 8, False)
    assert until(lambda: r.plans)
    r.a.partial(u, "open my mail and wri", 10, False)
    time.sleep(0.05)
    assert not r.plans[0].cancelled
    r.a.partial(u, "open my mail and delete the", 14, False)
    assert until(lambda: r.plans[0].cancelled)


def test_background_talk_never_reaches_the_brain(tmp_path):
    r = Rig(tmp_path, [verdict(addressed=False, conf=0.9)])
    u = r.a.begin()
    r.a.partial(u, "yesterday we went to the", 8, False)
    assert until(lambda: u.background)
    r.a.partial(u, "yesterday we went to the beach with", 14, False)   # not even transcribed
    r.a.partial(u, "yesterday we went to the beach with Tom", 16, True)
    assert until(lambda: u.decisions)
    assert len(r.transcribed) == 2 and len(r.http.bodies) == 1
    u.mark = 16
    text = r.a.finish(u, "unused")
    assert r.gate.decide(text, False, early=lambda: r.a.decision(u, text)).kind == "ignore"
    assert r.plans == [] and r.shown == [] and len(r.http.bodies) == 1


def test_low_confidence_prediction_is_not_acted_on(tmp_path):
    r = Rig(tmp_path, [verdict(predicted="open my mail", pconf=0.4)])
    u = r.a.begin()
    r.a.partial(u, "open my", 8, False)
    assert until(lambda: u.decisions)
    time.sleep(0.05)
    assert r.plans == []


def test_push_to_talk_prepares_at_the_pause_and_reuses_the_transcript(tmp_path):
    r = Rig(tmp_path, shared_model=lambda: True)
    u = r.a.begin(direct=True)
    r.a.partial(u, "scroll down", 9, True)
    assert until(lambda: r.plans)
    u.mark = 9
    assert r.a.finish(u, "never transcribed") == "scroll down"
    assert r.a.take_plan(u, "scroll down") is r.plans[0]
    assert r.http.bodies == []          # one local server: no guess queued in front of the step


def test_habits_predict_without_a_model(tmp_path):
    r = Rig(tmp_path)
    for _ in range(2):
        r.memory.add_request("Open Spotify and play jazz")
        r.memory.add_request("open the calendar")
    u = r.a.begin(direct=True)
    r.a.partial(u, "open spot", 8, False)
    assert until(lambda: r.plans) and r.plans[0].request == "Open Spotify and play jazz"
    r.a.partial(u, "open spotify and play jazz", 20, True)
    assert until(lambda: r.a.is_complete(u, 20))   # known request: no need to wait out the silence
    assert len(r.plans) == 1 and r.http.bodies == []


def test_plans_are_capped(tmp_path):
    r = Rig(tmp_path, shared_model=lambda: True)
    u = r.a.begin(direct=True)
    for i, w in enumerate(["open one", "open two", "open three", "open four"]):
        r.a.partial(u, w, i, True)
        assert until(lambda: i in u.heard)
        time.sleep(0.02)
    assert len(r.plans) == 3
    assert until(lambda: all(p.cancelled for p in r.plans))    # "open four" contradicts them all


def test_filter_offline_backs_off(tmp_path):
    r = Rig(tmp_path)       # FakeHttp without replies raises
    assert r.gate.anticipate("open the", False, False, []) is None
    r.gate.anticipate("open the door", False, False, [])
    assert len(r.http.bodies) == 1


def test_continuation_skips_the_filter_but_not_the_rules(tmp_path):
    r = Rig(tmp_path)
    assert r.gate.decide("and write to Ann", True, continuation=True).kind == "command"
    assert r.gate.decide("stop", True, continuation=True).kind == "stop"
    assert r.gate.decide("not you", True, continuation=True).kind == "not_for_you"


# ---- the microphone side -----------------------------------------------------------------
def test_listener_reports_partials_ends_early_and_marks_continuation():
    class Ears:
        def __init__(self):
            self.partials, self.first = [], None

        def begin(self, direct=False):
            u = NS(direct=direct, continuation=False, mark=None)
            self.first = self.first or u
            return u

        def partial(self, utt, audio, mark, paused):
            self.partials.append((mark, paused))

        def pace(self):
            return 0.6

        def is_complete(self, utt, mark):
            return utt is self.first

        def cancel(self, utt):
            pass

    got = []
    lis = ContinuousListener(lambda a, u: got.append((round(len(a) / RATE, 1), u)))
    lis.anticipator = ears = Ears()
    n = RATE // 10
    quiet = np.full(n, 0.001, dtype=np.float32)
    loud = (0.2 * np.sin(2 * np.pi * 220 * np.arange(n) / RATE)).astype(np.float32)
    it = iter([quiet] * 5 + [loud] * 16 + [quiet] * 10 + [loud] * 6 + [quiet] * 30 + [loud] * 6 + [quiet] * 10 + [None])
    lis.process(lambda: next(it))
    assert until(lambda: len(got) == 3)
    got.sort(key=lambda g: -g[0])
    assert got[0][1] is ears.first and got[0][0] < 2.5          # 0.5 s of silence instead of 0.8
    assert got[0][1].mark == 19 and (19, True) in ears.partials and (9, False) in ears.partials
    assert sorted(u.continuation for _, u in got) == [False, False, True]


# ---- using the prepared step ----------------------------------------------------------------
def prepared(brain, task):
    p = brain.prepare(task, [])
    assert p.done.wait(3)
    return p


CLICK = [tool_use("a", "left_click", {"coordinate": [640, 400]})]
DONE = resp([NS(type="text", text="ok")], stop="end_turn")


def test_claude_uses_prepared_step_and_preparing_never_acts():
    ex, be = make_exec()
    client = FakeAnthropic([resp(CLICK), DONE])
    said = []
    brain = ClaudeBrain(ex, UiHooks(reply=said.append, status=said.append, progress=said.append), Settings(),
                        client=client)
    p = prepared(brain, "click it")
    assert be.calls == [] and said == [] and brain.messages == [] and ex.frame is None
    brain.run("click it", p)
    assert ("click", "left", 1) in be.calls and len(client.requests) == 2
    assert [m["role"] for m in client.requests[1]["messages"]] == ["user", "assistant", "user"]


@pytest.mark.parametrize("why", ["screen", "conversation", "failed", "cancelled"])
def test_prepared_step_is_dropped_when_it_no_longer_fits(why):
    ex, be = make_exec()
    client = FakeAnthropic([] if why == "failed" else [resp(CLICK)])
    brain = ClaudeBrain(ex, UiHooks(), Settings(), client=client)
    p = prepared(brain, "click it")
    if why == "screen":
        class Dialog(FakeCapturer):
            def capture(self):
                f = super().capture()
                ImageDraw.Draw(f.image).rectangle([400, 300, 800, 500], fill="black")
                return f
        ex.capturer = Dialog()
    elif why == "conversation":
        brain.reset()
    elif why == "cancelled":
        p.cancel()
    client.responses = [DONE]
    brain.run("click it", p)
    assert be.calls == [] and client.responses == []     # asked again, and did what that answer said


def test_slow_prepared_step_is_waited_for_and_can_be_stopped():
    ex, _ = make_exec()
    brain = ClaudeBrain(ex, UiHooks(), Settings(), client=FakeAnthropic([]))
    p = Prepared(brain, "x", [])
    p.frame = ex.capturer.capture()
    threading.Timer(0.1, ex.stop_event.set).start()
    with pytest.raises(Cancelled):
        brain.run("x", p)
    assert p.cancelled.is_set()


def test_small_changes_and_own_bar_do_not_count():
    a, b = FakeCapturer().capture(), FakeCapturer().capture()
    ImageDraw.Draw(b.image).rectangle([600, 400, 602, 416], fill="black")   # caret
    assert not screen_changed(a, b)
    ImageDraw.Draw(b.image).rectangle([400, 10, 800, 200], fill="black")
    assert screen_changed(a, b) and not screen_changed(a, b, (0.3, 0.0, 0.7, 0.3))


# ---- correcting ---------------------------------------------------------------------------------
def test_claude_correction_drops_steps_already_planned():
    ex, be = make_exec()
    client = FakeAnthropic([])
    brain = ClaudeBrain(ex, UiHooks(), Settings(), client=client)
    script = [resp(CLICK), DONE, DONE]

    def create(**kw):
        client.requests.append(json.loads(json.dumps(kw["messages"], default=str)))
        if len(client.requests) <= 2:
            brain.interject(f"correction {len(client.requests)}")    # spoken while the model thinks
        return script.pop(0)
    client.beta.messages.create = create
    brain.run("click it")
    assert be.calls == []
    assert client.requests[1][-1]["content"][-1]["text"].endswith("correction 1")
    # said while it was finishing: not lost either
    assert client.requests[2][-1]["content"][-1]["text"].endswith("correction 2")


def test_local_correction_drops_steps_already_planned():
    ex, be = make_exec()
    http = FakeHttp(['{"actions":[{"action":"left_click","coordinate":[500,500]}],"done":true,"reply":"x"}',
                     '{"actions":[],"done":true,"reply":"ok"}'])
    replies = []
    brain = LocalBrain(ex, UiHooks(reply=replies.append), Settings(), http=http)
    post = http.post

    def talk_over(*a, **k):
        if not http.bodies:
            brain.interject("no, the other one")
        return post(*a, **k)
    http.post = talk_over
    brain.run("click it")
    assert be.calls == [] and replies == ["ok"]
    assert "USER INTERJECTED: no, the other one" in http.bodies[1]["messages"][1]["content"][1]["text"]


# ---- local server: streaming, and hanging up on a wrong guess --------------------------------------
@pytest.fixture
def local_server():
    state = NS(slow=False, hung_up=threading.Event(), started=threading.Event())

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            state.started.set()
            try:
                if state.slow:
                    for _ in range(200):
                        self.wfile.write(b": still thinking\n\n")
                        self.wfile.flush()
                        time.sleep(0.02)
                for part in ('{"actions":[],"do', 'ne":true,"reply":"hi"}'):
                    self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"content": part}}]}).encode() + b"\n\n")
                self.wfile.write(b"data: [DONE]\n\n")
            except OSError:
                state.hung_up.set()

        def log_message(self, *a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{srv.server_port}/v1"
    yield state
    srv.shutdown()


def test_local_prepared_step_over_http(local_server):
    ex, _ = make_exec()
    replies = []
    brain = LocalBrain(ex, UiHooks(reply=replies.append), Settings(local_base_url=local_server.url))
    brain.run("hello", prepared(brain, "hello"))
    assert replies == ["hi"]


def test_local_wrong_guess_hangs_up(local_server):
    local_server.slow = True
    ex, _ = make_exec()
    brain = LocalBrain(ex, UiHooks(), Settings(local_base_url=local_server.url))
    p = brain.prepare("hello", [])
    assert local_server.started.wait(3)
    time.sleep(0.05)
    p.cancel()
    assert p.done.wait(1) and p.useless
    assert local_server.hung_up.wait(2)


# ---- habits ------------------------------------------------------------------------------------------
def test_request_history(tmp_path):
    m = Memory(tmp_path / "m.json")
    for t in ("open mail", "play some jazz", "open mail", "play some jazz.", "open maps"):
        m.add_request(t)
    assert [r["text"] for r in m.requests_starting("open ma")] == ["open mail", "open maps"]
    m.add_request("open mail")
    assert m.requests_starting("play so")[0]["weight"] == 4       # said twice, and it follows "open mail"
    assert Memory(tmp_path / "m.json").requests_starting("open mail")[0]["full"]
    m.reset()
    assert m.requests_starting("open") == []
