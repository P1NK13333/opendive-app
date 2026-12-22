"""OpenDive's memory: it gets better the more you use it.

Everything is stored locally in memory.json next to the settings file. Two things are learned:

1. The listening filter (is this speech for me?). Every time you correct it, implicitly or
   explicitly, the overheard sentence is saved with the right label. The most similar past
   examples are shown to the filter as precedents, and the confidence it needs is tuned to your
   recent false triggers and misses.
2. Lessons for doing tasks. When a task needed a correction, was stopped, or got a thumbs-down,
   the model writes one or two short lessons ("Use Outlook, not Mail"). Relevant lessons
   are added to its instructions on later tasks; lessons that keep being useful rise to the top.
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
from collections import Counter
from pathlib import Path

from .config import config_dir

MAX_EXAMPLES = 400
MAX_LESSONS = 120
MAX_REQUESTS = 300
_WORD = re.compile(r"[a-zA-Z0-9\u00C0-\u024F']+")


def tokens(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text)]


def similarity(a: str, b: str) -> float:
    """Cosine similarity over word counts. Cheap, local, good enough for short sentences."""
    ca, cb = Counter(tokens(a)), Counter(tokens(b))
    if not ca or not cb:
        return 0.0
    dot = sum(ca[w] * cb[w] for w in ca)
    return dot / (math.sqrt(sum(v * v for v in ca.values())) * math.sqrt(sum(v * v for v in cb.values())))


class Memory:
    def __init__(self, path: Path | None = None):
        self.path = path or (config_dir() / "memory.json")
        self._lock = threading.Lock()
        self.data = {"intent_examples": [], "intent_events": [], "lessons": [], "requests": []}
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                for k in self.data:
                    if isinstance(loaded.get(k), list):
                        self.data[k] = loaded[k]
            except (OSError, ValueError):
                pass

    def save(self) -> None:
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=1, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)

    # ---- listening filter ---------------------------------------------------------
    def add_intent_example(self, text: str, addressed: bool, source: str) -> None:
        """source: 'not_for_you', 'stopped_quickly', 'repeated_after_miss', 'confirmed', ..."""
        text = text.strip()
        if not text:
            return
        ex = self.data["intent_examples"]
        # a newer label for (nearly) the same sentence replaces the old one
        ex[:] = [e for e in ex if similarity(e["text"], text) < 0.95]
        ex.append({"text": text, "addressed": addressed, "source": source, "t": time.time()})
        del ex[:-MAX_EXAMPLES]
        if source != "confirmed":
            ev = self.data["intent_events"]
            ev.append({"kind": "fp" if not addressed else "fn", "t": time.time()})
            del ev[:-200]
        else:
            ev = self.data["intent_events"]
            ev.append({"kind": "tp", "t": time.time()})
            del ev[:-200]
        self.save()

    def similar_examples(self, text: str, k: int = 6, min_sim: float = 0.25) -> list[dict]:
        scored = [(similarity(text, e["text"]), e) for e in self.data["intent_examples"]]
        scored = [s for s in scored if s[0] >= min_sim]
        scored.sort(key=lambda s: (-s[0], -s[1]["t"]))
        return [e for _, e in scored[:k]]

    def threshold(self, base: float) -> float:
        """Raise the bar after false triggers, lower it after misses (last 40 corrections)."""
        recent = self.data["intent_events"][-40:]
        fp = sum(1 for e in recent if e["kind"] == "fp")
        fn = sum(1 for e in recent if e["kind"] == "fn")
        return round(min(0.9, max(0.55, base + 0.03 * fp - 0.03 * fn)), 3)

    # ---- what you usually ask ---------------------------------------------------------
    def add_request(self, text: str) -> None:
        """Remember a request that worked out, and which one came before it."""
        text = " ".join(text.split())[:200]
        toks = tokens(text)
        if len(toks) < 2:
            return
        reqs = list(self.data["requests"])
        prev = tokens(max(reqs, key=lambda r: r["t"])["text"]) if reqs else []
        for r in reqs:
            if tokens(r["text"]) == toks:
                r["count"] += 1
                r["t"] = time.time()
                r["after"] = " ".join(prev)
                break
        else:
            reqs.append({"text": text, "count": 1, "t": time.time(), "after": " ".join(prev)})
        if len(reqs) > MAX_REQUESTS:
            reqs.sort(key=lambda r: (r["count"], r["t"]))
            del reqs[0]
        self.data["requests"] = reqs
        self.save()

    def requests_starting(self, said: str) -> list[dict]:
        """Past requests that begin with these words, likeliest first. The last word may be cut off."""
        words = tokens(said)
        reqs = self.data["requests"]
        if not words or not reqs:
            return []
        last = " ".join(tokens(max(reqs, key=lambda r: r["t"])["text"]))
        out = []
        for r in reqs:
            t = tokens(r["text"])
            if len(t) >= len(words) and t[:len(words) - 1] == words[:-1] and t[len(words) - 1].startswith(words[-1]):
                out.append({"text": r["text"], "count": r["count"], "full": t == words,
                            "weight": r["count"] + (2 if r.get("after") == last else 0)})
        out.sort(key=lambda r: -r["weight"])
        return out

    # ---- task lessons -----------------------------------------------------------------
    def add_lesson(self, text: str, task: str) -> bool:
        text = " ".join(text.split())[:240]
        if len(text) < 8:
            return False
        for l in self.data["lessons"]:
            if similarity(l["text"], text) > 0.8:
                l["score"] = l.get("score", 1) + 1   # learned again: reinforce instead of duplicating
                l["t"] = time.time()
                self.save()
                return False
        self.data["lessons"].append({"text": text, "task": task[:200], "score": 1, "uses": 0, "t": time.time()})
        if len(self.data["lessons"]) > MAX_LESSONS:
            self.data["lessons"].sort(key=lambda l: (l.get("score", 1), l["t"]))
            del self.data["lessons"][0]
        self.save()
        return True

    def relevant_lessons(self, task: str, k: int = 8, count: bool = True) -> list[str]:
        out = []
        for l in self.data["lessons"]:
            rel = max(similarity(task, l["text"]), similarity(task, l.get("task", "")))
            # general preferences ("Use Outlook") help everywhere; weight by usefulness
            out.append((rel + 0.05 * min(l.get("score", 1), 6), l))
        out.sort(key=lambda s: -s[0])
        picked = [l for score, l in out[:k] if score > 0.08]
        if picked and count:
            for l in picked:
                l["uses"] = l.get("uses", 0) + 1
            self.save()
        return [l["text"] for l in picked]

    def reward_lessons(self, used: list[str], good: bool) -> None:
        """Lessons that were in play when a task went well gain weight; on a thumbs-down they lose it."""
        changed = False
        for l in self.data["lessons"]:
            if l["text"] in used:
                l["score"] = max(0, l.get("score", 1) + (1 if good else -1))
                changed = True
        self.data["lessons"] = [l for l in self.data["lessons"] if l.get("score", 1) > 0]
        if changed:
            self.save()

    def delete_lesson(self, text: str) -> None:
        self.data["lessons"] = [l for l in self.data["lessons"] if l["text"] != text]
        self.save()

    def reset(self) -> None:
        self.data = {"intent_examples": [], "intent_events": [], "lessons": [], "requests": []}
        self.save()


LESSON_PROMPT = """You help a computer-control assistant learn from experience with ONE specific user.
Below is a task it just did, the actions it took, what the user said along the way, and how it ended.
Write 0-2 short, durable lessons that would make the NEXT similar task faster or more correct for this
user: their preferred apps, where things are, shortcuts that worked, mistakes to avoid. Only write a
lesson if the evidence supports it. Do not restate the task. No lessons about one-off content.
Reply with JSON only: {"lessons": ["...", "..."]}"""

LESSON_SCHEMA = {
    "type": "object",
    "properties": {"lessons": {"type": "array", "items": {"type": "string"}}},
    "required": ["lessons"],
    "additionalProperties": False,
}


def describe_episode(task: str, actions: list[str], user_notes: list[str], outcome: str) -> str:
    return (f"Task: {task}\nActions taken: " + ("; ".join(actions[-40:]) or "none")
            + "\nUser said during the task: " + (" / ".join(user_notes) or "nothing")
            + f"\nOutcome: {outcome}")


def extract_lessons(settings, episode: str, http=None, claude_client=None, spending=None) -> list[str]:
    """Ask whichever brain is in use to distill lessons. Runs in the background."""
    from .brains.local_brain import extract_json
    if settings.resolved_backend() == "claude":
        if spending:
            spending.check(settings.claude_daily_limit)
        client = claude_client
        if client is None:
            import anthropic
            key = settings.anthropic_api_key or None
            client = anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
        resp = client.messages.create(
            model=settings.claude_model, max_tokens=2000, system=LESSON_PROMPT,
            messages=[{"role": "user", "content": episode}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": LESSON_SCHEMA}},
        )
        if spending:
            from .spending import cost_of
            spending.add(cost_of(settings.claude_model, getattr(resp, "usage", None)))
        if resp.stop_reason == "refusal":
            return []
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        data = json.loads(text)
    else:
        import httpx
        http = http or httpx.Client(timeout=60)
        r = http.post(f"{settings.local_base_url.rstrip('/')}/chat/completions", json={
            "model": settings.local_model, "temperature": 0, "max_tokens": 300,
            "messages": [{"role": "system", "content": LESSON_PROMPT}, {"role": "user", "content": episode}],
            "chat_template_kwargs": {"enable_thinking": False},
        }, headers={"Authorization": f"Bearer {settings.local_api_key}"})
        r.raise_for_status()
        data = extract_json(r.json()["choices"][0]["message"].get("content") or "")
    return [str(x) for x in (data.get("lessons") or [])][:2]
