"""The floating overlay, the guidance pointer, and the settings dialog (PySide6)."""
from __future__ import annotations

import sys

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QKeySequence, QPainter, QPainterPath, QPen, QShortcut
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

MOD = "Cmd" if sys.platform == "darwin" else "Ctrl"

STYLE = """
QWidget { color: #f2f2f2; font-size: 13px; }
QLineEdit { background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.12);
            border-radius: 10px; padding: 7px 10px; selection-background-color: #5b7cfa; }
QPushButton { background: rgba(255,255,255,0.08); border: none; border-radius: 9px; padding: 5px 9px; }
QPushButton:hover { background: rgba(255,255,255,0.16); }
QPushButton:checked { background: rgba(91,124,250,0.35); }
QPushButton#stop { background: rgba(255,80,80,0.25); }
QPushButton#stop:hover { background: rgba(255,80,80,0.45); }
QPushButton#yes { background: #3b82f6; font-weight: 600; }
QPushButton#no { background: rgba(255,255,255,0.12); }
QLabel#status { font-weight: 600; }
QLabel#msg { color: #d9d9d9; }
QLabel#usage { color: #8a8a8a; font-size: 11px; }
"""


class LevelBar(QWidget):
    def __init__(self):
        super().__init__()
        self.level = 0.0
        self.setFixedHeight(28)

    def set_level(self, v: float):
        self.level = 0.7 * self.level + 0.3 * v
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        n = 28
        bw = w / (n * 1.6)
        for i in range(n):
            # symmetric wave shaped by the mic level
            shape = 1 - abs(i - n / 2) / (n / 2)
            bh = max(3, h * min(1.0, self.level * (0.4 + shape)))
            x = i * bw * 1.6 + bw * 0.3
            p.setBrush(QColor(120, 160, 255, 220))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(QRectF(x, (h - bh) / 2, bw, bh), bw / 2, bw / 2)


