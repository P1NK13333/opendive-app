"""Works out what you're going to ask while you're still talking.

While you speak, the words so far are transcribed two or three times a second. From them (and from what you
usually ask) OpenDive decides whether this is for it, how the sentence will probably end, and asks
the brain for its first step. When you stop, the real words are compared with that guess:

* same request: the decision and the first step are already there, so it starts right away;
* something else: the guess is thrown away and your actual words are handled as usual.

With `on_live` set it goes further: as soon as the words so far are a clear step, the task starts, and
later words are passed on to it while it runs (see talk.py).

Nothing here itself clicks, types, or speaks. Overheard speech only reaches the brain after the listening
filter has accepted it, exactly as without anticipation.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from .intent import Decision
from .talk import Talk, before_joint, clear_part, looks_like_request, request_key, unfinished

log = logging.getLogger("opendive.anticipate")

MAX_PLANS = 3            # first steps prepared per utterance, to bound cost
LIVE_PLANS = 2           # of which this many are kept going at once
MAX_MIDWAY = 3           # guesses made while the words are still flowing; pauses always get one
PREDICT_CONFIDENCE = 0.7
WAIT_FOR_GUESS = 8.0     # s; a decision already being made for these exact words beats a new one

@dataclass
class _Guessing:
    key: str
    done: threading.Event


class Utterance:
    """One stretch of speech, from its first sound until it is acted on or ignored."""

    def __init__(self, direct: bool):
        self.direct = direct                # push-to-talk: certainly meant for us
        self.mark: Any = None               # position of the last sound, set when the speech ends
        self.continuation = False           # the user carried on right after we thought they were done
        self.closed = False
        self.background = False
        self.heard: dict[Any, str] = {}     # transcripts of everything up to a pause
        self.hearing: Any = None
        self.decisions: dict[str, Decision] = {}
        self.guessed: set[str] = set()
        self.guessing: Optional[_Guessing] = None
        self.plans: dict[str, Any] = {}
        self.expects: dict[str, str] = {}   # plan -> the spoken sentence it stands for
        self.planned = 0
        self.midway = 0
        self.complete: set[Any] = set()
        self.last_key = ""
        self.ended = 0.0
        self.named = False                  # it began with the wake word
        self.accepted = False               # the filter took an earlier part of this sentence
        self.talk = None                    # set once a task runs on it (see talk.py)


class _Latest:
    """A worker thread that only ever does the newest job; older waiting ones are dropped."""

    def __init__(self, name: str, fn: Callable):
        self.fn = fn
        self._cv = threading.Condition()
        self._job = None
        threading.Thread(target=self._loop, name=name, daemon=True).start()

    def put(self, *job) -> None:
        with self._cv:
            self._job = job
            self._cv.notify()

    def _loop(self):
        while True:
            with self._cv:
                while self._job is None:
                    self._cv.wait()
                job, self._job = self._job, None
            try:
                self.fn(*job)
            except Exception as e:   # a failed guess only costs the head start
                log.info("anticipation failed: %s", type(e).__name__)


class Anticipator:
    def __init__(self, transcribe: Callable[[Any], str], gate, memory,
                 prepare: Callable[[str], Any], working: Callable[[], bool],
                 on_guess: Callable[[str, str], None] = lambda said, rest: None,
                 shared_model: Callable[[], bool] = lambda: False,
                 on_live: Optional[Callable[[Utterance, str], None]] = None,
                 on_stop: Callable[[], None] = lambda: None,
                 opens_app: Callable[[str], bool] = lambda request: False,
                 draft: Optional[Callable[[Any], str]] = None,
                 exact: Callable[[str], bool] = lambda request: False):
        self.transcribe = transcribe
        self.draft = draft or transcribe    # quicker, for words that will be looked at again
        self._hearing_takes = 0.4           # s, recently
        self.gate = gate
        self.memory = memory
        self.prepare = prepare              # request -> Prepared, or None when it can't start now
        self.working = working
        self.on_guess = on_guess
        self.shared_model = shared_model    # filter and brain use the same local server
        self.on_live = on_live              # (utterance, request): start on it now
        self.on_stop = on_stop
        self.exact = exact                  # is this a whole command that needs no model?
        self.opens_app = opens_app          # is this just "open <installed app>"?
        self._cv = threading.Condition()
        self._ears = _Latest("opendive-ears", self._hear)
        self._mind = _Latest("opendive-mind", self._think)

    # ---- called by the microphone code (must return quickly) -----------------
    def begin(self, direct: bool = False) -> Utterance:
        return Utterance(direct)

    def partial(self, utt: Utterance, audio, mark, paused: bool) -> None:
        """More was said. `mark` identifies the last sound in it; `paused`: it's been quiet since."""
        if utt.closed or (utt.background and not paused):
            return
        self._ears.put(utt, audio, mark, paused)

    def pace(self) -> float:
        """How many seconds of speech to leave between two looks: short on a fast computer."""
        return min(0.6, max(0.3, 1.5 * self._hearing_takes))

    def is_complete(self, utt: Utterance, mark) -> bool:
        """The sentence up to `mark` is a finished request, so there's no need to wait out the silence."""
        return mark in utt.complete

    def cancel(self, utt: Optional[Utterance]) -> None:
        if utt is None:
            return
        with self._cv:
            utt.closed = True
            plans, utt.plans = list(utt.plans.values()), {}
        talk = utt.talk
        if talk is not None:
            talk.finish()
        for p in plans:
            p.cancel()

    # ---- called when the speech has ended --------------------------------------
    def finish(self, utt: Utterance, audio) -> str:
        """The final transcript, reusing the one made during the closing pause when nothing followed."""
        utt.ended = time.monotonic()
        with self._cv:
            utt.closed = True
            self._cv.wait_for(lambda: utt.mark in utt.heard or utt.hearing != utt.mark, timeout=5)
            text = utt.heard.get(utt.mark)
        return self.transcribe(audio) if text is None else text

    def decision(self, utt: Utterance, text: str) -> Optional[Decision]:
        """The filter's verdict on exactly these words, if it was already reached or is on its way."""
        key = request_key(text)
        g = utt.guessing
        if g is not None and g.key == key:
            g.done.wait(WAIT_FOR_GUESS)
        return utt.decisions.get(key)

    def take_plan(self, utt: Optional[Utterance], request: str):
        """The step prepared for this request, if that's what was guessed. Drops all other guesses."""
        if utt is None:
            return None
        with self._cv:
            utt.closed = True
            guessed = utt.planned > 0
            plan = utt.plans.pop(request_key(request), None)
            others, utt.plans = list(utt.plans.values()), {}
        for p in others:
            p.cancel()
        log.info("anticipation: %s", "right" if plan else "wrong, starting over" if guessed else "no guess")
        return plan

    def take_live_plan(self, utt: Utterance, request: str):
        """Like take_plan, for a task that starts while the sentence is still going on."""
        with self._cv:
            plan = utt.plans.pop(request_key(request), None)
            others, utt.plans = list(utt.plans.values()), {}
            utt.expects.clear()
        for p in others:
            p.cancel()
        return plan

    # ---- workers -----------------------------------------------------------------
    def _hear(self, utt: Utterance, audio, mark, paused: bool) -> None:
        with self._cv:
            if utt.closed:
                return
            if paused:
                utt.hearing = mark
        text = None
        try:
            t = time.monotonic()
            text = (self.transcribe if paused else self.draft)(audio)
            self._hearing_takes += 0.3 * (time.monotonic() - t - self._hearing_takes)
        finally:
            with self._cv:
                if paused:
                    utt.hearing = None
                    if text is not None:
                        utt.heard[mark] = text
                self._cv.notify_all()
        key = request_key(text)
        if utt.closed or not key or (key == utt.last_key and not paused):
            return
        utt.last_key = key
        self._consider(utt, text, mark, paused)

    def _consider(self, utt: Utterance, text: str, mark, paused: bool) -> None:
        """The quick part: rules and habits. Hands over to the model for the rest."""
        said, trusted = text.strip(), utt.direct
        if not trusted:
            rule = self.gate.quick(text, self.working())
            if rule is not None:
                if rule.kind == "stop" and paused:
                    self.on_stop()      # no reason to wait until it's certain nothing follows
                if rule.kind != "command":
                    return
                said, trusted = rule.instruction, True   # wake word
                utt.named = True
        if trusted and paused and self.exact(said):
            utt.complete.add(mark)      # "click Save": no need to wait out the silence
        talk = utt.talk
        if talk is not None:
            talk.update(said, paused)
            self._show(utt, said, "")
            return
        self._drop_contradicted(utt, said, paused)
        if (trusted or utt.accepted) and self._start_live(utt, said, paused, said):
            return
        habits = self.memory.requests_starting(said) if len(said.split()) >= 2 else []
        habit = self._habit(habits)
        if not trusted and not habits and not looks_like_request(said):
            utt.background = True    # only look again when they pause
            if not paused:
                return
        if trusted:
            if habit and not habit["full"]:
                self._plan(utt, habit["text"], habit["text"])
                self._show(utt, said, habit["text"])
            else:
                if paused:
                    self._plan(utt, said, said)
                    if habit:
                        utt.complete.add(mark)
                self._show(utt, said, "")
            # On one local server a guess would only queue up in front of the step itself
            if habit or (paused and self.shared_model()):
                return
        if len(said.split()) >= 2:
            self._mind.put(utt, said, mark, paused, trusted, [h["text"] for h in habits[:5]])

    @staticmethod
    def _habit(habits: list[dict]) -> Optional[dict]:
        """The one past request these words almost certainly lead to, if there is one."""
        if not habits or habits[0]["count"] < 2:
            return None
        share = habits[0]["weight"] / sum(h["weight"] for h in habits)
        return habits[0] if share >= 0.6 else None

    def _think(self, utt: Utterance, said: str, mark, paused: bool, trusted: bool, habits: list[str]) -> None:
        key = request_key(said)
        with self._cv:
            if utt.closed or key in utt.guessed:
                return
            if not paused:
                # still on the way to what we already expect, or enough tries: leave the model free
                if utt.midway >= MAX_MIDWAY or any(e.startswith(key) for e in utt.expects.values()):
                    return
                utt.midway += 1
            utt.guessed.add(key)
            utt.guessing = g = _Guessing(key, threading.Event())
        try:
            guess = self.gate.anticipate(said, self.working(), trusted, habits)
            if guess is None:
                return
            if not trusted:
                utt.decisions[key] = guess.decision
        finally:
            g.done.set()
        accepted = trusted or guess.decision.kind == "command"
        if not accepted:
            return
        utt.accepted = True
        if self._start_live(utt, said, paused and guess.complete,
                            said if trusted else guess.decision.instruction):
            return
        predicted = guess.predicted if guess.predicted_confidence >= PREDICT_CONFIDENCE else ""
        if guess.complete:
            if paused:
                utt.complete.add(mark)
            self._plan(utt, said if trusted else guess.decision.instruction, said)
            predicted = ""
        elif predicted:
            if not trusted:
                utt.decisions[request_key(predicted)] = Decision(
                    "command", predicted, guess.decision.confidence, "anticipated")
            self._plan(utt, predicted, predicted)
        self._show(utt, said, predicted)

    def _start_live(self, utt: Utterance, said: str, whole: bool, request: str) -> bool:
        """Start the task on the part that is clear: a step that another one follows, or, at a pause
        (`whole`), everything said so far."""
        if self.on_live is None or self.working():
            return False
        clause = clear_part(said)
        if not clause and self.opens_app(before_joint(said)):
            clause = before_joint(said)     # certain enough without hearing what follows the "and"
        if not clause:
            if not whole or unfinished(said):
                return False
            clause = said
        else:
            request = clause
        with self._cv:
            if utt.closed or utt.talk is not None:
                return utt.talk is not None
            utt.talk = Talk(clause, said)
            utt.talk.paused = whole
        log.info("starting while the user is still talking")
        self._show(utt, said, "")
        self.on_live(utt, request)
        return True

    def _drop_contradicted(self, utt: Utterance, said: str, paused: bool) -> None:
        """The sentence took another turn: stop working on the old guess now, not when it ends."""
        now = request_key(said)
        if not paused:
            now = now.rpartition(" ")[0]   # the last word may be cut off or misheard
        with self._cv:
            wrong = [k for k, e in utt.expects.items() if not e.startswith(now)]
            plans = [utt.plans.pop(k) for k in wrong if k in utt.plans]
            for k in wrong:
                del utt.expects[k]
        for p in plans:
            p.cancel()

    def _plan(self, utt: Utterance, request: str, sentence: str) -> None:
        key = request_key(request)
        old = []
        with self._cv:
            if utt.closed or not key or key in utt.plans or utt.planned >= MAX_PLANS:
                return
            plan = self.prepare(request)
            if plan is None:
                return
            utt.planned += 1
            utt.plans[key] = plan
            utt.expects[key] = request_key(sentence)
            while len(utt.plans) > LIVE_PLANS:
                first = next(iter(utt.plans))
                old.append(utt.plans.pop(first))
                utt.expects.pop(first, None)
        for p in old:
            p.cancel()

    def _show(self, utt: Utterance, said: str, full: str) -> None:
        if utt.closed:
            return
        rest = full[len(said):] if full.lower().startswith(said.lower().rstrip(" .\u2026")) else ""
        self.on_guess(said, rest.strip(" .\u2026"))
