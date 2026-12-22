"""Acting while the user is still talking: when to start, what to pass on, when to hold back."""
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from opendive import apps
from opendive.anticipate import Anticipator
from opendive.brains.base import UiHooks
from opendive.brains.claude_brain import ClaudeBrain
from opendive.brains.local_brain import LocalBrain
from opendive.config import Settings
from opendive.executor import Cancelled
from opendive.talk import Talk, before_joint, clear_part, live_opening, unfinished
from test_anticipate import CLICK, DONE, Rig, until, verdict
from test_core import FakeAnthropic, FakeHttp, make_exec, resp, tool_use


# ---- which words are clear enough ---------------------------------------------------
@pytest.mark.parametrize("said,clear", [
    ("open my mail and find the", "open my mail"),
    ("open my mail and find Ann and then reply", "open my mail and find Ann"),
    ("Open Spotify. Play some jazz", "Open Spotify"),
    ("open de agenda en zoek", "open de agenda"),
    ("open my mail and", ""),
    ("play rock and roll", ""),
    ("open my mail", ""),
    ("Tom, open the window and close the door", ""),     # to someone else: not a request opener
])
def test_clear_part(said, clear):
    assert clear_part(said) == clear


def test_unfinished():
    assert unfinished("open my") and unfinished("send it to") and unfinished("scroll")
    assert not unfinished("scroll down")
    assert before_joint("open my mail and") == "open my mail" and before_joint("open my mail") == ""


# ---- starting ----------------------------------------------------------------------------
class LiveRig(Rig):
    def __init__(self, tmp_path, replies=(), **kw):
        self.started, self.stopped = [], []
        super().__init__(tmp_path, replies, on_live=lambda u, r: self.started.append((u, r)),
                         on_stop=lambda: self.stopped.append(1), **kw)


def test_starts_on_the_first_step_and_passes_the_rest_on(tmp_path):
    r = LiveRig(tmp_path, [verdict(), verdict()])
    u = r.a.begin(direct=True)
    r.a.partial(u, "open my mail and", 8, False)
    assert until(lambda: r.http.bodies) and r.started == []
    r.a.partial(u, "open my mail and find the", 12, False)
    assert until(lambda: r.started) and r.started[0][1] == "open my mail"
    r.a.partial(u, "open my mail and find the invoice", 16, False)
    assert until(lambda: u.talk.said.endswith("invoice"))
    assert len(r.started) == 1


def test_overheard_speech_starts_only_after_the_filter_accepts_it(tmp_path):
    r = LiveRig(tmp_path, [verdict(addressed=False, conf=0.9)])
    u = r.a.begin()
    r.a.partial(u, "open the window and close the door", 12, False)
    assert until(lambda: u.decisions)
    time.sleep(0.05)
    assert r.started == []
    r = LiveRig(tmp_path, [verdict()])
    u = r.a.begin()
    r.a.partial(u, "open my mail and find the", 12, False)
    assert until(lambda: r.started)


def test_wake_word_starts_at_a_pause(tmp_path):
    r = LiveRig(tmp_path)
    u = r.a.begin()
    r.a.partial(u, "OpenDive, scroll down", 9, True)
    assert until(lambda: r.started) and r.started[0][1] == "scroll down" and u.named
    u = r.a.begin()
    r.a.partial(u, "OpenDive, send it to", 9, True)      # nobody stops there
    time.sleep(0.05)
    assert len(r.started) == 1


def test_known_app_opens_without_waiting_for_the_next_step(tmp_path):
    r = LiveRig(tmp_path, opens_app=lambda q: q == "open my mail")
    u = r.a.begin(direct=True)
    r.a.partial(u, "open my mail and", 8, False)
    assert until(lambda: r.started)


def test_dropped_speech_does_not_leave_the_task_waiting(tmp_path):
    r = LiveRig(tmp_path)
    u = r.a.begin(direct=True)
    r.a.partial(u, "scroll down", 9, True)
    assert until(lambda: r.started)
    r.a.cancel(u)
    assert u.talk.finished


def test_spoken_stop_works_at_the_pause(tmp_path):
    r = LiveRig(tmp_path)
    r.a.working = lambda: True
    r.a.partial(r.a.begin(), "Stop!", 5, True)
    assert until(lambda: r.stopped)


# ---- what the brain hears ---------------------------------------------------------------------
def test_talk_tells_extensions_from_changes_of_mind():
    t = Talk("open my mail", "open my mail and fi")
    t.update("open my mail and find Tom")
    assert not t.turned and "find Tom" in t.note() and t.note() == ""
    t.update("open my mail and find Tom no wait Ann")
    assert t.turned and "changed" in t.note() and not t.turned
    t.update("open my maps and find Ann")
    assert t.turned
    t.finish("open my maps and find Ann.")
    assert "whole request" in t.note() and t.note() == ""


def test_waits_between_words_but_not_at_a_pause():
    t = Talk("open my mail", "open my mail and find the")
    assert t.note()
    t.update("open my mail and find the invoice")
    assert not t._worth_acting()
    t.update("open my mail and find the invoice and reply")
    assert t._worth_acting()
    t.note()
    t.update("open my mail and find the invoice and reply to Ann", paused=True)
    assert t._worth_acting()


def run_live(brain, talk, request="open my mail"):
    out = NS(error=None)

    def work():
        try:
            brain.run(live_opening(request), talk=talk)
        except Exception as e:
            out.error = e
    out.thread = threading.Thread(target=work, daemon=True)
    out.thread.start()
    return out