class Overlay(QWidget):
    submitted = Signal(str)
    stop_clicked = Signal()
    mode_toggled = Signal()
    settings_clicked = Signal()
    new_chat_clicked = Signal()
    mic_clicked = Signal()
    answered = Signal(bool)
    listen_toggled = Signal(bool)
    feedback = Signal(bool)

    WIDTH = 520

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet(STYLE)
        self.setFixedWidth(self.WIDTH)
        self._drag_from: QPoint | None = None
        self.corner = "center"

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(6)

        top = QHBoxLayout()
        self.dot = QLabel("\u25cf")
        self.dot.setStyleSheet("color:#6ee7a8; font-size:14px;")
        self.status = QLabel("Ready")
        self.status.setObjectName("status")
        self.mode_btn = QPushButton("\U0001F3A4 Voice")
        self.mode_btn.setToolTip(f"Switch voice / typing ({MOD}+D)")
        self.listen_btn = QPushButton("\U0001F442")
        self.listen_btn.setCheckable(True)
        self.listen_btn.setToolTip("Always listening: on (click to pause)")
        self.mic_btn = QPushButton("\u25c9")
        self.mic_btn.setToolTip("Start / stop listening")
        self.stop_btn = QPushButton("\u25a0 Stop")
        self.stop_btn.setObjectName("stop")
        self.stop_btn.setToolTip("Stop (or press Esc twice)")
        self.new_btn = QPushButton("\u21ba")
        self.new_btn.setToolTip("New conversation")
        self.gear = QPushButton("\u2699")
        self.gear.setToolTip("Settings")
        self.min_btn = QPushButton("\u2013")
        self.min_btn.setToolTip("Hide (hotkey brings it back)")
        top.addWidget(self.dot)
        top.addWidget(self.status, 1)
        for b in (self.listen_btn, self.mode_btn, self.mic_btn, self.stop_btn, self.new_btn, self.gear, self.min_btn):
            top.addWidget(b)
        root.addLayout(top)

        self.input = QLineEdit()
        self.input.setPlaceholderText("Ask, or tell me what to do\u2026")
        self.level = LevelBar()
        root.addWidget(self.input)
        root.addWidget(self.level)

        self.msg = QLabel("")
        self.msg.setObjectName("msg")
        self.msg.setWordWrap(True)
        self.msg.setTextInteractionFlags(Qt.TextSelectableByMouse)
        root.addWidget(self.msg)

        self.confirm_row = QWidget()
        cr = QHBoxLayout(self.confirm_row)
        cr.setContentsMargins(0, 0, 0, 0)
        self.question = QLabel("")
        self.question.setWordWrap(True)
        self.yes = QPushButton("Yes, go ahead")
        self.yes.setObjectName("yes")
        self.no = QPushButton("No")
        self.no.setObjectName("no")
        cr.addWidget(self.question, 1)
        cr.addWidget(self.no)
        cr.addWidget(self.yes)
        root.addWidget(self.confirm_row)
        self.confirm_row.hide()

        bottom = QHBoxLayout()
        self.usage = QLabel("")
        self.usage.setObjectName("usage")
        self.good_btn = QPushButton("\U0001F44D")
        self.good_btn.setToolTip("That was right (helps me learn)")
        self.bad_btn = QPushButton("\U0001F44E")
        self.bad_btn.setToolTip("That was wrong (I'll learn a lesson from it)")
        bottom.addWidget(self.usage, 1)
        bottom.addWidget(self.good_btn)
        bottom.addWidget(self.bad_btn)
        root.addLayout(bottom)
        self.good_btn.clicked.connect(lambda: self.feedback.emit(True))
        self.bad_btn.clicked.connect(lambda: self.feedback.emit(False))
        self.good_btn.hide()
        self.bad_btn.hide()

        self.input.returnPressed.connect(self._submit)
        self.stop_btn.clicked.connect(self.stop_clicked)
        self.mode_btn.clicked.connect(self.mode_toggled)
        self.gear.clicked.connect(self.settings_clicked)
        self.new_btn.clicked.connect(self.new_chat_clicked)
        self.mic_btn.clicked.connect(self.mic_clicked)
        self.listen_btn.clicked.connect(lambda: self.listen_toggled.emit(self.listen_btn.isChecked()))
        self.min_btn.clicked.connect(self.hide)
        self.yes.clicked.connect(lambda: self._answer(True))
        self.no.clicked.connect(lambda: self._answer(False))
        QShortcut(QKeySequence("Ctrl+D"), self, activated=self.mode_toggled.emit)  # Ctrl == Cmd on macOS in Qt

        self.set_mode("voice")
        self.set_working(False)
        self.adjustSize()

    # ---- painting & dragging ---------------------------------------------
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 20, 20)
        p.fillPath(path, QColor(22, 22, 26, 238))
        p.setPen(QPen(QColor(255, 255, 255, 30), 1))
        p.drawPath(path)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag_from = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self._drag_from is not None:
            self.move(e.globalPosition().toPoint() - self._drag_from)

    def mouseReleaseEvent(self, e):
        if self._drag_from is None:
            return
        self._drag_from = None
        geo = QGuiApplication.primaryScreen().availableGeometry()
        cx = self.frameGeometry().center().x()
        third = geo.width() / 3
        self.corner = "left" if cx < geo.left() + third else ("right" if cx > geo.left() + 2 * third else "center")
        self.place()

    def place(self):
        geo = QGuiApplication.primaryScreen().availableGeometry()
        y = geo.top() + 12
        if self.corner == "left":
            x = geo.left() + 12
        elif self.corner == "right":
            x = geo.right() - self.width() - 12
        else:
            x = geo.left() + (geo.width() - self.width()) // 2
        self.move(x, y)

    # ---- state -------------------------------------------------------------
    def set_mode(self, mode: str):
        self.mode = mode
        voice = mode == "voice"
        self.mode_btn.setText("\U0001F3A4 Voice" if voice else "\u2328 Typing")
        self.mic_btn.setVisible(voice)
        self.level.setVisible(voice)
        self.input.setVisible(not voice)
        self._resize()

    def show_feedback(self, on: bool):
        self.good_btn.setVisible(on)
        self.bad_btn.setVisible(on)
        self._resize()

    def set_listen_state(self, on: bool):
        self.listen_btn.setChecked(on)
        self.listen_btn.setText("\U0001F442" if on else "\U0001F507")
        self.listen_btn.setToolTip("Always listening: on (click to pause)" if on
                                   else "Always listening: paused (click to resume)")

    def set_listening(self, on: bool):
        self.mic_btn.setText("\u25a0" if on else "\u25c9")
        self.dot.setStyleSheet(f"color:{'#f87171' if on else '#6ee7a8'}; font-size:14px;")
        if not on:
            self.level.set_level(0)

    def set_working(self, on: bool):
        self.stop_btn.setVisible(on)
        if on:
            self.dot.setStyleSheet("color:#60a5fa; font-size:14px;")
        else:
            self.dot.setStyleSheet("color:#6ee7a8; font-size:14px;")
        self._resize()

    def set_status(self, text: str):
        self.status.setText(text[:80])

    def set_message(self, text: str):
        if len(text) > 400:
            text = text[:400] + "\u2026"
        self.msg.setText(text)
        self.msg.setVisible(bool(text))
        self._resize()

    def ask(self, question: str):
        self.question.setText(question)
        self.confirm_row.show()
        self.show()
        self.raise_()
        self.activateWindow()
        self.yes.setFocus()
        self._resize()

    def _answer(self, ok: bool):
        self.confirm_row.hide()
        self._resize()
        self.answered.emit(ok)

    def keyPressEvent(self, e):
        if self.confirm_row.isVisible():
            if e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Y):
                self._answer(True)
                return
            if e.key() in (Qt.Key_N, Qt.Key_Escape):
                self._answer(False)
                return
        super().keyPressEvent(e)

    def _submit(self):
        t = self.input.text().strip()
        if t:
            self.input.clear()
            self.submitted.emit(t)

    def _resize(self):
        self.adjustSize()
        self.setFixedHeight(self.sizeHint().height())

    def summon(self):
        self.place()
        self.show()
        self.raise_()
        if self.mode == "typing":
            self.activateWindow()
            self.input.setFocus()


