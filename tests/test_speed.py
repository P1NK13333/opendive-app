"""Not waiting when there's no need to: steps done while the model writes, the screen sent along, instant commands."""
import json
import threading
import time

import pytest
from PIL import ImageDraw

from opendive import executor as executor_module
from opendive import instant
from opendive.brains.base import Reply, UiHooks
from opendive.brains.claude_brain import ClaudeBrain
from opendive.brains.local_brain import LocalBrain, StepReader
from opendive.config import Settings
from opendive.executor import Cancelled
from opendive.instant import instant_command, run_instant
from opendive.talk import Talk
from test_anticipate import DONE, until
from test_core import FakeAnthropic, FakeStream, make_exec, resp, tool_use


def typing(i, text):
    return tool_use(i, "type", {"text": text})


def slow_claude(ex, blocks, gate, **hooks):
    """A Claude that has written the first block, and writes the others when `gate` is set."""
    client = FakeAnthropic([])
    script = [FakeStream(resp(blocks), between=lambda i: i == 0 or gate.wait(5)), FakeStream(DONE)]

    def stream(**kw):
        client.requests.append(json.loads(json.dumps(kw["messages"], default=str)))
        return script.pop(0)
    client.messages.stream = stream
    return ClaudeBrain(ex, UiHooks(**hooks), Settings(), client=client), client


def in_thread(fn):
    out = []

    def work():
        try:
            fn()
        except BaseException as e:
            out.append(e)
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.error = out
    return t


# ---- Claude ---------------------------------------------------------------------------------
def test_claude_step_is_done_while_the_next_is_being_written():
    ex, be = make_exec()
    gate = threading.Event()
    brain, client = slow_claude(ex, [typing("a", "one"), typing("b", "two")], gate)
    t = in_thread(lambda: brain.run("go"))
    assert until(lambda: ("write", "one") in be.calls)
    assert ("write", "two") not in be.calls and len(client.requests) == 1
    gate.set()
    t.join(3)
    assert [c for c in be.calls if c[0] == "write"] == [("write", "one"), ("write", "two")]
    answers = client.requests[1][-1]["content"]
    assert [a.get("tool_use_id") for a in answers[:2]] == ["a", "b"]


def test_enter_and_everything_after_it_wait_for_the_whole_answer():
    ex, be = make_exec()
    gate = threading.Event()
    brain, _ = slow_claude(ex, [tool_use("a", "key", {"text": "Return"}), typing("b", "x")], gate)
    t = in_thread(lambda: brain.run("go"))
    time.sleep(0.15)
    assert be.calls == []
    gate.set()
    t.join(3)
    assert [c[0] for c in be.calls] == ["hotkey", "write"]


def test_stop_and_corrections_do_not_wait_for_the_model():
    for correct in (False, True):
        ex, be = make_exec()
        gate = threading.Event()
        brain, client = slow_claude(ex, [typing("a", "one"), typing("b", "two")], gate)
        t = in_thread(lambda: brain.run("go"))
        assert until(lambda: ("write", "one") in be.calls)
        brain.interject("no, the other") if correct else ex.stop_event.set()
        t.join(2)
        assert not t.is_alive() and ("write", "two") not in be.calls
        said = " ".join(c.get("text", "") for c in brain.messages[0]["content"])
        assert "already done this: Typing \u201cone\u201d" in said
        if correct:
            assert "no, the other" in said and len(client.requests) == 2
        else:
            assert isinstance(t.error[0], Cancelled) and "stopped" in said
        gate.set()


def test_the_screen_comes_along_after_an_action_but_only_once():
    def images(content):
        return sum(b["type"] == "image" for b in content)
    ex, _ = make_exec()
    client = FakeAnthropic([
        resp([typing("a", "x")]),
        resp([typing("b", "y"), tool_use("s", "screenshot", {})]),
        resp([tool_use("p", "point_at", {"x": 1, "y": 1, "label": "l"}, toolset=None)]), DONE])
    ClaudeBrain(ex, UiHooks(), Settings(), client=client).run("go")
    last = [r["messages"][-1]["content"] for r in client.requests]
    assert images(last[1]) == 1
    assert images(last[2]) == 0 and last[2][1]["content"][0]["type"] == "image"    # it looked for itself
    assert images(last[3]) == 0
    assert last[1][-2]["source"]["media_type"] == "image/jpeg"


# ---- the local model -----------------------------------------------------------------------------
def test_step_reader():
    r = StepReader()
    text = '<think>"actions": [{"x":1}]</think>{"note":"a \\"actions\\": [ b","actions":[{"action":"type","text":"}]{\\""},' \
           ' {"action":"wait","n":{"m":1}}],"done":false,"other":[{"no":1}]}'
    got = [a for ch in text for a in r.feed(ch)]
    assert got == [{"action": "type", "text": '}]{"'}, {"action": "wait", "n": {"m": 1}}]


def local_brain(ex, chat, **hooks):
    brain = LocalBrain(ex, UiHooks(**hooks), Settings())
    brain._chat = chat
    return brain


def test_local_step_is_done_while_the_rest_is_written():
    ex, be = make_exec()
    gate = threading.Event()
    replies = []

    def chat(reply, body):
        reply.put({"action": "type", "text": "one"})
        gate.wait(5)
        reply.put({"action": "type", "text": "two"})
        return '{"actions":[{"action":"type","text":"one"},{"action":"type","text":"two"}],"done":true,"reply":"ok"}'
    t = in_thread(lambda: local_brain(ex, chat, reply=replies.append).run("go"))
    assert until(lambda: ("write", "one") in be.calls) and ("write", "two") not in be.calls
    gate.set()
    t.join(3)
    assert [c for c in be.calls if c[0] == "write"] == [("write", "one"), ("write", "two")] and replies == ["ok"]


