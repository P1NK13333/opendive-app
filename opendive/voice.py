"""Local speech: microphone recording, Whisper transcription, and spoken replies.

Everything here runs on your machine; no audio leaves it.
"""
from __future__ import annotations

import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable, Optional

import numpy as np

RATE = 16000


FIRST_PARTIAL = 0.6     # s of speech before the first guess at what is being said
PAUSE = 0.3             # s of quiet after which the words so far are looked at again
PARTIAL_MAX = 25.0      # s; longer speech is no longer followed live
DRAFT_WINDOW = 1500     # frames of 10 ms Whisper looks at for a draft, instead of 3000
CONTINUE_WITHIN = 1.5   # s after an early end in which more speech belongs to the same request


class LiveSpeech:
    """Feeds speech to the anticipator while it is still going on, one chunk at a time."""

    def __init__(self, anticipator, direct: bool = False):
        self.a = anticipator
        self.utt = anticipator.begin(direct)
        self._spoken = 0.0
        self._next = FIRST_PARTIAL
        self._mark = 0
        self._paused_at = None

    def add(self, chunks: list, loud: bool, quiet: float, seconds: float) -> None:
        if loud:
            self._mark = len(chunks)
            self._spoken += seconds
        if len(chunks) * seconds > PARTIAL_MAX:
            return
        if not loud and quiet >= PAUSE - 1e-6 and self._paused_at != self._mark:
            self._paused_at = self._mark
            self.a.partial(self.utt, np.concatenate(chunks), self._mark, True)
        elif loud and self._spoken >= self._next - 1e-6:
            self._next = self._spoken + self.a.pace()
            self.a.partial(self.utt, np.concatenate(chunks), self._mark, False)

    def complete(self) -> bool:
        return self.a.is_complete(self.utt, self._mark)

    def end(self):
        self.utt.mark = self._mark
        return self.utt

    def drop(self) -> None:
        self.a.cancel(self.utt)


class Recorder:
    """Records from the default mic until stop() or until the speaker goes quiet."""

    def __init__(self, on_level: Callable[[float], None] = lambda v: None,
                 on_auto_stop: Callable[[], None] = lambda: None,
                 silence_seconds: float = 1.3, max_seconds: float = 60.0, early_silence: float = 0.6):
        self.on_level = on_level
        self.on_auto_stop = on_auto_stop
        self.silence_seconds = silence_seconds
        self.max_seconds = max_seconds
        self._chunks: list[np.ndarray] = []
        self._stream = None
        self._started = 0.0
        self._heard_speech = False
        self._quiet_since: Optional[float] = None
        self._noise_floor = 0.004
        self.recording = False
        self.early_silence = early_silence
        self.anticipator = None        # set to have speech understood while it's being spoken
        self.may_end_early = False     # only when something else catches the rest if we were too quick
        self.ended_early = False
        self.live: Optional[LiveSpeech] = None

    def start(self) -> None:
        import sounddevice as sd
        self._chunks = []
        self._heard_speech = False
        self._quiet_since = None
        self._started = time.monotonic()
        self.ended_early = False
        self.live = LiveSpeech(self.anticipator, direct=True) if self.anticipator else None
        self.recording = True
        self._stream = sd.InputStream(samplerate=RATE, channels=1, dtype="float32",
                                      blocksize=1600, callback=self._callback)
        self._stream.start()

    def _callback(self, indata, frames, t, status):
        if not self.recording:
            return
        chunk = indata[:, 0].copy()
        self._chunks.append(chunk)
        live = self.live
        rms = float(np.sqrt(np.mean(chunk ** 2)) + 1e-9)
        self.on_level(min(1.0, rms * 12))
        now = time.monotonic()
        elapsed = now - self._started
        if elapsed < 0.5:
            self._noise_floor = max(self._noise_floor, rms * 1.5)
            return
        speaking = rms > max(0.01, self._noise_floor * 2.0)
        if speaking:
            self._heard_speech = True
            self._quiet_since = None
        elif self._heard_speech:
            self._quiet_since = self._quiet_since or now
            quiet = now - self._quiet_since
            early = (self.may_end_early and quiet > self.early_silence
                     and live is not None and live.complete())
            if quiet > self.silence_seconds or early:
                self.ended_early = quiet <= self.silence_seconds
                self.recording = False
                threading.Thread(target=self.on_auto_stop, daemon=True).start()
        if live is not None and self.recording and self._heard_speech:
            live.add(self._chunks, speaking, 0.0 if speaking else now - self._quiet_since, len(chunk) / RATE)
        if elapsed > self.max_seconds:
            self.recording = False
            threading.Thread(target=self.on_auto_stop, daemon=True).start()

    def stop(self) -> np.ndarray:
        self.recording = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if not self._chunks:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(self._chunks)


