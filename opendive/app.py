"""Wires everything together: hotkey -> listen -> transcribe -> brain -> executor -> overlay."""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
import traceback

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QAction, QIcon, QPixmap, QPainter, QColor
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .brains.base import UiHooks
from .config import Settings, connection_help
from .executor import Cancelled, Executor
from .platform_utils import exclude_from_capture, mac_permissions, screen_scale_for_qt
from .screen import ScreenCapturer
from .spending import Spending
from .ui import NumberLabels, Overlay, Pointer, SettingsDialog
from .windows import privacy
from .zen import zen_command

FOLLOW_UP = 15.0     # s in which "a bit more" is about the last everyday command


class Bridge(QObject):
    """Signals are the thread-safe way to reach the GUI from worker threads."""
    status = Signal(str)
    progress = Signal(str)
    reply = Signal(str)
    point = Signal(int, int, str)
    ask = Signal(str)
    usage = Signal(str)
    level = Signal(float)
    listening = Signal(bool)
    working = Signal(bool)
    hotkey = Signal()
    stop = Signal()
    auto_stop = Signal()
    transcript = Signal(str)
    remote_answer = Signal(bool)
    overheard = Signal(str, str, str, object)   # kind, instruction, raw text, Utterance or None
    spoken = Signal(str, object)        # push-to-talk text, Utterance or None
    numbers = Signal(object)            # controls to put a number on; empty = hide them
    checked = Signal(object)            # results of "Check my computer"
    live = Signal(object, str)          # Utterance, first clear part: start on it while they talk
    guess = Signal(str, str)            # words so far, how they will probably go on
    task_done = Signal(str)             # outcome
    new_chat = Signal()
    zen_trouble = Signal(str)


def _tray_icon() -> QIcon:
    from .resources import resource
    for p in (resource("opendive", "tray.png"), resource("tray.png")):
        if p.exists():
            return QIcon(str(p))
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(91, 124, 250))
    p.setPen(Qt.NoPen)
    p.drawEllipse(8, 8, 48, 48)
    p.setBrush(QColor(255, 255, 255))
    p.drawEllipse(26, 18, 12, 12)
    p.drawRoundedRect(29, 30, 6, 18, 3, 3)
    p.end()
    return QIcon(pm)


def _wayland_available() -> bool:
    try:
        from .wayland import available
        return available()
    except Exception:
        return False


