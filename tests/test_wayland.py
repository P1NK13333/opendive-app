"""Wayland backend against a fake desktop portal on a private D-Bus."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import textwrap
import time

import pytest

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not shutil.which("dbus-daemon"),
    reason="needs Linux with dbus-daemon")

jeepney = pytest.importorskip("jeepney")

FAKE_GST = textwrap.dedent('''\
    #!/usr/bin/env python3
    # stands in for gst-launch-1.0: writes a JPEG frame a few times a second
    import sys, time
    from PIL import Image
    loc = [a.split("=", 1)[1] for a in sys.argv if a.startswith("location=")][0]
    i = 0
    while True:
        Image.new("RGB", (3840, 2160), (i * 40 % 255, 80, 160)).save(loc % i, quality=80)
        i += 1
        time.sleep(0.2)
''')


@pytest.fixture()
def bus(tmp_path, monkeypatch):
    p = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"],
                         stdout=subprocess.PIPE, text=True)
    addr = p.stdout.readline().strip()
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", addr)
    gst = tmp_path / "bin" / "gst-launch-1.0"
    gst.parent.mkdir()
    gst.write_text(FAKE_GST.replace("/usr/bin/env python3", sys.executable))
    gst.chmod(0o755)
    monkeypatch.setenv("PATH", f"{gst.parent}:{os.environ['PATH']}")
    yield addr
    p.terminate()
    p.wait(3)


def _session(tokens):
    from opendive import wayland
    return wayland.RemoteSession(lambda: tokens.get("t", ""), lambda t: tokens.__setitem__("t", t))


def test_remote_desktop_flow(bus):
    from fake_portal import FakePortal
    from opendive import wayland
    portal = FakePortal(size=(1920, 1080), node=77)
    try:
        assert wayland.available()
        tokens = {}
        s = _session(tokens)
        cap = wayland.WaylandCapturer(1280, session=s)
        frame = cap.capture()
        assert frame.full.size == (3840, 2160)          # physical pixels from the stream
        assert frame.logical_size == (1920, 1080)       # pointer space from the portal
        assert max(frame.image.size) <= 1280
        assert tokens["t"] == "tok-123"                 # remembered for next launch
        names = [c[1] for c in portal.calls if c[1] != "Get"]
        assert names[:5] == ["CreateSession", "SelectDevices", "SelectSources", "Start", "OpenPipeWireRemote"]
        sel = [c for c in portal.calls if c[1] == "SelectDevices"][0][2][1]
        assert sel["types"][1] == 3 and sel["persist_mode"][1] == 2

        inp = wayland.WaylandInput(s)
        portal.calls.clear()
        inp.click(100, 200)
        inp.hotkey(["ctrl", "a"])
        inp.write("Hé€\n", 0)
        inp.scroll(0, 3)
        time.sleep(0.2)
        notes = [(c[1], list(c[2][2:])) for c in portal.calls if c[1].startswith("Notify")]
        assert notes[0] == ("NotifyPointerMotionAbsolute", [77, 100.0, 200.0])
        assert notes[1] == ("NotifyPointerButton", [0x110, 1])
        assert notes[2] == ("NotifyPointerButton", [0x110, 0])
        keys = [n[1] for n in notes if n[0] == "NotifyKeyboardKeysym"]
        assert keys[:4] == [[0xFFE3, 1], [ord("a"), 1], [ord("a"), 0], [0xFFE3, 0]]
        typed = [k[0] for k in keys[4:] if k[1] == 1]
        assert typed == [ord("H"), 0xE9, 0x010020AC, 0xFF0D]
        assert ("NotifyPointerAxisDiscrete", [0, -3]) in notes   # pyautogui "up" -> portal negative
        assert inp.position() == (100, 200)

        # zen mode's jiggle is relative: we don't know where the user's pointer is, so never place it
        portal.calls.clear()
        inp.nudge()
        time.sleep(0.2)
        notes = [(c[1], list(c[2][2:])) for c in portal.calls if c[1].startswith("Notify")]
        assert notes == [("NotifyPointerMotion", [-1.0, 0.0]), ("NotifyPointerMotion", [1.0, 0.0])]
        assert inp.position() == (100, 200)

        # second launch passes the stored token, so the desktop doesn't ask again
        s.close()
        s2 = _session(tokens)
        s2.ensure()
        assert portal.restore_tokens_seen[-1] == "tok-123"
        s2.close()
    finally:
        portal.stop()


def test_declined_sharing_is_reported(bus):
    from fake_portal import FakePortal
    from opendive import wayland
    portal = FakePortal(decline=True)
    try:
        s = _session({})
        with pytest.raises(wayland.PortalError, match="wasn't allowed"):
            s.ensure()
    finally:
        portal.stop()


def test_global_shortcuts(bus):
    from fake_portal import FakePortal
    from opendive import wayland
    portal = FakePortal()
    try:
        hits = []
        keys = wayland.WaylandShortcuts("<ctrl>+<alt>+<space>", lambda: hits.append("summon"), lambda: hits.append("stop"))
        keys.start()
        bind = [c for c in portal.calls if c[1] == "BindShortcuts"][0][2]
        session, shortcuts = bind[0], bind[1]
        assert shortcuts[0][0] == "summon" and shortcuts[0][1]["preferred_trigger"][1] == "CTRL+ALT+space"
        time.sleep(0.3)
        portal.activate("summon", session)
        portal.activate("stop", session)
        portal.activate("summon", "/some/other/session")
        deadline = time.time() + 3
        while len(hits) < 2 and time.time() < deadline:
            time.sleep(0.05)
        time.sleep(0.2)
        assert hits == ["summon", "stop"]
        keys.stop()
    finally:
        portal.stop()


def test_keysym_mapping():
    from opendive import wayland
    assert wayland.keysym("enter") == 0xFF0D
    assert wayland.keysym("f1") == 0xFFBE and wayland.keysym("f12") == 0xFFC9
    assert wayland.keysym("win") == 0xFFEB
    assert wayland.keysym("A") == ord("A")
    assert wayland.shortcut_trigger("<cmd>+<shift>+o") == "LOGO+SHIFT+o"