WAITING = resp([NS(type="text", text="waiting")], stop="end_turn")


def test_claude_acts_during_the_sentence_and_replies_after_it():
    ex, be = make_exec()
    replies = []
    client = FakeAnthropic([resp(CLICK), WAITING, resp([tool_use("b", "type", {"text": "invoice"})]), DONE])
    brain = ClaudeBrain(ex, UiHooks(reply=replies.append), Settings(), client=client)
    talk = Talk("open my mail")
    run = run_live(brain, talk)
    assert until(lambda: len(client.requests) == 2)
    assert ("click", "left", 1) in be.calls and replies == []       # already done, sentence still going
    talk.finish("open my mail and find the invoice")
    run.thread.join(3)
    assert ("write", "invoice") in be.calls and replies == ["ok"]
    # in a message of its own, or added to the last one when the answer "waiting" was overtaken
    assert any("find the invoice" in c.get("text", "") for c in client.requests[2]["messages"][-1]["content"])
    assert brain.talk is None


def test_nothing_added_means_no_extra_call():
    ex, _ = make_exec()
    replies = []
    client = FakeAnthropic([DONE])
    talk = Talk("open my mail")
    run = run_live(ClaudeBrain(ex, UiHooks(reply=replies.append), Settings(), client=client), talk)
    assert until(lambda: client.requests)
    talk.finish("Open my mail.")
    run.thread.join(3)
    assert replies == ["ok"] and len(client.requests) == 1


def test_change_of_mind_drops_the_planned_step():
    ex, be = make_exec()
    client = FakeAnthropic([])
    talk = Talk("open my mail")
    script = [resp(CLICK), DONE]

    def create(**kw):
        client.requests.append(json.loads(json.dumps(kw["messages"], default=str)))
        if len(client.requests) == 1:
            talk.finish("open my mail no wait open my calendar")
        return script.pop(0)
    client.beta.messages.create = create
    run = run_live(ClaudeBrain(ex, UiHooks(), Settings(), client=client), talk)
    run.thread.join(3)
    assert be.calls == []
    last = client.requests[1][-1]["content"][-1]["text"]
    assert "calendar" in last and "latest version" in last


def test_sending_waits_for_the_end_of_the_sentence():
    ex, be = make_exec()
    asked = []
    client = FakeAnthropic([
        resp([tool_use("k", "key", {"text": "ctrl+Return"})]),
        resp([tool_use("q", "ask_user", {"question": "Send it?"}, toolset=None)]),
        resp([tool_use("q2", "ask_user", {"question": "Send it to both?"}, toolset=None)]),
        DONE])
    brain = ClaudeBrain(ex, UiHooks(ask=lambda q: asked.append(q) or True), Settings(), client=client)
    talk = Talk("send it to Ann")
    run = run_live(brain, talk, "send it to Ann")
    assert until(lambda: len(client.requests) == 2)
    time.sleep(0.1)
    assert be.calls == [] and asked == []
    talk.finish("send it to Ann and Tom")
    run.thread.join(3)
    assert asked == ["Send it to both?"]        # not the question about half the request


def test_stop_while_waiting_for_more_words():
    ex, _ = make_exec()
    run = run_live(ClaudeBrain(ex, UiHooks(), Settings(), client=FakeAnthropic([WAITING])), Talk("open my mail"))
    time.sleep(0.1)
    ex.stop_event.set()
    run.thread.join(3)
    assert isinstance(run.error, Cancelled)


def test_local_brain_waits_and_continues():
    ex, be = make_exec()
    http = FakeHttp(['{"actions":[{"action":"type","text":"mail"}],"done":false}', '{"actions":[],"done":false}',
                     '{"actions":[{"action":"type","text":"Ann"}],"done":true,"reply":"found it"}'])
    replies = []
    talk = Talk("open my mail")
    run = run_live(LocalBrain(ex, UiHooks(reply=replies.append), Settings(), http=http), talk)
    assert until(lambda: len(http.bodies) == 2)
    assert ("write", "mail") in be.calls and replies == []
    talk.finish("open my mail and find Ann")
    run.thread.join(3)
    assert ("write", "Ann") in be.calls and replies == ["found it"]


# ---- opening apps at once --------------------------------------------------------------------------
INSTALLED = {n: Path("/x") / n for n in ("Outlook", "Mail", "Google Chrome", "Spotify", "Notes")}


@pytest.mark.parametrize("said,app", [
    ("open my mail", "Outlook"), ("Can you open Spotify, please?", "Spotify"), ("open spotify", "Spotify"),
    ("open Chrome", "Google Chrome"), ("start the notes app", "Notes"), ("open mijn mail", "Outlook"),
    ("open my mail settings", ""), ("open the window", ""), ("close Spotify", ""), ("open agenda", ""),
])
def test_app_to_open(said, app):
    favorites = {"email": "Outlook", "calendar": "Google Calendar (in browser)"}
    assert apps.app_to_open(said, favorites, INSTALLED) == app


def test_only_installed_apps_are_opened(monkeypatch):
    ran = []
    monkeypatch.setattr(apps.sys, "platform", "darwin")
    monkeypatch.setattr(apps.subprocess, "run", lambda cmd, **k: ran.append(cmd) or NS(returncode=0))
    assert not apps.open_app("/bin/sh", INSTALLED) and ran == []
    assert apps.open_app("Spotify", INSTALLED) and ran == [["open", "-a", "/x/Spotify"]]