def test_stop_works_before_the_local_model_says_anything():
    ex, _ = make_exec()
    hung_up = threading.Event()

    def chat(reply, body):
        reply.on_cancel = hung_up.set
        hung_up.wait(5)
        return "{}"
    t = in_thread(lambda: local_brain(ex, chat).run("go"))
    time.sleep(0.1)
    ex.stop_event.set()
    t.join(1)
    assert not t.is_alive() and hung_up.is_set() and isinstance(t.error[0], Cancelled)


def test_an_unreadable_end_does_not_repeat_what_was_done():
    ex, be = make_exec()
    bodies = []

    def chat(reply, body):
        bodies.append(body)
        if len(bodies) == 1:
            reply.put({"action": "type", "text": "one"})
            return '{"actions":[{"action":"type","text":"one"}, oops'
        return '{"actions":[],"done":true,"reply":"ok"}'
    local_brain(ex, chat).run("go")
    assert be.calls.count(("write", "one")) == 1
    asked = bodies[1]["messages"][1]["content"][1]["text"]
    assert 'type {"text": "one"} ok' in asked and "not valid JSON" in asked


def test_reply_raises_what_went_wrong():
    def work(reply):
        reply.put(1)
        raise ValueError("gone")
    seen = []
    with pytest.raises(ValueError):
        for x in Reply().start(work).each(lambda: None):
            seen.append(x)
    assert seen == [1]


# ---- looking at the right moment ----------------------------------------------------------------
def test_screenshot_after_an_action_waits_until_the_screen_rests(monkeypatch):
    monkeypatch.setattr(executor_module, "SETTLE_FIRST", 0.01)
    monkeypatch.setattr(executor_module, "SETTLE_AGAIN", 0.01)
    ex, _ = make_exec()
    capture, taken = ex.capturer.capture, []

    def moving():
        f = capture()
        taken.append(f)
        if len(taken) < 4:      # a menu sliding open
            ImageDraw.Draw(f.image).rectangle([100, 100, 200 + 150 * len(taken), 500], fill="black")
        return f
    ex.capturer.capture = moving
    ex.screenshot()
    assert len(taken) == 1                  # nothing was done yet: no reason to wait
    ex.run("type", {"text": "a"})
    assert ex.screenshot() is taken[-1] and len(taken) == 5
    ex.screenshot()
    assert len(taken) == 6


# ---- commands that need no model ---------------------------------------------------------------------
@pytest.mark.parametrize("said,done", [
    ("Scroll down.", "Scrolled down"), ("Can you go back, please?", "Went back"), ("new tab", "Opened a new tab"),
    ("scroll naar beneden", "Scrolled down"), ("copy that", "Copied"), ("Go to nytimes.com.", "Opened nytimes.com"),
    ("search the web for trains to Ghent", "Searched the web for \u201ctrains to ghent\u201d"),
])
def test_instant_commands(said, done):
    assert instant_command(said).done == done


@pytest.mark.parametrize("said", [
    "go back to the email", "copy that to Ann", "open readme.md", "scroll", "google", "search for Ann", "close the tab",
    "google cheap trains and open the first one", "don't scroll down", "delete that", "send it", "",
])
def test_everything_else_goes_to_the_brain(said):
    assert instant_command(said) is None


def test_running_instant_commands(monkeypatch):
    ex, be = make_exec()
    assert run_instant(instant_command("scroll down"), ex) and be.calls[-1][0] == "scroll"
    opened = []
    monkeypatch.setattr(instant, "open_url", lambda url, browser: opened.append(url) or True)
    assert run_instant(instant_command("search the web for a&b; rm"), ex)
    assert opened == ["https://www.google.com/search?q=a%26b+rm"]


def test_an_answer_overtaken_by_the_rest_of_the_sentence_is_not_waited_for():
    ex, be = make_exec()
    talk = Talk("open my mail")
    asked, hung_up = [], threading.Event()

    def chat(reply, body):
        asked.append(body["messages"][1]["content"][1]["text"])
        if len(asked) == 1:
            return '{"actions":[{"action":"type","text":"mail"}],"done":false}'
        if len(asked) == 2:         # still reading while the user finishes the sentence
            reply.on_cancel = hung_up.set
            hung_up.wait(5)
            return "{}"
        return '{"actions":[{"action":"type","text":"Ann"}],"done":true,"reply":"ok"}'
    brain = local_brain(ex, chat)
    t = in_thread(lambda: brain.run("open my mail", None, talk))
    assert until(lambda: len(asked) == 2)
    talk.update("open my mail and find Ann", paused=True)
    assert until(lambda: ("write", "Ann") in be.calls)
    talk.finish("open my mail and find Ann")
    t.join(3)
    assert hung_up.is_set() and "find Ann" in asked[2] and be.calls.count(("write", "mail")) == 1


def test_nothing_planned_after_a_question_happens_on_a_no():
    ex, be = make_exec()
    client = FakeAnthropic([resp([tool_use("q", "ask_user", {"question": "Send it?"}, toolset=None),
                                  tool_use("c", "left_click", {"coordinate": [1, 1]})]), DONE])
    ClaudeBrain(ex, UiHooks(ask=lambda q: False), Settings(), client=client).run("send it")
    assert be.calls == []

    def chat(reply, body):
        reply.put({"action": "ask_user", "question": "Send it?"})
        reply.put({"action": "type", "text": "x"})
        return '{"actions":[{"action":"ask_user","question":"Send it?"},{"action":"type","text":"x"}],"done":true}'
    local_brain(ex, chat, ask=lambda q: False).run("send it")
    assert be.calls == []