def _fast_whisper(source: str, threads: int):
    """faster-whisper, minus work that isn't needed for short sentences."""
    from faster_whisper import WhisperModel

    class FastWhisper(WhisperModel):
        """Whisper always looks at a 30 s window. With the language on automatic, the library works through
        that window twice (to find the language, then to write the words): the second time reuses the first."""
        window = None      # frames (10 ms) to look at instead of all 30 s, for quick drafts
        _seen = None

        def encode(self, features):
            if self.window and features.ndim == 2:
                features = np.ascontiguousarray(features[:, :self.window])
            seen = self._seen
            # the two passes cut the sound off one frame (10 ms) apart
            if (seen is not None and seen[0].shape == features.shape
                    and np.count_nonzero(np.any(seen[0] != features, axis=-2)) <= 1):
                return seen[1]
            out = super().encode(features)
            self._seen = (features.copy(), out)
            return out

    # int8 on CPU is fast on both Apple Silicon and typical Windows laptops
    return FastWhisper(source, device="auto", compute_type="int8", cpu_threads=threads)


def whisper_threads() -> int:
    """The library uses 4; more helps on bigger machines, as long as the rest of the computer keeps some."""
    return min(8, max(4, (os.cpu_count() or 4) // 2))


class Transcriber:
    """faster-whisper, loaded on first use (downloads the model once)."""

    def __init__(self, model: str = "base", language: str = ""):
        self.model_name = model
        self.language = language or None
        self._model = None
        self._lock = threading.Lock()

    def _load(self):
        if self._model is None:
            from .resources import bundled_whisper
            # the installer ships the default model, so speech works offline from the first run;
            # other sizes download once into the user's cache
            self._model = _fast_whisper(bundled_whisper(self.model_name) or self.model_name, whisper_threads())
        return self._model

    def warm_up(self) -> None:
        threading.Thread(target=lambda: self._safe_load(), daemon=True).start()

    def _safe_load(self):
        try:
            with self._lock:
                self._load()
        except Exception:
            pass

    def transcribe(self, audio: np.ndarray, draft: bool = False) -> str:
        """`draft`: the speaker is mid-sentence and this will be looked at again, so speed comes first."""
        if audio.size < RATE * 0.3:
            return ""
        with self._lock:
            model = self._load()
            seconds = audio.size / RATE
            model.window = DRAFT_WINDOW if draft and seconds < DRAFT_WINDOW / 100 - 1 else None
            segments, _ = model.transcribe(
                audio, language=self.language, beam_size=1, vad_filter=True, condition_on_previous_text=False,
                without_timestamps=seconds < 28,
                # the slow retries for unclear audio are only worth it for words that count
                **({"temperature": 0.0} if draft else {}))
            return " ".join(s.text.strip() for s in segments).strip()


class Speaker:
    """Speaks replies with the OS voice (macOS `say`, Windows SAPI via pyttsx3)."""

    def __init__(self, on_speaking: Callable[[bool], None] = lambda b: None):
        self._q: "queue.Queue[Optional[str]]" = queue.Queue()
        self._proc: Optional[subprocess.Popen] = None
        self._engine = None
        self.on_speaking = on_speaking   # lets the always-on listener mute itself
        self.speaking = False
        threading.Thread(target=self._loop, daemon=True).start()

    def say(self, text: str) -> None:
        if text.strip():
            self._q.put(text)

    def stop(self) -> None:
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
        if self._engine is not None:
            try:
                self._engine.stop()
            except Exception:
                pass

    def _loop(self):
        while True:
            text = self._q.get()
            if text is None:
                return
            self.speaking = True
            self.on_speaking(True)
            try:
                if sys.platform == "darwin":
                    self._proc = subprocess.Popen(["say", text])
                    self._proc.wait()
                elif sys.platform == "win32":
                    if self._engine is None:
                        import pyttsx3
                        self._engine = pyttsx3.init()
                    self._engine.say(text)
                    self._engine.runAndWait()
                elif shutil.which("espeak-ng") or shutil.which("espeak"):
                    self._proc = subprocess.Popen([shutil.which("espeak-ng") or "espeak", text])
                    self._proc.wait()
            except Exception:
                pass
            finally:
                if self._q.empty():
                    time.sleep(0.4)   # let the room echo die down before listening again
                    self.speaking = False
                    self.on_speaking(False)


class ContinuousListener:
    """Always-on microphone that cuts speech into utterances with a simple energy VAD.

    Audio never leaves the machine here; each finished utterance goes to on_utterance(audio).
    While `muted` is set (e.g. OpenDive is speaking) incoming audio is dropped so it never
    hears itself.

    With an `anticipator`, speech is also handed over while it's still going on, and
    on_utterance(audio, utterance) gets what was understood so far.
    """

    def __init__(self, on_utterance: Callable[[np.ndarray], None],
                 on_level: Callable[[float], None] = lambda v: None,
                 end_silence: float = 0.8, min_speech: float = 0.35, max_seconds: float = 30.0,
                 early_silence: float = 0.45):
        self.on_utterance = on_utterance
        self.on_level = on_level
        self.end_silence = end_silence
        self.min_speech = min_speech
        self.max_seconds = max_seconds
        self.muted = threading.Event()
        self._stream = None
        self._q: "queue.Queue[np.ndarray]" = queue.Queue()
        self._running = False
        self._noise = 0.004
        self.early_silence = early_silence
        self.anticipator = None
        self._continue_for = 0.0    # s left in which new speech continues the last request

    def expect_continuation(self) -> None:
        """A request was just ended early: speech right after it belongs to it."""
        self._continue_for = CONTINUE_WITHIN

    def start(self) -> None:
        import sounddevice as sd
        self._running = True
        self._stream = sd.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=1600,
                                      callback=lambda indata, f, t, s: self._q.put(indata[:, 0].copy()))
        self._stream.start()
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self) -> None:
        self._running = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def feed(self, chunk: np.ndarray) -> None:
        """For tests: push audio as if it came from the mic."""
        self._q.put(chunk)

    def _loop(self) -> None:
        self.process(lambda: self._q.get(timeout=0.5) if self._running else None)

    def process(self, next_chunk: Callable[[], Optional[np.ndarray]]) -> None:
        chunk_s = 0.1
        pre: list[np.ndarray] = []          # ~0.3 s of audio before speech starts
        speech: list[np.ndarray] = []
        voiced = 0.0
        quiet = 0.0
        live: Optional[LiveSpeech] = None
        while True:
            try:
                chunk = next_chunk()
            except queue.Empty:
                continue
            if chunk is None:
                return
            chunk_s = len(chunk) / RATE
            if self.muted.is_set():
                if live is not None:
                    live.drop()
                    live = None
                pre, speech, voiced, quiet = [], [], 0.0, 0.0
                continue
            rms = float(np.sqrt(np.mean(chunk ** 2)) + 1e-9)
            self.on_level(min(1.0, rms * 12))
            loud = rms > max(0.012, self._noise * 2.5)
            if not speech:
                if loud:
                    speech = pre + [chunk]
                    voiced, quiet = chunk_s, 0.0
                    if self.anticipator is not None:
                        live = LiveSpeech(self.anticipator)
                        live.utt.continuation = self._continue_for > 0
                        live.add(speech, True, 0.0, chunk_s)
                    self._continue_for = 0.0
                else:
                    self._continue_for = max(0.0, self._continue_for - chunk_s)
                    # slowly track the room's noise floor while nobody talks
                    self._noise = 0.98 * self._noise + 0.02 * rms
                    pre = (pre + [chunk])[-3:]
                continue
            speech.append(chunk)
            if loud:
                voiced += chunk_s
                quiet = 0.0
            else:
                quiet += chunk_s
            if live is not None:
                live.add(speech, loud, quiet, chunk_s)
            total = len(speech) * chunk_s
            early = live is not None and self.early_silence <= quiet < self.end_silence and live.complete()
            if early:
                self.expect_continuation()
            if early or quiet >= self.end_silence or total >= self.max_seconds:
                if voiced >= self.min_speech:
                    audio = np.concatenate(speech)
                    args = (audio,) if live is None else (audio, live.end())
                    threading.Thread(target=self.on_utterance, args=args, daemon=True).start()
                elif live is not None:
                    live.drop()
                live = None
                pre, speech, voiced, quiet = [], [], 0.0, 0.0
