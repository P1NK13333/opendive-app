import numpy as np
import pytest

from opendive import executor as ex_mod
from opendive.brains.base import UiHooks
from opendive.brains.claude_brain import ClaudeBrain, _Turn
from opendive.brains.local_brain import LocalBrain
from opendive.config import Settings
from opendive.drawing import DrawingError, parse_path, plan
from opendive.executor import ActionError, Cancelled, InputBackend

from test_core import FakeAnthropic, FakeHttp, NS, make_exec, resp, tool_use

BOX = (100, 100, 700, 500)      # 600x400, so a 0-1000 picture is 400x400 centered at (400, 300)
CIRCLE = "<svg><circle cx='500' cy='500' r='400'/></svg>"


def pts(p):
    return np.vstack(p.strokes)


# ---- svg -> strokes -----------------------------------------------------------------
def test_circle_stays_round_and_closed_in_a_wide_canvas():
    p = plan(CIRCLE, BOX)
    assert len(p.strokes) == 1
    s = p.strokes[0]
    assert tuple(s[0]) == tuple(s[-1])
    r = np.hypot(s[:, 0] - 400, s[:, 1] - 300)
    assert abs(r - 160).max() <= 1
    assert 20 < len(s) < 150        # smooth, but not a mouse event per pixel


def test_every_curve_command_ends_where_it_should():
    d = "M10 10 h10 v10 H5 V5 c1 2 3 4 5 6 s1 1 2 2 q1 1 2 0 t2 0 a5 5 0 0110 10 l1 1 z"
    (points, closed), = parse_path(d)
    assert closed and points[0] == points[-1] == [10, 10]
    assert points[-2] == pytest.approx([27, 24])


def test_filled_shape_hides_what_is_behind_it():
    line = "<line x1='0' y1='500' x2='1000' y2='500'/>"
    box = "<rect x='400' y='400' width='200' height='200' fill='{}'/>"
    assert len(plan(line + box.format("none"), BOX).strokes) == 2
    p = plan(line + box.format("white"), BOX)
    assert len(p.strokes) == 3                       # line left, line right, outline
    for s in p.strokes[:2]:
        assert not ((s[:, 0] > 362) & (s[:, 0] < 438)).any()


def test_darker_fill_gives_denser_hatching_inside_the_shape():
    rect = "<rect x='200' y='200' width='600' height='600' stroke='none' shade='{}'/>"
    light, dark = plan(rect.format(0.2), BOX), plan(rect.format(0.8), BOX)
    assert len(dark.strokes) > 2 * len(light.strokes)
    xy = pts(dark)
    assert xy[:, 0].min() >= 279 and xy[:, 0].max() <= 521


def test_sketch_is_doubled_wobbly_close_and_repeatable():
    p = plan(CIRCLE, BOX, "sketch")
    assert len(p.strokes) == 2
    r = np.hypot(pts(p)[:, 0] - 400, pts(p)[:, 1] - 300)
    assert 1 < abs(r - 160).max() < 8
    again = plan(CIRCLE, BOX, "sketch")
    assert all((a == b).all() for a, b in zip(p.strokes, again.strokes))


def test_nothing_leaves_the_canvas():
    p = plan("<svg><circle cx='0' cy='0' r='900'/><circle cx='1900' cy='500' r='300'/></svg>", BOX, "sketch")
    assert p.clipped
    xy = pts(p)
    assert (xy >= [100, 100]).all() and (xy <= [700, 500]).all()


def test_clock_numbers_viewbox_and_transforms():
    p = plan("<text x='500' y='500' font-size='100' text-anchor='middle'>12</text>", BOX)
    assert abs(pts(p)[:, 0].mean() - 400) < 12
    p = plan("<svg viewBox='0 0 600 400'><g transform='translate(100 50)'><path d='M0 0L10 0'/></g></svg>", BOX)
    assert p.strokes[0].tolist() == [[200, 150], [210, 150]]


@pytest.mark.parametrize("svg", [
    "", "<svg><circle", "<svg></svg>", "<path d='M0 0 L5'/>",
    "<!DOCTYPE x [<!ENTITY a 'b'>]><svg/>",
    "<rect width='1e9' height='1e9' fill='black'/>",
    "<line x2='1e300' y2='1e300'/>",
])
def test_bad_drawings_are_explained(svg):
    with pytest.raises(DrawingError):
        plan(svg, BOX)


# ---- executor ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(ex_mod, "DRAW_INTERVAL", {"fast": 0, "balanced": 0, "deliberate": 0})
    monkeypatch.setattr(ex_mod, "DRAW_DWELL", 0)


def draw(ex, svg=CIRCLE, canvas=(200, 200, 1000, 700), **kw):
    return ex.run("draw", {"canvas": list(canvas), "svg": svg, "style": "clean", **kw})