class Controller:
    def __init__(self, app: QApplication):
        self.app = app
        self.s = Settings.load()
        self.s.save()  # persists generated values such as the remote token
        self.bridge = Bridge()
        self.overlay = Overlay()
        self.pointer = Pointer()
        self.number_labels = NumberLabels()
        from .config import config_dir
        self.spending = Spending(config_dir() / "spending.json")
        self._last_instant = None    # (everyday command, when), for "a bit more"
        self.keys_problem = ""
        self._apply_privacy()
        from .platform_utils import linux_wayland_session
        self.wayland = linux_wayland_session() and _wayland_available()
        backend = None
        if self.wayland:
            from .wayland import WaylandCapturer, WaylandInput
            self.capturer = WaylandCapturer(self.s.screenshot_max_edge)
            backend = WaylandInput()
        else:
            self.capturer = ScreenCapturer(self.s.screenshot_max_edge)
        self.executor = Executor(
            self.capturer, backend=backend, speed=self.s.action_speed, pause_when_user_moves=self.s.pause_when_user_moves,
            on_status=self.bridge.status.emit,
        )
        from .elements import Controls
        self.controls = Controls(self.executor, self._ask_blocking, self.bridge.point.emit, self.bridge.numbers.emit)
        from .zen import ZenMode
        self.zen = ZenMode(self.executor.jiggle, on_trouble=self.bridge.zen_trouble.emit)
        self.brains: dict = {}
        self.worker: threading.Thread | None = None
        self.listening = False
        self._answer_event = threading.Event()
        self._answer = False
        self.state = {"status": "Ready", "message": "", "question": "", "working": False}
        self.remote = None

        from .voice import Recorder, Speaker, Transcriber
        from .intent import IntentGate
        from .voice import ContinuousListener
        self.recorder = Recorder(on_level=self.bridge.level.emit, on_auto_stop=self.bridge.auto_stop.emit)
        self.transcriber = Transcriber(self.s.whisper_model, self.s.language)
        self.listener = ContinuousListener(self._on_utterance, on_level=self._ambient_level)
        self.speaker = Speaker(on_speaking=lambda on: self.listener.muted.set() if on else self._unmute())
        from .learning import Memory
        self.memory = Memory()
        self.gate = IntentGate(self.s, memory=self.memory, spending=self.spending)
        self.gate.follow_up = self._is_follow_up
        from .anticipate import Anticipator
        self._brain_lock = threading.Lock()
        self._guess_shown = False
        self.anticipator = Anticipator(
            lambda audio: self.transcriber.transcribe(audio), self.gate, self.memory,
            prepare=self._prepare, working=self.busy, on_guess=self.bridge.guess.emit,
            shared_model=lambda: self.s.resolved_backend() == "local" and self.s.intent_backend == "local",
            on_stop=self.bridge.stop.emit,
            opens_app=lambda request: bool(self._app_for(request) or self._certain(request)),
            exact=lambda request: self._instant(request) is not None,
            draft=lambda audio: self.transcriber.transcribe(audio, draft=True))
        self.live_utt = None         # the sentence the running task is following
        self._apps: dict = {}        # installed apps, for opening them at once
        threading.Thread(target=self._find_apps, daemon=True).start()
        self._warm_brain()
        self._apply_anticipation()
        self.ambient_on = False
        self.episode: dict | None = None      # the task in progress, for learning
        self.last_trigger: dict | None = None  # last command that came from overheard speech
        self.ignored: list = []                # recent speech the filter ignored: (text, time)

        self._connect()
        self.overlay.set_mode(self.s.input_mode)
        self._setup_tray()

        if self.wayland:
            from .wayland import WaylandShortcuts
            self.keys = WaylandShortcuts(self.s.hotkey, self.bridge.hotkey.emit, self.bridge.stop.emit)
        else:
            from .hotkeys import GlobalKeys
            self.keys = GlobalKeys(self.s.hotkey, self.bridge.hotkey.emit, self.bridge.stop.emit)
        if self.wayland:
            # the desktop shows its own prompts for these; don't block startup on them
            threading.Thread(target=self._wayland_setup, daemon=True).start()
        else:
            try:
                self.keys.start()
            except Exception as e:
                self.keys_problem = str(e)
                self.overlay.set_message(f"Couldn't register the hotkey ({e}). Use the tray icon instead.")

        if sys.platform == "darwin":
            perms = mac_permissions(prompt=True)
            missing = [k.replace("_", " ") for k, v in perms.items() if not v]
            if missing:
                self.overlay.set_message(
                    "macOS needs permission for: " + ", ".join(missing)
                    + ". Allow it in System Settings > Privacy & Security, then restart OpenDive.")
        self.transcriber.warm_up()
        if self.s.zen_mode and not self.wayland:
            self.zen.start()
        if self.s.always_listen:
            self.set_always_listen(True)
        if self.s.remote_enabled:
            try:
                self.start_remote()
            except OSError as e:
                self.overlay.set_message(f"iPad remote couldn't start: {e}")
        self.overlay.summon()
        self.overlay.set_status(f"Ready \u2014 press {self._pretty_hotkey()}")
        if not self.s.first_run_done:
            from PySide6.QtCore import QTimer
            QTimer.singleShot(300, self.first_run)
        from .platform_utils import WAYLAND_NOTE
        if linux_wayland_session() and not self.wayland:
            logging.getLogger("opendive").warning("Wayland session without the remote-desktop portal")
            self.overlay.set_message(WAYLAND_NOTE)
        if self.s.hide_overlay_from_capture:
            exclude_from_capture(int(self.overlay.winId()))
            exclude_from_capture(int(self.pointer.winId()))
            exclude_from_capture(int(self.number_labels.winId()))

    def _wayland_setup(self):
        """Ask the desktop, once, to allow screen sharing + remote control and the hotkey."""
        from .wayland import shared_session
        try:
            shared_session().ensure()
            if self.s.zen_mode:
                self.zen.start()        # only now, so it can't bring up the same question twice
        except Exception as e:
            logging.getLogger("opendive").warning("Wayland remote desktop: %s", e)
            self.bridge.status.emit(f"Screen sharing isn't allowed yet ({e}). It will ask again on your next task.")
        try:
            self.keys.start()
        except Exception as e:
            self.keys_problem = str(e)
            logging.getLogger("opendive").warning("Wayland shortcuts: %s", e)
            self.bridge.status.emit("Hotkey unavailable on this desktop; say \"OpenDive\" or click the tray icon.")

    def _pretty_hotkey(self) -> str:
        return (self.s.hotkey.replace("<", "").replace(">", "").replace("alt", "Option" if sys.platform == "darwin" else "Alt")
                .replace("ctrl", "Ctrl").replace("cmd", "Cmd").replace("space", "Space").replace("shift", "Shift"))

    # ---- wiring -------------------------------------------------------------
    def _connect(self):
        b, o = self.bridge, self.overlay
        b.status.connect(o.set_status)
        b.progress.connect(o.set_message)
        b.status.connect(lambda t: self.state.update(status=t))
        b.progress.connect(lambda t: self.state.update(message=t))
        b.reply.connect(lambda t: self.state.update(message=t))
        b.ask.connect(lambda q: self.state.update(question=q))
        b.working.connect(lambda w: self.state.update(working=w))
        b.remote_answer.connect(self._remote_answer)
        b.new_chat.connect(self.new_chat)
        b.zen_trouble.connect(self._on_zen_trouble)
        b.overheard.connect(self._handle_overheard)
        b.reply.connect(self.gate.note_assistant)
        o.listen_toggled.connect(self.set_always_listen)
        o.feedback.connect(self.on_feedback)
        b.task_done.connect(self._on_task_done)
        b.reply.connect(self._on_reply)
        b.point.connect(lambda x, y, label: self.pointer.show_at(x, y, label, screen_scale_for_qt()))
        b.numbers.connect(lambda found: self.number_labels.show_for(found, screen_scale_for_qt()))
        b.ask.connect(o.ask)
        b.usage.connect(o.usage.setText)
        b.level.connect(o.level.set_level)
        b.listening.connect(o.set_listening)
        b.working.connect(o.set_working)
        b.hotkey.connect(self.on_hotkey)
        b.stop.connect(self.stop)
        b.auto_stop.connect(self._finish_listening)
        b.transcript.connect(self.submit)
        b.spoken.connect(lambda text, utt: self.submit(text, utt=utt))
        b.guess.connect(self._show_guess)
        b.live.connect(self._start_live)
        o.submitted.connect(self.submit)
        o.stop_clicked.connect(self.stop)
        o.mode_toggled.connect(self.toggle_mode)
        o.settings_clicked.connect(self.open_settings)
        o.new_chat_clicked.connect(self.new_chat)
        o.mic_clicked.connect(self.toggle_listening)
        o.answered.connect(self._on_answer)

    def _setup_tray(self):
        self.tray = QSystemTrayIcon(_tray_icon(), self.app)
        menu = QMenu()
        for label, fn in (("Show", self.overlay.summon), ("Settings\u2026", self.open_settings),
                          ("About OpenDive", self.open_about),
                          ("iPad / phone remote\u2026", self.open_remote),
                          ("Favorite apps\u2026", self.open_favorites),
                          ("What I've learned\u2026", self.open_learned),
                          ("Let it see one app only\u2026", self.choose_app),
                          ("Check my computer\u2026", self.open_checkup),
                          ("New conversation", self.new_chat), ("Quit", self.app.quit)):
            act = QAction(label, menu)
            act.triggered.connect(fn)
            menu.addAction(act)
        self.zen_action = QAction("Zen mode (keep awake)", menu)
        self.zen_action.setCheckable(True)
        self.zen_action.triggered.connect(self.set_zen)
        menu.insertAction(menu.actions()[1], self.zen_action)
        self.tray.setContextMenu(menu)
        self._show_zen()
        self.tray.show()
        self._tray_menu = menu

    # ---- zen mode -------------------------------------------------------------
    def set_zen(self, on: bool):
        self.s.zen_mode = on
        self.s.save()
        self.zen.start() if on else self.zen.stop()
        self._show_zen()
        if not self.busy():
            self.overlay.set_status("Zen mode on \u2014 your computer stays awake" if on else "Zen mode off")

    def _show_zen(self):
        self.zen_action.setChecked(self.s.zen_mode)
        self._show_tooltip()

    def _show_tooltip(self):
        self.tray.setToolTip(" \u2014 ".join(
            ["OpenDive"] + (["zen mode on"] if self.s.zen_mode else [])
            + ([f"sees {privacy.only} only"] if privacy.only else [])))

    def _on_zen_trouble(self, why: str):
        self.set_zen(False)
        self.overlay.set_message(f"Zen mode is off, because it can't move the mouse ({why}).")

    # ---- brains -------------------------------------------------------------
    def hooks(self) -> UiHooks:
        return UiHooks(
            status=self.bridge.status.emit,
            progress=self.bridge.progress.emit,
            reply=self.bridge.reply.emit,
            point=self.bridge.point.emit,
            ask=self._ask_blocking,
            usage=self.bridge.usage.emit,
        )

    def _apply_anticipation(self):
        a = self.anticipator if self.s.anticipate else None
        self.recorder.anticipator = a
        self.listener.anticipator = a
        self.anticipator.on_live = self.bridge.live.emit if self.s.live else None

    def _find_apps(self):
        from .apps import installed_app_paths
        self._apps = installed_app_paths()

    def _warm_brain(self):
        """Load the model or open the connection before the first request needs it."""
        def work():
            try:
                self.brain().warm()
            except Exception as e:      # not set up yet, or offline: the request itself will say so
                logging.getLogger("opendive").info("warm-up: %s", type(e).__name__)
        threading.Thread(target=work, daemon=True).start()

    def _prepare(self, request: str):
        """Ask the brain for its first step ahead of time. Called while the user is still talking."""
        if self.busy() or self._certain(request) or zen_command(request) is not None:
            return None
        return self.brain().prepare(request, self.memory.relevant_lessons(request, count=False))

    def _show_guess(self, said: str, rest: str):
        if self.busy():
            if self.live_utt is not None and not self.live_utt.closed:
                self.overlay.set_message(f"\u201c{said}\u2026\u201d")
            return
        self._guess_shown = True
        self.overlay.set_status("Getting ready\u2026" if rest else "Listening\u2026")
        self.overlay.set_message(f"\u201c{said}\u201d" + (f"  \u2192  {rest}?" if rest else ""))

    def _overlay_area(self):
        """Where our own bar is, as fractions of the screen, with room for it to grow."""
        scr = self.app.primaryScreen().geometry()
        g = self.overlay.geometry()
        x, y = g.left() - scr.left(), g.top() - scr.top()
        return ((x - 8) / scr.width(), (y - 8) / scr.height(),
                (x + g.width() + 8) / scr.width(), (y + max(g.height(), 260) + 8) / scr.height())

    def brain(self):
        with self._brain_lock:   # also reached from the thread that prepares ahead
            return self._brain()

    def _brain(self):
        kind = self.s.resolved_backend()
        if kind not in self.brains:
            if kind == "claude":
                from .brains.claude_brain import ClaudeBrain
                self.brains[kind] = ClaudeBrain(self.executor, self.hooks(), self.s, spending=self.spending)
            else:
                from .brains.local_brain import LocalBrain
                self.brains[kind] = LocalBrain(self.executor, self.hooks(), self.s)
        return self.brains[kind]

    def _ask_blocking(self, question: str) -> bool:
        self._answer_event.clear()
        self.bridge.ask.emit(question)
        if self.s.speak_replies:
            self.speaker.say(question)
        while not self._answer_event.wait(0.1):
            if self.executor.stop_event.is_set():
                return False
        return self._answer

    def _on_answer(self, ok: bool):
        self._answer = ok
        self.state["question"] = ""
        self._answer_event.set()

    def _remote_answer(self, ok: bool):
        if self.overlay.confirm_row.isVisible():
            self.overlay._answer(ok)   # hides the row and emits answered -> _on_answer

    # ---- iPad / phone remote --------------------------------------------------
    def start_remote(self):
        from .remote import RemoteServer
        if self.remote:
            return
        self.remote = RemoteServer(
            self.s.remote_token, self.s.remote_port,
            get_state=lambda: dict(self.state),
            on_say=self.bridge.transcript.emit,
            on_stop=self.bridge.stop.emit,
            on_new=self.bridge.new_chat.emit,
            on_answer=self.bridge.remote_answer.emit,
            on_click=self._remote_click,
            grab_jpeg=self._remote_jpeg,
        )
        self.remote.start()

    def stop_remote(self):
        if self.remote:
            self.remote.stop()
            self.remote = None

    def _remote_jpeg(self) -> bytes:
        import base64
        from .screen import ScreenCapturer, to_jpeg_b64
        if self.wayland:
            from .wayland import WaylandCapturer
            frame = WaylandCapturer(1100).capture()
        else:
            frame = ScreenCapturer(1100).capture()
        self._remote_frame = frame
        return base64.b64decode(to_jpeg_b64(frame.image, quality=60))

    def _remote_click(self, fx: float, fy: float):
        frame = getattr(self, "_remote_frame", None)
        if frame is None:
            return
        w, h = frame.logical_size
        x, y = min(max(int(fx * w), 2), w - 3), min(max(int(fy * h), 2), h - 3)
        try:
            self.executor.backend.move(x, y, 0)
            self.executor.backend.click(None, None)
        except Exception:
            pass

    def open_remote(self):
        from PySide6.QtWidgets import QCheckBox, QDialog, QLabel, QVBoxLayout
        dlg = QDialog()
        dlg.setWindowTitle("iPad / phone remote")
        dlg.setWindowFlag(Qt.WindowStaysOnTopHint)
        lay = QVBoxLayout(dlg)
        enable = QCheckBox("Let my iPad or phone on this Wi-Fi control this computer")
        enable.setChecked(self.remote is not None)
        info = QLabel()
        info.setWordWrap(True)
        info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        qr = QLabel()
        qr.setAlignment(Qt.AlignCenter)

        def refresh():
            if self.remote:
                from .remote import qr_png
                pm = QPixmap()
                pm.loadFromData(qr_png(self.remote.url))
                qr.setPixmap(pm)
                qr.show()
                info.setText("Scan with the iPad camera, or open this in Safari, then Share \u2192 Add to Home Screen:\n\n"
                             + self.remote.url + "\n\nThe link contains a secret. Anyone with it on your network "
                             "can control this computer, so don't share it.")
            else:
                qr.hide()
                info.setText("Off. Turn it on to use OpenDive from Safari on an iPad or phone on the same network.")
            dlg.adjustSize()

        def toggled(on):
            self.s.remote_enabled = bool(on)
            self.s.save()
            try:
                self.start_remote() if on else self.stop_remote()
            except OSError as e:
                info.setText(f"Couldn't start on port {self.s.remote_port}: {e}")
                return
            refresh()

        enable.toggled.connect(toggled)
        lay.addWidget(enable)
        lay.addWidget(qr)
        lay.addWidget(info)
        refresh()
        dlg.exec()

    # ---- actions --------------------------------------------------------------
    def busy(self) -> bool:
        return self.worker is not None and self.worker.is_alive()

    def on_hotkey(self):
        if not self.overlay.isVisible():
            self.overlay.summon()
            if self.overlay.mode == "voice":
                self.start_listening()
            return
        if self.listening:
            self._finish_listening()
        elif self.overlay.mode == "voice":
            self.start_listening()
        elif not self.busy():
            self.overlay.hide()
        else:
            self.overlay.summon()

    def toggle_listening(self):
        if self.listening:
            self._finish_listening()
        else:
            self.start_listening()

    def start_listening(self):
        if self.listening:
            return
        self.speaker.stop()
        self.listener.muted.set()   # push-to-talk takes over the mic
        self.recorder.may_end_early = self.ambient_on   # it catches the rest if we end too soon
        try:
            self.recorder.start()
        except Exception as e:
            self.overlay.set_message(f"Microphone unavailable ({e}). Switched to typing.")
            self.overlay.set_mode("typing")
            return
        self.listening = True
        self._warm_brain()
        self.bridge.listening.emit(True)
        self.overlay.set_status("Listening\u2026" if not self.busy() else "Listening \u2014 I'll adjust as I go")

    def _finish_listening(self):
        if not self.listening:
            return
        self.listening = False
        audio = self.recorder.stop()
        live, self.recorder.live = self.recorder.live, None
        utt = live.end() if live else None
        if self.recorder.ended_early:
            self.listener.expect_continuation()
        self._unmute()
        self.bridge.listening.emit(False)
        self.overlay.set_status("Transcribing")

        def work():
            try:
                text = self.anticipator.finish(utt, audio) if utt else self.transcriber.transcribe(audio)
            except Exception as e:
                self.anticipator.cancel(utt)
                self.bridge.status.emit("Speech recognition failed")
                self.bridge.progress.emit(str(e))
                return
            if text:
                self.bridge.spoken.emit(text, utt)
            else:
                self.anticipator.cancel(utt)
                self.bridge.status.emit("Didn't catch that")
        threading.Thread(target=work, daemon=True).start()

    def submit(self, text: str, via: str = "direct", raw: str = "", utt=None, live: bool = False):
        from .learning import similarity
        text = text.strip()
        if not text:
            return
        now = time.monotonic()
        if utt is not None and utt.talk is not None and not live:
            return self._finish_live(text, raw if via == "filter" else text, raw or text, utt)
        zen = zen_command(text)
        if zen is not None:       # nothing on the screen to do, and a running task can go on
            self.anticipator.cancel(utt)
            self.set_zen(zen)
            return
        # A request that repeats something the filter ignored a moment ago = the filter missed it
        if via != "filter":
            for old, when in self.ignored:
                if now - when < 40 and similarity(old, text) >= 0.5:
                    self.memory.add_intent_example(old, True, "repeated_after_miss")
            self.ignored = []
        if via == "filter":
            self.last_trigger = {"raw": raw or text, "t": now}
        self.overlay.set_message(f"\u201c{text}\u201d")
        self.overlay.show_feedback(False)
        if self.busy():
            self.anticipator.cancel(utt)
            self.brain().interject(text)
            if self.episode is not None:
                self.episode["notes"].append(text)
            self.overlay.set_status("Got it \u2014 adjusting")
            return
        self.executor.begin()
        self.executor.speed = self.s.action_speed
        self.executor.pause_when_user_moves = self.s.pause_when_user_moves
        self.capturer.max_edge = self.s.screenshot_max_edge
        brain = self.brain()
        brain.lessons = self.memory.relevant_lessons(text)
        brain.ignore_area = self.executor.ignore_area = self._overlay_area()
        plan = self.anticipator.take_live_plan(utt, text) if live else self.anticipator.take_plan(utt, text)
        self.live_utt = utt if live else None
        talk = utt.talk if live else None
        if not live:
            self.anticipator.cancel(utt)
        brain.drain_interjections()   # anything left over was about an earlier, stopped task
        self.episode = {"task": text, "notes": [], "stopped": False, "lessons": brain.lessons,
                        "via": via, "raw": raw or text, "t": now}
        self.bridge.working.emit(True)

        def work():
            outcome = "completed"
            try:
                if talk is not None:
                    self._run_live(brain, text, plan, talk)
                elif not self._run_instant(text, raw):
                    self._to_brain()
                    brain.run(text, plan)
                elif plan:
                    plan.cancel()
                late = brain.drain_interjections()   # said just as the task was finishing
                if late:
                    self._to_brain()
                    brain.run(" / ".join(late))
            except Cancelled:
                outcome = "stopped by the user"
                self.bridge.status.emit("Stopped")
            except Exception as e:
                traceback.print_exc()
                outcome = f"failed with {type(e).__name__}: {e}"
                self.bridge.status.emit("Something went wrong")
                self.bridge.progress.emit(connection_help(e, self.s) or f"{type(e).__name__}: {e}")
            finally:
                self.bridge.working.emit(False)
                self.bridge.task_done.emit(outcome)
        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    # ---- acting while the user is still talking ------------------------------------
    def _start_live(self, utt, request: str):
        """The first words are clear: start now. The rest reaches the task through utt.talk."""
        if self.busy() or utt.talk.finished or zen_command(request) is not None:
            utt.talk = None      # too late or not possible: it's handled when the sentence ends
            return
        self.overlay.summon()
        self.submit(request, via="direct" if utt.direct else "wake" if utt.named else "filter", utt=utt, live=True)

    def _app_for(self, request: str) -> str:
        from .apps import app_to_open
        return "" if self.s.guide_only else app_to_open(request, self.s.favorite_apps, self._apps)

    def _instant(self, request: str):
        from .instant import instant_command
        last, when = self._last_instant or (None, 0.0)
        command = instant_command(request, last if time.monotonic() - when < FOLLOW_UP else None,
                                  self.controls.numbers_shown, self._find_browser)
        if command and self.s.guide_only and command.control not in ("point", "show", "hide"):
            return None
        return command

    def _certain(self, request: str):
        """An everyday command that will work whatever is on the screen, and whatever is said next."""
        command = self._instant(request)
        return command if command and command.certain and not command.whole else None

    def _is_follow_up(self, text: str) -> bool:
        """"A bit more" just after scrolling, or a number while the numbers are up: that's for us."""
        from .instant import instant_command
        last, when = self._last_instant or (None, 0.0)
        recent = last is not None and time.monotonic() - when < FOLLOW_UP
        if self.s.guide_only or not (recent or self.controls.numbers_shown) or instant_command(text):
            return False        # an ordinary command goes through the filter like everything else
        return instant_command(text, last if recent else None, self.controls.numbers_shown) is not None

    def _find_browser(self, name: str) -> str:
        from .apps import app_to_open
        return app_to_open("open " + name, {}, self._apps)

    def _to_brain(self):
        """The screen will change in ways we don't follow: "a bit more" and the numbers no longer fit."""
        self._last_instant = None
        self.controls.hide()

    def _browser(self):
        """The user's favorite browser, if it's an app we can open."""
        return self._apps.get(self.s.favorite_apps.get("browser", ""))

    def _run_instant(self, *sentences: str) -> str:
        """Do it without the brain if it's one of the everyday commands. Returns what was done, or ""."""
        from .instant import run_instant
        for said in sentences:
            command = self._instant(said)
            if command is None:
                continue
            if command.control:
                done = self.controls.do(command)
            else:
                self.controls.hide()
                browser = self._apps.get(command.app) if command.app else self._browser()
                done = command.done if run_instant(command, self.executor, browser) else ""
            if done:
                self._last_instant = (command, time.monotonic())
                self.bridge.status.emit(done)
                return done
        return ""

    def _run_whole(self, talk) -> str:
        """The words so far are a command that only counts when nothing follows: wait for the end, then do it."""
        self.bridge.status.emit("Listening\u2026")
        talk.wait_finished(self.executor.check_stop)
        return self._run_instant(talk.said)

    def _run_live(self, brain, request: str, plan, talk):
        from .apps import open_app
        from .talk import live_opening
        already = ""
        app = self._app_for(talk.started_on)
        if app and open_app(app, self._apps):
            self.executor.log.append(f"opened {app}")
            self.bridge.status.emit(f"Opening {app}")
            if plan:
                plan.cancel()      # it was made for the screen without the app
                plan = None
            if not talk.wait_news(self.executor.check_stop):
                self.bridge.reply.emit(f"{app} is open.")     # that was all they wanted
                return
            whole = self._instant(talk.said)        # "open Safari and go to example.com"
            if whole and whole.url and self._run_whole(talk):
                return
            already = f"OpenDive has already opened {app} for this; it may still be loading."
        elif not app and (first := self._instant(talk.started_on)) and first.whole:
            if self._run_whole(talk):
                if plan:
                    plan.cancel()
                return
        elif not app:
            done = self._run_instant(talk.started_on)
            if done:
                if plan:
                    plan.cancel()
                    plan = None
                if not talk.wait_news(self.executor.check_stop):
                    return
                already = f"OpenDive has already done the first part ({done})."
        self._to_brain()
        # A plan made ahead doesn't know what was said since; it hears that after its first step
        brain.run(live_opening(request, already, "" if plan else talk.note()), plan, talk)

    def _finish_live(self, text: str, said: str, raw: str, utt):
        """The sentence is over and still for us: give the running task the final words."""
        utt.talk.finish(said)
        ep = self.episode
        if self.live_utt is utt and ep is not None:
            ep["task"], ep["raw"] = text, raw
            if self.last_trigger:
                self.last_trigger["raw"] = raw
            if self.busy():
                self.overlay.set_message(f"\u201c{text}\u201d")
            else:
                self.overlay.set_status(self.state["status"])     # already done before they finished
        self._guess_shown = False

    def _abandon_live(self, utt):
        """The whole sentence turned out not to be for us: stop what was started on its beginning."""
        self.last_trigger = None
        if self.live_utt is utt and self.busy():
            self.stop()
            self.overlay.set_status("Stopped \u2014 that wasn't for me")

    # ---- always listening -------------------------------------------------------
    def set_always_listen(self, on: bool):
        if on and not self.ambient_on:
            try:
                self.listener.start()
            except Exception as e:
                self.overlay.set_message(f"Always-listening needs the microphone ({e}).")
                self.overlay.set_listen_state(False)
                return
            self.ambient_on = True
        elif not on and self.ambient_on:
            self.listener.stop()
            self.ambient_on = False
        self.s.always_listen = on
        self.s.save()
        self.overlay.set_listen_state(on)

    def _unmute(self):
        if not self.listening and not self.speaker_busy():
            self.listener.muted.clear()

    def speaker_busy(self) -> bool:
        return getattr(self, "speaker", None) is not None and self.speaker.speaking

    def _ambient_level(self, v: float):
        if not self.listening:
            self.bridge.level.emit(v * 0.5)

    def _on_utterance(self, audio, utt=None):
        """Runs on a worker thread for each thing said near the mic."""
        try:
            text = self.anticipator.finish(utt, audio) if utt else self.transcriber.transcribe(audio)
        except Exception:
            text = ""
        if not text:
            self.anticipator.cancel(utt)
            return
        q = self.state.get("question")
        n = text.lower().strip(" .!?,")
        if q and n in ("yes", "yeah", "yes please", "go ahead", "do it", "sure", "ok", "okay", "yep"):
            self.bridge.overheard.emit("yes", "", text, utt)
            return
        if q and n in ("no", "nope", "don't", "no thanks", "cancel"):
            self.bridge.overheard.emit("no", "", text, utt)
            return
        live = utt is not None and utt.talk is not None
        # its own task doesn't count as one that was already running
        d = self.gate.decide(text, working=self.busy() and not live,
                             early=lambda: self.anticipator.decision(utt, text) if utt else None,
                             continuation=utt is not None and utt.continuation and self.busy())
        if d.reason.startswith("filter unavailable"):
            if live:    # it was accepted when it started; there's nothing to overrule that
                self.bridge.overheard.emit("command_filter", text, text, utt)
                return
            self.bridge.overheard.emit("filter_down", "", text, utt)
            return
        kind = d.kind
        if kind == "command":
            kind = "command_wake" if d.reason.startswith(("wake word", "continuation", "follow-up")) else "command_filter"
        self.bridge.overheard.emit(kind, d.instruction, text, utt)

    def _handle_overheard(self, kind: str, instruction: str, raw: str, utt=None):
        if not kind.startswith("command"):
            self.anticipator.cancel(utt)
            if utt is not None and utt.talk is not None and kind in ("ignore", "stop", "not_for_you"):
                if kind == "not_for_you" and self.last_trigger:
                    self.memory.add_intent_example(self.last_trigger["raw"], False, "not_for_you")
                self._abandon_live(utt)
                return
            if self._guess_shown and not self.busy():
                self.overlay.set_message("")   # we thought it was for us, but it wasn't
        self._guess_shown = False
        if kind in ("command", "command_wake", "command_filter"):
            self.overlay.summon()
            via = "filter" if kind == "command_filter" else "wake"
            self.submit(instruction, via=via, raw=raw, utt=utt)
        elif kind == "not_for_you":
            lt = self.last_trigger
            if lt and time.monotonic() - lt["t"] < 45:
                self.memory.add_intent_example(lt["raw"], False, "not_for_you")
                self.last_trigger = None
                if self.busy():
                    self.stop()
                self.overlay.set_status("Sorry \u2014 I'll remember that wasn't for me")
        elif kind == "stop":
            self.stop()
        elif kind in ("yes", "no"):
            self._remote_answer(kind == "yes")
        elif kind == "filter_down":
            if not self.busy():
                self.overlay.set_status("Heard you, but the listening filter is offline")
                self.overlay.set_message(
                    "Start LM Studio's server (or set the filter to Claude in Settings). "
                    "Starting with \u201cOpenDive, \u2026\u201d always works.")
        else:
            self.ignored = [(t, w) for t, w in self.ignored if time.monotonic() - w < 40] + [(raw, time.monotonic())]
            if self.overlay.isVisible() and not self.busy() and not self.listening:
                self.overlay.set_status("Listening \u2014 that sounded like background talk")

    # ---- learning ----------------------------------------------------------------
    def _on_task_done(self, outcome: str):
        ep = self.episode
        if not ep:
            return
        ep["outcome"] = outcome
        ep["actions"] = list(self.executor.log)
        if outcome == "completed" and not ep["notes"]:
            self.memory.reward_lessons(ep["lessons"], True)
            self.memory.add_request(ep["raw"] if ep["via"] == "filter" else ep["task"])
            if ep["via"] == "filter":
                self.memory.add_intent_example(ep["raw"], True, "confirmed")
        else:
            why = outcome if outcome != "completed" else "completed, but the user had to correct it"
            self._learn_async(ep, why)
        self.overlay.show_feedback(True)

    def on_feedback(self, good: bool):
        ep = self.episode
        self.overlay.show_feedback(False)
        if not ep:
            return
        self.memory.reward_lessons(ep.get("lessons", []), good)
        if good:
            if ep["via"] == "filter":
                self.memory.add_intent_example(ep["raw"], True, "confirmed")
            self.overlay.set_status("Thanks \u2014 noted")
        else:
            self._learn_async(ep, "the user gave it a thumbs-down (result was wrong or unwanted)")
            self.overlay.set_status("Got it \u2014 learning from that")

    def _learn_async(self, ep: dict, outcome: str):
        from .learning import describe_episode, extract_lessons
        episode = describe_episode(ep["task"], ep.get("actions", []), ep["notes"], outcome)
        settings = self.s

        def work():
            try:
                for lesson in extract_lessons(settings, episode, spending=self.spending):
                    self.memory.add_lesson(lesson, ep["task"])
            except Exception:
                traceback.print_exc()
        threading.Thread(target=work, daemon=True).start()

    def open_about(self):
        from PySide6.QtWidgets import QMessageBox
        from . import __version__
        from .config import config_dir
        QMessageBox.about(None, "About OpenDive",
                          f"<b>OpenDive {__version__}</b><br>Talk to your computer; Claude or a local model "
                          f"does the clicking.<br><br>Settings, memory and logs:<br><code>{config_dir()}</code>"
                          "<br><br>Built with PySide6 (Qt, LGPLv3), faster-whisper, pynput, PyAutoGUI and the "
                          "Anthropic SDK. See THIRD_PARTY_NOTICES.txt in the app folder.")

    def first_run(self):
        from .ui import WelcomeDialog
        dlg = WelcomeDialog(self.s, self._pretty_hotkey())
        dlg.setWindowFlag(Qt.WindowStaysOnTopHint)
        dlg.open_favorites.connect(self.open_favorites)
        dlg.exec()
        dlg.apply()
        self.brains = {}

    def open_favorites(self):
        from .ui import FavoritesDialog
        dlg = FavoritesDialog(self.s)
        dlg.setWindowFlag(Qt.WindowStaysOnTopHint)
        if dlg.exec():
            dlg.apply()
            for b in self.brains.values():
                b.reset()   # next task starts a conversation that knows the new favorites
            self.overlay.set_status("Favorite apps saved")

    # ---- what it may see ---------------------------------------------------------
    def _apply_privacy(self):
        privacy.configure(self.s.hide_password_apps, self.s.private_apps)

    def choose_app(self):
        """Until OpenDive is closed, or this is changed: the model sees one app, the rest is dark."""
        from PySide6.QtWidgets import QInputDialog
        from .windows import open_apps
        everything = "Everything"
        try:
            if self.wayland:
                raise OSError
            apps = open_apps(privacy.list_windows())
        except Exception:
            self.overlay.set_message("This desktop doesn't tell OpenDive which windows are open, so it can't hide any.")
            self.overlay.summon()
            return
        names = [everything] + sorted(set(apps) | ({privacy.only} if privacy.only else set()), key=str.lower)
        name, ok = QInputDialog.getItem(None, "Let it see one app only",
                                        "OpenDive may see and use:", names,
                                        names.index(privacy.only) if privacy.only else 0, False)
        if not ok:
            return
        privacy.only = "" if name == everything else name
        if not self.busy():
            self.new_chat()     # earlier pictures showed something else
        self._show_tooltip()
        self.overlay.set_status(f"I only see {privacy.only} now" if privacy.only else "I see the whole screen again")
        self.overlay.summon()

    def open_checkup(self):
        from .checkup import run_checks
        from .ui import CheckupDialog
        dlg = CheckupDialog(lambda: threading.Thread(
            target=lambda: self.bridge.checked.emit(run_checks(self)), daemon=True).start())
        self.bridge.checked.connect(dlg.show_results)
        dlg.setWindowFlag(Qt.WindowStaysOnTopHint)
        dlg.exec()
        self.bridge.checked.disconnect(dlg.show_results)

    def open_learned(self):
        from .ui import LearnedDialog
        dlg = LearnedDialog(self.memory, self.s.intent_threshold)
        dlg.setWindowFlag(Qt.WindowStaysOnTopHint)
        dlg.exec()

    def _on_reply(self, text: str):
        self.state.update(status="Done", message=text)
        self.overlay.set_status("Done")
        self.overlay.set_message(text)
        if self.s.speak_replies:
            self.speaker.say(text)

    def stop(self):
        lt = self.last_trigger
        if self.busy() and lt and time.monotonic() - lt["t"] < 8:
            # stopped within seconds of an overheard trigger: probably wasn't meant for us
            self.memory.add_intent_example(lt["raw"], False, "stopped_quickly")
            self.last_trigger = None
        if self.episode is not None and self.busy():
            self.episode["stopped"] = True
        self.executor.stop_event.set()
        self.speaker.stop()
        if self.listening:
            self.listening = False
            self.recorder.stop()
            if self.recorder.live:
                self.recorder.live.drop()
                self.recorder.live = None
            self.bridge.listening.emit(False)
        self.pointer.hide()
        self.overlay.confirm_row.hide()
        self._on_answer(False)
        self.state["status"] = "Stopping\u2026" if self.busy() else "Stopped"
        self.overlay.set_status(self.state["status"])

    def toggle_mode(self):
        self.s.input_mode = "typing" if self.overlay.mode == "voice" else "voice"
        self.s.save()
        self.overlay.set_mode(self.s.input_mode)
        self.overlay.summon()

    def new_chat(self):
        for b in self.brains.values():
            b.reset()
        self.overlay.set_message("")
        self.overlay.set_status("New conversation")

    def open_settings(self):
        def list_models(url, key):
            import httpx
            r = httpx.get(url.rstrip("/") + "/models", timeout=5,
                          headers={"Authorization": f"Bearer {key}"})
            r.raise_for_status()
            return [m["id"] for m in r.json().get("data", [])]

        dlg = SettingsDialog(self.s, list_models)
        dlg.setWindowFlag(Qt.WindowStaysOnTopHint)
        old_hotkey, old_whisper = self.s.hotkey, (self.s.whisper_model, self.s.language)
        if dlg.exec():
            dlg.apply()
            self.brains = {}  # rebuild with the new settings
            if self.s.hotkey != old_hotkey:
                try:
                    self.keys.restart(self.s.hotkey)
                    self.keys_problem = ""
                except Exception as e:
                    self.keys_problem = str(e)
                    self.overlay.set_message(f"Bad hotkey: {e}")
            if (self.s.whisper_model, self.s.language) != old_whisper:
                from .voice import Transcriber
                self.transcriber = Transcriber(self.s.whisper_model, self.s.language)
                self.transcriber.warm_up()
            self._warm_brain()
            self._apply_anticipation()
            self._apply_privacy()
            self.set_always_listen(self.s.always_listen)
            self.overlay.set_status(f"Saved \u2014 brain: {self.s.resolved_backend()}")