class Pointer(QWidget):
    """A click-through, full-screen layer that draws a pulsing ring where Claude is pointing."""

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.pt = QPoint(0, 0)
        self.label = ""
        self.phase = 0.0
        self._tick = QTimer(self, interval=30, timeout=self._step)
        self._hide = QTimer(self, singleShot=True, timeout=self.hide)

    def show_at(self, x: int, y: int, label: str, scale: float = 1.0):
        geo = QGuiApplication.primaryScreen().geometry()
        self.setGeometry(geo)
        self.pt = QPoint(int(x / scale) - geo.left(), int(y / scale) - geo.top())
        self.label = label
        self.phase = 0.0
        self.show()
        self._tick.start()
        self._hide.start(7000)

    def hideEvent(self, e):
        self._tick.stop()
        super().hideEvent(e)

    def _step(self):
        self.phase = (self.phase + 0.04) % 1.0
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = self.pt
        for k in range(2):
            ph = (self.phase + k * 0.5) % 1.0
            r = 14 + ph * 34
            p.setPen(QPen(QColor(91, 124, 250, int(255 * (1 - ph))), 3))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(c, int(r), int(r))
        p.setPen(QPen(QColor(255, 255, 255), 2))
        p.setBrush(QColor(91, 124, 250))
        p.drawEllipse(c, 9, 9)
        if self.label:
            f = QFont()
            f.setPointSize(13)
            f.setBold(True)
            p.setFont(f)
            tw = p.fontMetrics().horizontalAdvance(self.label) + 20
            x = min(c.x() + 26, self.width() - tw - 6)
            rect = QRectF(x, c.y() - 15, tw, 30)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(22, 22, 26, 235))
            p.drawRoundedRect(rect, 10, 10)
            p.setPen(QColor(255, 255, 255))
            p.drawText(rect, Qt.AlignCenter, self.label)