def test_draw_holds_the_button_for_each_stroke():
    ex, be = make_exec()
    res = draw(ex, "<path d='M0 0L500 500M900 0L900 900'/>")
    kinds = [c[0] for c in be.calls]
    assert kinds.count("down") == kinds.count("up") == 2
    assert kinds[0] == "move" and kinds[1] == "down" and kinds[-1] == "up"
    assert "2 strokes" in res.text


def test_drag_uses_the_drag_event_when_there_is_one():
    ex, be = make_exec()
    be.drag = lambda x, y, d: be.calls.append(("drag", x, y))
    ex.run("left_click_drag", {"start_coordinate": [100, 100], "coordinate": [200, 200]})
    draw(ex)
    down = False
    for c in be.calls:
        down = c[0] == "down" or (down and c[0] != "up")
        assert not (down and c[0] == "move")


def test_stop_in_the_middle_lifts_the_pen():
    ex, be = make_exec()
    be.drag = lambda x, y, d: ex.stop_event.set()
    with pytest.raises(Cancelled):
        draw(ex)
    assert be.calls[-1] == ("up",)


def test_taking_the_mouse_lifts_the_pen_then_carries_on():
    ex, be = make_exec()
    ex.pause_when_user_moves = True
    drawn, statuses = [], []
    ex.on_status = statuses.append

    def drag(x, y, d):
        drawn.append((x, y))
        be.pos = (5, 5) if len(drawn) == 10 else (x, y)      # the person grabs the mouse once
    be.drag = drag
    draw(ex)
    kinds = [c[0] for c in be.calls]
    assert kinds.count("down") == kinds.count("up") == 2
    assert any(s.startswith("Paused") for s in statuses)
    assert be.calls[2] == ("up",) and be.calls[3][1:] == drawn[9]   # resumes where it left off


def test_bad_canvas_and_endless_drawings_are_refused():
    ex, be = make_exec()
    for canvas in ([1, 2], [100, 100, 105, 105]):
        with pytest.raises(ActionError):
            draw(ex, canvas=canvas)
    assert not be.calls


def test_mouse_up_works_in_an_emergency_stop_corner():
    be = InputBackend.__new__(InputBackend)
    seen = []
    be.g = NS(FAILSAFE=True, mouseUp=lambda: seen.append(be.g.FAILSAFE))
    be.mouse_up()
    assert seen == [False] and be.g.FAILSAFE is True


# ---- brains --------------------------------------------------------------------------------
def test_claude_draws():
    ex, be = make_exec()
    client = FakeAnthropic([
        resp([tool_use("d", "draw", {"canvas": [200, 200, 1000, 700], "svg": CIRCLE, "style": "sketch"}, toolset=None)]),
        resp([NS(type="text", text="Done")], stop="end_turn"),
    ])
    ClaudeBrain(ex, UiHooks(), Settings(), client=client).run("sketch a circle")
    assert "draw" in [t.get("name") for t in client.requests[0]["tools"]]
    assert "Drew 2 strokes" in client.requests[1]["messages"][-1]["content"][0]["content"][0]["text"]
    assert ("down",) in be.calls


def test_guide_only_cannot_draw():
    ex, be = make_exec()
    brain = ClaudeBrain(ex, UiHooks(), Settings(guide_only=True), client=FakeAnthropic([]))
    assert "draw" not in [t.get("name") for t in brain._tools()]
    assert _Turn(brain)._do(tool_use("d", "draw", {"svg": CIRCLE}, toolset=None))["is_error"]
    local = LocalBrain(ex, UiHooks(), Settings(guide_only=True), http=FakeHttp([]))
    assert "refused" in local._do("draw", {"svg": CIRCLE}, ex.screenshot())
    assert not be.calls


def test_local_model_draws_with_normalized_canvas_and_raw_line_breaks():
    ex, be = make_exec()
    http = FakeHttp([
        '{"actions":[{"action":"draw","canvas":[250,250,750,750],"style":"clean","svg":"<svg>\n'
        "<circle cx='500' cy='500' r='400'/>\n</svg>\"}],\"done\":true,\"reply\":\"Done\"}",
    ])
    replies = []
    LocalBrain(ex, UiHooks(reply=replies.append), Settings(), http=http).run("draw a circle")
    xy = np.array([c[1:] for c in be.calls if c[0] == "move"])
    r = np.hypot(xy[:, 0] - 720, xy[:, 1] - 450)      # centre of the 1440x900 screen
    assert abs(r - 180).max() <= 1.5
    assert replies == ["Done"]
    assert "DRAW_DOC" not in http.bodies[0]["messages"][0]["content"]