def _setup_logging():
    """A windowed app has no terminal: send output and crashes to a log file instead."""
    import logging
    from logging.handlers import RotatingFileHandler
    from .config import config_dir
    log_path = config_dir() / "opendive.log"
    handler = RotatingFileHandler(log_path, maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler],
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    class _ToLog:
        def __init__(self, level):
            self.level = level

        def write(self, msg):
            if msg.strip():
                logging.log(self.level, msg.rstrip())

        def flush(self):
            pass

        def isatty(self):
            return False
    from .resources import is_frozen
    if is_frozen() or sys.stdout is None:
        sys.stdout = _ToLog(logging.INFO)
        sys.stderr = _ToLog(logging.ERROR)
    sys.excepthook = lambda *exc: logging.error("Uncaught exception", exc_info=exc)


def selftest() -> int:
    """`OpenDive --selftest`: used by the build pipeline to prove the bundled app is complete."""
    import importlib
    import logging
    failures = []
    for mod in (("anthropic", "httpx", "numpy", "PIL", "mss", "pyautogui", "pynput.keyboard", "pyperclip",
                "sounddevice", "faster_whisper", "ctranslate2", "qrcode",
                "opendive.brains.claude_brain", "opendive.brains.local_brain", "opendive.remote",
                "opendive.intent", "opendive.instant", "opendive.zen", "opendive.anticipate", "opendive.talk", "opendive.learning", "opendive.apps", "opendive.autostart",
                "opendive.elements", "opendive.windows", "opendive.checkup", "opendive.spending", "opendive.risky")
                + (("jeepney", "jeepney.io.blocking", "opendive.wayland") if sys.platform.startswith("linux") else ())):
        try:
            importlib.import_module(mod)
        except Exception as e:  # noqa: BLE001 - report every missing piece
            failures.append(f"{mod}: {type(e).__name__}: {e}")
    from .resources import bundled_whisper, is_frozen
    if is_frozen() and not bundled_whisper("base"):
        failures.append("bundled speech model missing")
    try:
        app = QApplication.instance() or QApplication(sys.argv)
        from .ui import CheckupDialog, FavoritesDialog, NumberLabels, Overlay, SettingsDialog, WelcomeDialog
        from .config import Settings
        Overlay(); SettingsDialog(Settings()); FavoritesDialog(Settings()); WelcomeDialog(Settings(), "x")
        NumberLabels(); CheckupDialog(lambda: None)
        _tray_icon()
        del app
    except Exception as e:  # noqa: BLE001
        failures.append(f"UI: {type(e).__name__}: {e}")
    from .windows import CannotTell
    try:
        from . import elements
        from .windows import visible_windows
        if sys.platform in ("darwin", "win32"):
            logging.info("selftest: %d windows", len(visible_windows()))
            read = elements._mac if sys.platform == "darwin" else elements._win
            logging.info("selftest: %d controls", len(read(time.monotonic() + 5)))
    except CannotTell as e:
        logging.info("selftest: %s", e)
    except Exception as e:  # noqa: BLE001
        failures.append(f"windows and controls: {type(e).__name__}: {e}")
    for f in failures:
        logging.error("selftest: %s", f)
    msg = "SELFTEST OK" if not failures else "SELFTEST FAILED:\n" + "\n".join(failures)
    logging.info(msg)
    try:
        print(msg, file=sys.__stdout__)
    except Exception:
        pass
    return 0 if not failures else 1


def main():
    from .config import portable_problem
    problem = portable_problem()
    if problem:
        # there's nowhere to write a log either, so tell the user directly
        if "--selftest" not in sys.argv:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, problem, "OpenDive", 0x10)
        sys.exit(1)
    _setup_logging()
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    if sys.platform == "win32":
        # our own taskbar identity instead of python's
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OpenDive.App")
        except Exception:
            pass
    if sys.platform.startswith("linux") and os.environ.get("WAYLAND_DISPLAY") and "QT_QPA_PLATFORM" not in os.environ:
        # Wayland doesn't let windows place themselves or stay on top; XWayland does.
        os.environ["QT_QPA_PLATFORM"] = "xcb"
    app = QApplication(sys.argv)
    from PySide6.QtCore import QLockFile
    from .config import config_dir
    lock = QLockFile(str(config_dir() / "opendive.lock"))
    if not lock.tryLock(100):
        # already running: nothing to do (the hotkey or tray icon shows the running copy)
        sys.exit(0)
    app._lock = lock
    app.setWindowIcon(_tray_icon())
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("OpenDive")
    app._controller = Controller(app)  # keep a reference for the app lifetime
    sys.exit(app.exec())