class NumberLabels(QWidget):
    """A click-through layer with a number on everything that can be clicked, for "click seven"."""

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.at: list[QPoint] = []
        self._hide = QTimer(self, singleShot=True, timeout=self.hide)

    def show_for(self, controls: list, scale: float = 1.0):
        if not controls:
            self._hide.stop()
            self.hide()
            return
        from .elements import SHOWN_FOR
        geo = QGuiApplication.primaryScreen().geometry()
        self.setGeometry(geo)
        self.at = [QPoint(int(c.box[0] / scale) - geo.left(), int(c.box[1] / scale) - geo.top()) for c in controls]
        self.show()
        self.update()
        self._hide.start(int(SHOWN_FOR * 1000))

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        f = QFont()
        f.setPointSize(11)
        f.setBold(True)
        p.setFont(f)
        for n, at in enumerate(self.at, 1):
            w = p.fontMetrics().horizontalAdvance(str(n)) + 10
            rect = QRectF(max(0, min(at.x() - 4, self.width() - w)), max(0, at.y() - 6), w, 19)
            p.setPen(QPen(QColor(22, 22, 26), 1))
            p.setBrush(QColor(255, 214, 64))
            p.drawRoundedRect(rect, 5, 5)
            p.drawText(rect, Qt.AlignCenter, str(n))


class CheckupDialog(QDialog):
    """Each thing OpenDive needs, whether it works, and what to do if it doesn't."""

    def __init__(self, start, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Check my computer")
        self.setMinimumWidth(480)
        self.start = start      # checks in the background, then calls show_results
        lay = QVBoxLayout(self)
        self.results = QLabel()
        self.results.setWordWrap(True)
        self.results.setTextFormat(Qt.RichText)
        self.results.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.results)
        row = QHBoxLayout()
        self.again = QPushButton("Check again")
        self.again.clicked.connect(self.check)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addStretch(1)
        row.addWidget(self.again)
        row.addWidget(close)
        lay.addLayout(row)
        self.check()

    def check(self):
        self.again.setEnabled(False)
        self.results.setText("Checking\u2026 this takes a few seconds.")
        self.start()

    def show_results(self, checks: list):
        from html import escape
        self.again.setEnabled(True)
        bad = sum(not c.ok for c in checks)
        head = "Everything works." if not bad else f"{bad} of {len(checks)} need your attention."
        lines = [f"<p><b>{head}</b></p>"]
        for c in checks:
            mark, colour = ("\u2713", "#2e9e5b") if c.ok else ("\u2717", "#d9483b")
            lines.append(f'<p><span style="color:{colour}"><b>{mark}</b></span> <b>{escape(c.name)}</b><br>{escape(c.text)}</p>')
        self.results.setText("".join(lines))
        self.adjustSize()


