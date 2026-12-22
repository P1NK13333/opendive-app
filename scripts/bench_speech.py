"""Times the bundled speech model on sentences spoken by the Mac's own voice, and checks what it hears.

    python scripts/fetch_models.py && python scripts/bench_speech.py
"""
import re
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from opendive.resources import bundled_whisper  # noqa: E402
from opendive.voice import RATE, Transcriber  # noqa: E402

SENTENCES = [
    "Open my mail",
    "Scroll down",
    "Open my mail and find the invoice from Ann",
    "Search the web for a train from Brussels to Ghent tomorrow morning",
    "Reply to Tom that I will be there at ten and add it to my calendar",
    "Open the calendar and move the meeting with Peter to Thursday at three",
]


def speak(text: str) -> np.ndarray:
    with tempfile.TemporaryDirectory() as d:
        f = f"{d}/a.wav"
        subprocess.run(["say", "-o", f, f"--data-format=LEI16@{RATE}", text], check=True)
        with wave.open(f) as w:
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return pcm.astype(np.float32) / 32768


def words(t: str) -> list[str]:
    t = re.sub(r"[^\w\s]", "", t.lower())
    for digit, name in (("10", "ten"), ("3", "three")):
        t = re.sub(rf"\b{digit}\b", name, t)
    return t.split()


def wrong(said: str, heard: str) -> int:
    """Word errors (edit distance)."""
    a, b = words(said), words(heard)
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (x != y))
    return row[-1]


def main() -> int:
    from faster_whisper import WhisperModel
    clips = [(s, speak(s)) for s in SENTENCES]
    plain = WhisperModel(bundled_whisper("base"), device="auto", compute_type="int8")
    ours = Transcriber("base")

    def before(a):
        segs, _ = plain.transcribe(a, language=None, beam_size=1, vad_filter=True, condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segs)
    errors = {}
    warm_up = speak("Testing, one two three")
    for name, fn in (("library as is", before), ("final", ours.transcribe),
                     ("draft", lambda a: ours.transcribe(a, draft=True))):
        fn(warm_up)   # loads the model
        times, errors[name] = [], 0
        for said, audio in clips:
            t = time.perf_counter()
            heard = fn(audio)
            times.append(time.perf_counter() - t)
            errors[name] += wrong(said, heard)
            print(f"  {times[-1]:.2f}s  {heard}")
        print(f"{name}: {np.mean(times):.2f}s on average, {errors[name]} word errors", flush=True)
    try:    # the Mac's graphics chip, which the library calls experimental: not used by the app, only watched
        gpu = WhisperModel(bundled_whisper("base"), device="mps", compute_type="default")
        for said, audio in [("", warm_up)] + clips:
            t = time.perf_counter()
            segs, _ = gpu.transcribe(audio, language="en", beam_size=1, vad_filter=True, without_timestamps=True)
            heard = " ".join(s.text.strip() for s in segs)
            print(f"  graphics chip: {time.perf_counter() - t:.2f}s  {heard}", flush=True)
    except Exception as e:
        print("graphics chip: not available:", e)
    return int(errors["final"] > errors["library as is"] + 1)


if __name__ == "__main__":
    sys.exit(main())
