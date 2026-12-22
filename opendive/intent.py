"""Decides whether something overheard is meant for OpenDive or is background conversation.

Order of checks:
1. Fast rules: a wake word ("OpenDive", "hey dive", "computer") or "stop" while working.
2. A reasoning step by a language model that sees the last few things said, whether a task is
   running and what OpenDive last said, and returns {addressed, confidence, instruction}.
   By default this runs on the local model, so overheard conversation never leaves the machine.
"""
from __future__ import annotations

import json
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

import httpx

from .brains.local_brain import extract_json

FILLER = {"uh huh", "mm hmm", "okay", "ok", "yeah", "right", "thanks", "thank you", "sure", "cool",
          "oh", "hmm", "yes", "no", "alright", "all right", "okay okay", "i see"}
NOT_FOR_YOU = re.compile(r"\b(not (talking )?(to|for) you|wasn'?t (talking )?(to|for) you|that wasn'?t for you|"
                         r"i wasn'?t talking to you|ignore that|not you)\b", re.I)
STOP_WORDS = {"stop", "cancel", "stop it", "stop that", "abort", "never mind", "nevermind", "wait stop"}

PROMPT = """You are the attention filter for OpenDive, a voice assistant that controls the user's computer.
The microphone is always on, so it overhears everything: phone calls, people talking to each other,
TV, the user thinking aloud, and genuine requests to the assistant.

Decide whether the LATEST utterance is addressed to the assistant as something to do or answer.

Signs it IS for the assistant: imperative about the computer or apps ("open my mail", "scroll down",
"reply to Ann saying yes"), a question about what's on screen, the assistant's name, a follow-up shortly
after the assistant spoke, or a correction while it is working ("no, the other one").
Signs it is NOT: talking about the assistant in third person, addressing another person by name,
narrating, chit-chat, half sentences, filler ("uh huh", "okay"), media audio, or anything said in the
middle of an ongoing conversation between people.
When unsure, say not addressed: a missed request costs a repeat, a false trigger clicks things.

Reply with JSON only:
{"addressed": true|false, "confidence": 0.0-1.0, "instruction": "only when it needs context to be
understood ('it', 'that one'): the request rewritten as a clear standalone instruction. Otherwise empty"}"""

ANTICIPATE = """

EXCEPTION for this request: the LATEST utterance was cut off while the person may still be talking, so
don't reject it only for being unfinished. Judge what is there, and predict how the sentence ends.
Reply with JSON only:
{"addressed": true|false, "confidence": 0.0-1.0, "instruction": "as above", "complete": true if it is already a full request that needs nothing more,
"predicted": "if not complete: the whole sentence as the person will most likely finish it, starting with
exactly the words already said; empty if you can't tell", "predicted_confidence": 0.0-1.0}
Only predict names, places or message content if the context makes them clear."""

SCHEMA = {
    "type": "object",
    "properties": {
        "addressed": {"type": "boolean"},
        "confidence": {"type": "number"},
        "instruction": {"type": "string"},
    },
    "required": ["addressed", "confidence", "instruction"],
    "additionalProperties": False,
}


ANTICIPATE_SCHEMA = {
    **SCHEMA,
    "properties": {
        **SCHEMA["properties"],
        "complete": {"type": "boolean"},
        "predicted": {"type": "string"},
        "predicted_confidence": {"type": "number"},
    },
    "required": SCHEMA["required"] + ["complete", "predicted", "predicted_confidence"],
}


@dataclass
class Decision:
    kind: str            # "command", "stop", "ignore"
    instruction: str = ""
    confidence: float = 0.0
    reason: str = ""


@dataclass
class Guess:
    """The filter's view of a sentence that may not be finished yet."""
    decision: Decision
    complete: bool = False
    predicted: str = ""
    predicted_confidence: float = 0.0


def _norm(t: str) -> str:
    return re.sub(r"[^\w\s']", "", t.lower()).strip()