class SettingsDialog(QDialog):
    def __init__(self, settings, list_models=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("OpenDive settings")
        self.s = settings
        self.list_models = list_models
        body = QWidget()        # scrolls when the screen is too low for all of it
        form = QFormLayout(body)

        self.backend = QComboBox()
        self.backend.addItems(["auto", "claude", "local"])
        self.backend.setCurrentText(settings.backend)
        form.addRow("Brain", self.backend)

        self.key = QLineEdit(settings.anthropic_api_key)
        self.key.setEchoMode(QLineEdit.Password)
        self.key.setPlaceholderText("empty = use `ant auth login` or ANTHROPIC_API_KEY")
        form.addRow("Claude API key", self.key)
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.addItems(["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"])
        self.model.setCurrentText(settings.claude_model)
        form.addRow("Claude model", self.model)
        self.effort = QComboBox()
        self.effort.addItems(["low", "medium", "high", "xhigh", "max"])
        self.effort.setCurrentText(settings.claude_effort)
        form.addRow("Claude effort", self.effort)
        self.fast = QCheckBox("Fast mode (about 2.5x faster output, 2x price)")
        self.fast.setChecked(settings.claude_fast_mode)
        form.addRow("", self.fast)
        self.limit = QDoubleSpinBox()
        self.limit.setRange(0, 1000)
        self.limit.setPrefix("$")
        self.limit.setSpecialValueText("no limit")
        self.limit.setValue(settings.claude_daily_limit)
        self.limit.setToolTip("OpenDive stops asking Claude once it has spent about this much in a day")
        form.addRow("Claude, at most per day", self.limit)

        self.url = QLineEdit(settings.local_base_url)
        form.addRow("Local server URL", self.url)
        # "local" is the placeholder sent to servers that don't check keys
        self.local_key = QLineEdit("" if settings.local_api_key == "local" else settings.local_api_key)
        self.local_key.setEchoMode(QLineEdit.Password)
        self.local_key.setPlaceholderText("only if your server asks for one")
        form.addRow("Local server key", self.local_key)
        row = QHBoxLayout()
        self.local_model = QComboBox()
        self.local_model.setEditable(True)
        self.local_model.setCurrentText(settings.local_model)
        refresh = QPushButton("Find models")
        refresh.clicked.connect(self._refresh)
        row.addWidget(self.local_model, 1)
        row.addWidget(refresh)
        form.addRow("Local model", row)
        self.coord = QComboBox()
        self.coord.addItems(["normalized_1000", "pixels"])
        self.coord.setCurrentText(settings.local_coord_mode)
        form.addRow("Local coordinates", self.coord)

        self.hotkey = QLineEdit(settings.hotkey)
        self.hotkey.setToolTip("pynput format, e.g. <ctrl>+<alt>+<space> or <cmd>+<shift>+k")
        form.addRow("Hotkey", self.hotkey)
        self.speed = QComboBox()
        self.speed.addItems(["deliberate", "balanced", "fast"])
        self.speed.setCurrentText(settings.action_speed)
        form.addRow("Action speed", self.speed)
        self.whisper = QComboBox()
        self.whisper.addItems(["tiny", "base", "small", "medium", "large-v3", "distil-large-v3"])
        self.whisper.setCurrentText(settings.whisper_model)
        form.addRow("Speech model", self.whisper)
        self.lang = QLineEdit(settings.language)
        self.lang.setPlaceholderText("auto (or en, nl, fr, de, ...)")
        form.addRow("Language", self.lang)
        self.always = QCheckBox("Always listen, and work out what's meant for me")
        self.always.setChecked(settings.always_listen)
        form.addRow("", self.always)
        self.anticipate = QCheckBox("Think ahead while I'm still talking (faster, uses the model a bit more)")
        self.anticipate.setChecked(settings.anticipate)
        form.addRow("", self.anticipate)
        self.live = QCheckBox("Act while I'm still talking, and follow along as I go")
        self.live.setChecked(settings.live)
        self.live.setEnabled(settings.anticipate)
        self.anticipate.toggled.connect(self.live.setEnabled)
        form.addRow("", self.live)
        self.intent = QComboBox()
        self.intent.addItems(["local", "claude"])
        self.intent.setCurrentText(settings.intent_backend)
        self.intent.setToolTip("Which model decides whether overheard speech was for OpenDive. "
                               "'local' keeps everything on this computer.")
        form.addRow("Listening filter", self.intent)
        self.wake = QLineEdit(", ".join(settings.wake_words))
        self.wake.setToolTip("Starting a sentence with one of these always counts as an instruction")
        form.addRow("Wake words", self.wake)
        self.speak = QCheckBox("Speak replies aloud")
        self.speak.setChecked(settings.speak_replies)
        form.addRow("", self.speak)
        self.guide = QCheckBox("Guide only (point and explain, never click or type)")
        self.guide.setChecked(settings.guide_only)
        form.addRow("", self.guide)
        from . import autostart
        from .config import is_portable
        self.login = QCheckBox("Start OpenDive when I log in")
        try:
            self.login.setChecked(autostart.is_enabled())
        except Exception:
            self.login.setEnabled(False)
        form.addRow("", self.login)
        self.login.setHidden(is_portable())     # it may be on a USB stick, and this is about the PC
        self.pause = QCheckBox("Pause when I move the mouse")
        self.pause.setChecked(settings.pause_when_user_moves)
        form.addRow("", self.pause)
        self.hide_passwords = QCheckBox("Never show password managers to the model")
        self.hide_passwords.setChecked(settings.hide_password_apps)
        form.addRow("", self.hide_passwords)
        self.private = QLineEdit(", ".join(settings.private_apps))
        self.private.setPlaceholderText("e.g. Signal, Photos")
        self.private.setToolTip("Windows of these apps are blacked out in what the model sees. Not on Wayland.")
        form.addRow("Also hide these apps", self.private)
        self.edge = QSpinBox()
        self.edge.setRange(640, 2560)
        self.edge.setSingleStep(64)
        self.edge.setValue(settings.screenshot_max_edge)
        form.addRow("Screenshot size (px)", self.edge)
        fav_btn = QPushButton("Favorite apps\u2026")
        fav_btn.clicked.connect(self._favorites)
        form.addRow("Apps", fav_btn)
        self.custom = QPlainTextEdit(settings.custom_instructions)
        self.custom.setPlaceholderText("e.g. Use Outlook for email. My browser is Arc.")
        self.custom.setFixedHeight(70)
        form.addRow("Custom instructions", self.custom)

        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        lay = QVBoxLayout(self)
        lay.addWidget(scroll)
        lay.addWidget(bb)
        want = body.sizeHint()
        room = QGuiApplication.primaryScreen().availableGeometry().height() - 60
        self.setMinimumWidth(want.width() + 50)
        self.resize(want.width() + 50, min(want.height() + 70, room))

    def _favorites(self):
        dlg = FavoritesDialog(self.s, self)
        if dlg.exec():
            dlg.apply()

    def _refresh(self):
        if not self.list_models:
            return
        try:
            models = self.list_models(self.url.text().strip(), self.local_key.text().strip() or "local")
        except Exception as e:  # show the error inline
            self.local_model.setToolTip(str(e))
            self.local_model.setCurrentText(f"(could not reach server: {type(e).__name__})")
            return
        cur = self.local_model.currentText()
        self.local_model.clear()
        self.local_model.addItems(models)
        if cur in models:
            self.local_model.setCurrentText(cur)

    def apply(self):
        from .config import is_portable
        s = self.s
        s.backend = self.backend.currentText()
        s.anthropic_api_key = self.key.text().strip()
        s.claude_model = self.model.currentText().strip()
        s.claude_effort = self.effort.currentText()
        s.claude_fast_mode = self.fast.isChecked()
        s.local_base_url = self.url.text().strip()
        s.local_api_key = self.local_key.text().strip() or "local"
        s.local_model = self.local_model.currentText().strip()
        s.local_coord_mode = self.coord.currentText()
        s.hotkey = self.hotkey.text().strip() or s.hotkey
        s.action_speed = self.speed.currentText()
        s.whisper_model = self.whisper.currentText()
        s.language = self.lang.text().strip()
        s.speak_replies = self.speak.isChecked()
        s.always_listen = self.always.isChecked()
        s.anticipate = self.anticipate.isChecked()
        s.live = self.live.isChecked()
        s.intent_backend = self.intent.currentText()
        s.wake_words = [w.strip() for w in self.wake.text().split(",") if w.strip()]
        s.claude_daily_limit = self.limit.value()
        s.hide_password_apps = self.hide_passwords.isChecked()
        s.private_apps = [a.strip() for a in self.private.text().split(",") if a.strip()]
        s.guide_only = self.guide.isChecked()
        s.pause_when_user_moves = self.pause.isChecked()
        s.screenshot_max_edge = self.edge.value()
        if self.login.isEnabled() and not is_portable():
            from . import autostart
            try:
                if self.login.isChecked() != autostart.is_enabled():
                    autostart.set_enabled(self.login.isChecked())
            except Exception:
                pass
        s.custom_instructions = self.custom.toPlainText()
        s.save()


class LearnedDialog(QDialog):
    """Shows what OpenDive has learned, and lets you delete any of it."""

    def __init__(self, memory, base_threshold: float, parent=None):
        from PySide6.QtWidgets import QListWidget, QListWidgetItem
        super().__init__(parent)
        self.setWindowTitle("What OpenDive has learned")
        self.resize(560, 460)
        self.memory = memory
        lay = QVBoxLayout(self)
        ex = memory.data["intent_examples"]
        n_for = sum(1 for e in ex if e["addressed"])
        self.summary = QLabel(
            f"Listening filter: {len(ex)} corrections remembered ({n_for} meant for me, {len(ex) - n_for} not). "
            f"Confidence needed right now: {int(memory.threshold(base_threshold) * 100)}%. "
            f"Requests remembered to predict what you'll ask: {len(memory.data['requests'])}.")
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        lay.addWidget(QLabel("Lessons for doing tasks (select one and press Delete to remove it):"))
        self.list = QListWidget()
        for l in sorted(memory.data["lessons"], key=lambda l: -l.get("score", 1)):
            item = QListWidgetItem(f"{l['text']}   (\u2605{l.get('score', 1)})")
            item.setData(Qt.UserRole, l["text"])
            self.list.addItem(item)
        lay.addWidget(self.list, 1)
        row = QHBoxLayout()
        delete = QPushButton("Delete lesson")
        reset = QPushButton("Forget everything")
        close = QPushButton("Close")
        row.addWidget(delete)
        row.addWidget(reset)
        row.addStretch(1)
        row.addWidget(close)
        lay.addLayout(row)
        delete.clicked.connect(self._delete)
        reset.clicked.connect(self._reset)
        close.clicked.connect(self.accept)

    def _delete(self):
        item = self.list.currentItem()
        if item:
            self.memory.delete_lesson(item.data(Qt.UserRole))
            self.list.takeItem(self.list.row(item))

    def _reset(self):
        from PySide6.QtWidgets import QMessageBox
        if QMessageBox.question(self, "Forget everything?",
                                "Delete all lessons, listening corrections and remembered requests? This can't be undone.") \
                == QMessageBox.Yes:
            self.memory.reset()
            self.list.clear()
            self.summary.setText("Everything forgotten.")


class FavoritesDialog(QDialog):
    """Pick your favorite app for each kind of task."""

    NONE = "(no preference)"

    def __init__(self, settings, parent=None):
        from PySide6.QtWidgets import QScrollArea
        from .apps import CATEGORIES, installed_apps, suggestions
        super().__init__(parent)
        self.setWindowTitle("Favorite apps")
        self.resize(520, 640)
        self.s = settings
        outer = QVBoxLayout(self)
        intro = QLabel("When you ask for something like \u201csend an email\u201d, OpenDive uses the app you pick "
                       "here. Pick from the list or type any app name.")
        intro.setWordWrap(True)
        outer.addWidget(intro)
        area = QScrollArea()
        area.setWidgetResizable(True)
        inner = QWidget()
        form = QFormLayout(inner)
        area.setWidget(inner)
        outer.addWidget(area, 1)
        installed = installed_apps()
        installed_lower = {a.lower() for a in installed}
        self.combos = {}
        for key, label, what, _m, _w in CATEGORIES:
            cb = QComboBox()
            cb.setEditable(True)
            sugg = suggestions(key)
            # suggestions that are installed (or web apps) first, then everything else installed
            first = [a for a in sugg if a.lower() in installed_lower or "(in browser)" in a]
            rest = [a for a in sugg if a not in first]
            cb.addItem(self.NONE)
            cb.addItems(first + rest)
            if installed:
                cb.insertSeparator(cb.count())
                cb.addItems([a for a in installed if a not in sugg])
            cb.setCurrentText(settings.favorite_apps.get(key) or self.NONE)
            cb.setToolTip(what)
            form.addRow(label, cb)
            self.combos[key] = cb
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        outer.addWidget(bb)

    def apply(self):
        fav = {}
        for key, cb in self.combos.items():
            v = cb.currentText().strip()
            if v and v != self.NONE:
                fav[key] = v
        self.s.favorite_apps = fav
        self.s.save()


class WelcomeDialog(QDialog):
    """First-run setup: pick a brain, sign in, permissions, start at login."""
    open_favorites = Signal()

    def __init__(self, settings, hotkey: str, parent=None):
        super().__init__(parent)
        self.s = settings
        self.setWindowTitle("Welcome to OpenDive")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        title = QLabel("<h2>Welcome to OpenDive</h2>")
        lay.addWidget(title)
        intro = QLabel(
            f"Talk to your computer and it does the clicking. Press <b>{hotkey}</b> or just say "
            "\u201cOpenDive, \u2026\u201d. Press <b>Esc</b> twice to stop it at any time.")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        form = QFormLayout()
        self.backend = QComboBox()
        self.backend.addItem("Claude (most capable, needs an Anthropic account)", "claude")
        self.backend.addItem("Local model in LM Studio (private, free)", "local")
        self.backend.addItem("Automatic (Claude if signed in, otherwise local)", "auto")
        idx = max(0, self.backend.findData(settings.backend))
        self.backend.setCurrentIndex(idx)
        form.addRow("Brain", self.backend)
        self.key = QLineEdit(settings.anthropic_api_key)
        self.key.setEchoMode(QLineEdit.Password)
        self.key.setPlaceholderText("Claude API key (or leave empty if you used `ant auth login`)")
        form.addRow("Claude key", self.key)
        from .config import is_portable
        self.login = QCheckBox("Start OpenDive when I log in")
        self.login.setChecked(True)
        form.addRow("", self.login)
        self.login.setHidden(is_portable())
        if is_portable():
            note = QLabel("This is the portable version. Your key and everything else is saved in the "
                          "<b>Data</b> folder next to OpenDive, as plain text. Anyone who gets that folder "
                          "can use your key.")
            note.setWordWrap(True)
            form.addRow("", note)
        lay.addLayout(form)

        if sys.platform == "darwin":
            perm = QLabel("macOS will ask for <b>Screen Recording</b>, <b>Accessibility</b>, <b>Input "
                          "Monitoring</b> and <b>Microphone</b>. Allow them in System Settings \u2192 Privacy "
                          "&amp; Security, then quit and reopen OpenDive from the menu-bar icon.")
            perm.setWordWrap(True)
            lay.addWidget(perm)
        local = QLabel("For the local brain: install LM Studio, download <b>Qwen3.5-35B-A3B</b> (MLX 4-bit on a "
                       "Mac), and start its server. OpenDive finds it at http://localhost:1234.")
        local.setWordWrap(True)
        lay.addWidget(local)

        row = QHBoxLayout()
        fav = QPushButton("Pick favorite apps\u2026")
        fav.clicked.connect(self.open_favorites.emit)
        start = QPushButton("Start using OpenDive")
        start.setDefault(True)
        start.clicked.connect(self.accept)
        row.addWidget(fav)
        row.addStretch(1)
        row.addWidget(start)
        lay.addLayout(row)

    def apply(self):
        self.s.backend = self.backend.currentData()
        self.s.anthropic_api_key = self.key.text().strip()
        self.s.first_run_done = True
        self.s.save()
        from .config import is_portable
        if is_portable():
            return
        from . import autostart
        try:
            autostart.set_enabled(self.login.isChecked())
        except Exception:
            pass
