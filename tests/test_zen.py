"""Zen mode: an invisible mouse jiggle that keeps the computer awake."""
import importlib
import threading
import time

import pytest

from opendive import executor
from opendive.zen import ZenMode, zen_command
from test_anticipate import until
from test_core import make_exec


# ---- what you say --------------------------------------------------------------------
@pytest.mark.parametrize("said,wanted", [
    ("Zen mode", True), ("zen mode on", True), ("Turn on zen mode, please.", True), ("turn zen mode on", True),
    ("go into zen mode", True), ("Keep my computer awake", True), ("zet zen modus aan", True),
    ("zen mode off", False), ("Turn off zen mode", False), ("stop zen mode", False), ("exit zen mode", False),
    ("zet zenmodus uit", False),
    ("what is zen mode", None), ("turn on zen mode and open my mail", None), ("play zen music", None),
    ("don't turn on zen mode", None), ("turn off dark mode", None),
])
def test_zen_command(said, wanted):
    assert zen_command(said) is wanted


# ---- the jiggle ----------------------------------------------------------------------
class FakeGui:
    """pyautogui: complains about a move that starts in a corner, unless FAILSAFE is off."""
    FAILSAFE = True

    def __init__(self, pos, grabbed_to=None):
        self.pos, self.moves, self.grabbed_to = pos, [], grabbed_to

    def position(self):
        return self.pos

    def moveTo(self, x, y):
        assert not self.FAILSAFE, "a mouse parked in a corner would count as an emergency stop"
        self.moves.append((x, y))
        self.pos = self.grabbed_to or (x, y)


def backend(gui):
    be = executor.InputBackend.__new__(executor.InputBackend)
    be.g = gui
    return be


@pytest.mark.parametrize("pos", [(0, 0), (500, 400), (1919, 1079), (-1920, 5)])
def test_nudge_really_moves_and_ends_where_it_was(monkeypatch, pos):
    monkeypatch.setattr(executor, "IS_WIN", False)
    g = FakeGui(pos)
    backend(g).nudge()
    assert len(g.moves) == 2 and g.moves[0] != pos and g.pos == pos
    assert g.moves[0][0] <= 1919            # a move off the edge would be no move at all
    assert g.FAILSAFE is True


def test_nudge_does_not_pull_the_mouse_back_from_the_user(monkeypatch):
    monkeypatch.setattr(executor, "IS_WIN", False)
    g = FakeGui((500, 400), grabbed_to=(540, 420))
    backend(g).nudge()
    assert g.pos == (540, 420) and len(g.moves) == 1


def test_nudge_on_windows_is_real_input(monkeypatch):
    # SetCursorPos, which pyautogui uses, doesn't count as activity there; mouse_event does
    import ctypes
    from types import SimpleNamespace as NS
    sent = []
    monkeypatch.setattr(ctypes, "windll", NS(user32=NS(mouse_event=lambda *a: sent.append(a))), raising=False)
    monkeypatch.setattr(executor, "IS_WIN", True)
    g = FakeGui((500, 400))
    backend(g).nudge()
    assert [s[:3] for s in sent] == [(1, -1, 0), (1, 1, 0)] and g.moves == []


# ---- together with tasks and the user ---------------------------------------------------
def jiggling():
    ex, be = make_exec()
    be.nudges = 0

    def nudge():
        be.nudges += 1
    be.nudge = nudge
    return ex, be


def test_jiggle_stays_out_of_an_action_but_not_out_of_a_wait():
    ex, be = jiggling()
    inside, go = threading.Event(), threading.Event()
    be.write = lambda t, i: (inside.set(), go.wait(5))
    t = threading.Thread(target=ex.run, args=("type", {"text": "hi"}))
    t.start()
    assert inside.wait(5)
    ex.jiggle()
    assert be.nudges == 0
    go.set()
    t.join(5)
    ex.jiggle()
    assert be.nudges == 1
    t = threading.Thread(target=ex.run, args=("wait", {"duration": 0.5}))   # up to 5 minutes in real life
    t.start()
    ex.jiggle()
    assert be.nudges == 2 and t.is_alive()
    t.join(5)


def test_jiggle_leaves_a_moving_mouse_alone():
    ex, be = jiggling()
    spots = iter([(10, 10), (30, 10)])
    be.position = lambda: next(spots)
    ex.jiggle()
    assert be.nudges == 0


# ---- on, off, trouble --------------------------------------------------------------------
def test_jiggles_until_switched_off():
    n = []
    z = ZenMode(lambda: n.append(1), interval=0.01)
    z.start()
    z.start()                                  # twice is still once
    assert until(lambda: len(n) >= 3) and z.on
    z.stop()
    time.sleep(0.05)
    seen = len(n)
    time.sleep(0.05)
    assert len(n) == seen and not z.on


def test_gives_up_at_once_when_it_never_worked():
    # e.g. "allow remote interaction" declined on Wayland: don't ask again every half minute
    tries, trouble = [], []

    def no():
        tries.append(1)
        raise RuntimeError("declined")
    z = ZenMode(no, on_trouble=trouble.append, interval=0.01)
    z.start()
    assert until(lambda: trouble)
    time.sleep(0.05)
    assert len(tries) == 1 and trouble == ["declined"] and not z.on


def test_survives_a_hiccup():
    n, trouble = [], []

    def jiggle():
        n.append(1)
        if len(n) in (2, 3):
            raise RuntimeError("locked")
    z = ZenMode(jiggle, on_trouble=trouble.append, interval=0.01)
    z.start()
    assert until(lambda: len(n) >= 6) and not trouble
    z.stop()


def test_quicker_than_the_shortest_sleep_timer():
    assert importlib.import_module("opendive.zen").INTERVAL <= 45      # the shortest one is a minute