class IntentGate:
    def __init__(self, settings, http: httpx.Client | None = None, claude_client=None, memory=None, spending=None):
        self.spending = spending      # what Claude costs, shared with the brain
        self.s = settings
        self.memory = memory
        self.http = http or httpx.Client(timeout=30)
        self._claude = claude_client
        self.recent: deque = deque(maxlen=8)   # (time, speaker, text)
        self.last_assistant_at = 0.0
        self._no_guess_until = 0.0
        self.follow_up: Callable[[str], bool] = lambda text: False     # "a bit more", right after we scrolled

    def note_assistant(self, text: str) -> None:
        self.recent.append((time.monotonic(), "assistant", text))
        self.last_assistant_at = time.monotonic()

    def wake_word(self, text: str) -> str | None:
        """If the utterance starts with a wake word ("OpenDive, open my mail"), return the rest."""
        for w in self.s.wake_words:
            w = w.strip()
            if not w:
                continue
            m = re.match(rf"\W*(?:(?:hey|ok|okay|hi)\W+)?{re.escape(w)}\b\W*(.*)$", text, flags=re.I | re.S)
            if m:
                return m.group(1).strip()
        return None

    def quick(self, text: str, working: bool) -> Decision | None:
        """The rules that need no model. None means the model has to decide."""
        text = text.strip()
        if not text:
            return Decision("ignore", reason="empty")
        n = _norm(text)
        if NOT_FOR_YOU.search(text) and len(n.split()) <= 8:
            return Decision("not_for_you", confidence=1.0, reason="user said it wasn't for me")
        if working and n in STOP_WORDS:
            return Decision("stop", confidence=1.0, reason="stop word")
        ww = self.wake_word(text)
        if ww is not None:
            if working and _norm(ww) in STOP_WORDS:
                return Decision("stop", confidence=1.0, reason="wake word + stop")
            if ww:
                return Decision("command", ww, 1.0, "wake word")
            return Decision("ignore", reason="wake word only")  # just the name: wait for more
        if self.follow_up(text):
            return Decision("command", text, 1.0, "follow-up")
        if len(n.split()) < 2 or n in FILLER:
            return Decision("ignore", reason="too short / filler")
        return None

    def decide(self, text: str, working: bool, early: Callable[[], Decision | None] = lambda: None,
               continuation: bool = False) -> Decision:
        """`early` returns a verdict on these same words reached while they were being spoken.
        `continuation`: the user carried on right after a request we thought was finished."""
        text = text.strip()
        now = time.monotonic()
        d = self.quick(text, working)
        if text and (d is None or d.kind not in ("not_for_you", "stop")):
            self.recent.append((now, "heard", text))
        if d is not None:
            return d
        if continuation:
            return Decision("command", text, 1.0, "continuation")
        d = early()
        if d is not None:
            return d
        try:
            return self._verdict(self._ask_model(text, working, now), text)
        except Exception as e:
            return Decision("ignore", reason=f"filter unavailable: {type(e).__name__}")

    def _verdict(self, d: dict, text: str) -> Decision:
        addressed = bool(d.get("addressed"))
        conf = float(d.get("confidence") or 0)
        instr = str(d.get("instruction") or text).strip() or text
        threshold = self.memory.threshold(self.s.intent_threshold) if self.memory else self.s.intent_threshold
        if addressed and conf >= threshold:
            return Decision("command", instr, conf, str(d.get("reason", "")))
        return Decision("ignore", confidence=conf, reason=str(d.get("reason", "")))

    def anticipate(self, text: str, working: bool, trusted: bool, habits: list[str]) -> Guess | None:
        """Judge and complete a sentence that is still being spoken. None when no model answers."""
        now = time.monotonic()
        if now < self._no_guess_until:
            return None
        ctx = self._context(text, working, now, latest_noted=False)
        if habits:
            ctx += "\nThis user's earlier requests that start the same way: " + json.dumps(habits, ensure_ascii=False)
        if trusted:
            ctx += "\nThe person pressed the talk key or said the assistant's name, so it IS addressed to it."
        try:
            d = self._ask(PROMPT + ANTICIPATE, ctx, ANTICIPATE_SCHEMA)
        except Exception:
            self._no_guess_until = time.monotonic() + 30   # e.g. LM Studio isn't running
            return None
        return Guess(self._verdict(d, text), bool(d.get("complete")), str(d.get("predicted") or "").strip(),
                     float(d.get("predicted_confidence") or 0))

    # ---- model -------------------------------------------------------------
    def _context(self, text: str, working: bool, now: float, latest_noted: bool = True) -> str:
        lines = []
        recent = list(self.recent)
        for t, who, said in recent[:-1] if latest_noted else recent:
            lines.append(f"[{int(now - t)}s ago] {'ASSISTANT' if who == 'assistant' else 'overheard'}: {said}")
        since = now - self.last_assistant_at if self.last_assistant_at else None
        precedents = ""
        if self.memory:
            ex = self.memory.similar_examples(text)
            if ex:
                precedents = ("This user's past corrections (most similar first). Follow them for "
                              "sentences like these:\n" + "\n".join(
                                  f"- \"{e['text']}\" -> {'FOR the assistant' if e['addressed'] else 'NOT for the assistant'}"
                                  for e in ex) + "\n\n")
        return (
            precedents
            + ("Recent audio:\n" + "\n".join(lines) + "\n\n" if lines else "")
            + f"Assistant is {'currently working on a task' if working else 'idle'}."
            + (f" It last spoke {int(since)}s ago." if since is not None and since < 120 else "")
            + f"\n\nLATEST utterance: \"{text}\""
        )

    def _ask_model(self, text: str, working: bool, now: float) -> dict:
        return self._ask(PROMPT, self._context(text, working, now), SCHEMA)

    def _ask(self, prompt: str, ctx: str, schema: dict) -> dict:
        if self.s.intent_backend == "claude":
            return self._ask_claude(prompt, ctx, schema)
        return self._ask_local(prompt, ctx)

    def _ask_local(self, prompt: str, ctx: str) -> dict:
        s = self.s
        body = {
            "model": s.local_model,
            "temperature": 0,
            "max_tokens": 200,
            "messages": [{"role": "system", "content": prompt}, {"role": "user", "content": ctx}],
            "chat_template_kwargs": {"enable_thinking": False},
        }
        r = self.http.post(f"{s.local_base_url.rstrip('/')}/chat/completions", json=body,
                           headers={"Authorization": f"Bearer {s.local_api_key}"})
        r.raise_for_status()
        msg = r.json()["choices"][0]["message"]
        return extract_json(msg.get("content") or "")

    def _ask_claude(self, prompt: str, ctx: str, schema: dict) -> dict:
        if self._claude is None:
            from .brains.base import claude_client
            self._claude = claude_client(self.s)
        if self.spending:
            self.spending.check(self.s.claude_daily_limit)
        resp = self._claude.messages.create(
            model=self.s.intent_claude_model,
            max_tokens=1000,
            system=prompt,
            messages=[{"role": "user", "content": ctx}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        )
        if self.spending:
            from .spending import cost_of
            self.spending.add(cost_of(self.s.intent_claude_model, getattr(resp, "usage", None)))
        if resp.stop_reason == "refusal":
            return {"addressed": False, "confidence": 0}
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        return json.loads(text)
