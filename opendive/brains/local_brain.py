"""A local vision LLM as the brain, through any server with a /v1/chat/completions API
(LM Studio, Ollama, llama.cpp server, mlx-vlm, vLLM).

Local models don't have Claude's native computer toolset, so we ask for a small JSON plan
each step and map it onto the same action names the executor understands.
"""
from __future__ import annotations

import json
import re
import socket
import time

import httpx

from ..drawing import DRAW_DOC
from ..executor import ActionError, Cancelled
from ..screen import to_jpeg_b64
from .base import Brain, Dropped, Prepared, Reply, system_prompt

ACTIONS_DOC = """Reply with ONE JSON object and nothing else:
{
  "note": "very short description of what you see/do (optional)",
  "actions": [ {"action": "<name>", ...params} ],
  "done": false,
  "reply": "when done: one or two spoken sentences for the user"
}
Actions (coordinates are COORD_SPACE):
  {"action":"left_click","coordinate":[x,y]}       also right_click, double_click, triple_click, middle_click
  {"action":"left_click","coordinate":[x,y],"text":"cmd"}   click while holding modifier(s)
  {"action":"left_click_drag","start_coordinate":[x,y],"coordinate":[x,y]}
  {"action":"mouse_move","coordinate":[x,y]}
  {"action":"scroll","coordinate":[x,y],"scroll_direction":"up|down|left|right","scroll_amount":3}
  {"action":"type","text":"hello"}
  {"action":"key","text":"ctrl+l"}                 key names: enter, esc, tab, backspace, up, cmd, ctrl, alt, shift, f5...
  {"action":"wait","duration":1}
  {"action":"draw","canvas":[x0,y0,x1,y1],"style":"clean|sketch","svg":"<svg><circle cx='500' cy='500' r='400'/></svg>"}
      draws a whole picture with the mouse in the open drawing app (pick its pen or brush first). canvas is the
      blank drawing area; use single quotes inside svg; style sketch looks hand-drawn. DRAW_DOC
  {"action":"point_at","coordinate":[x,y],"label":"Settings button"}   show the user where something is
  {"action":"ask_user","question":"Send this email to Ann?"}          REQUIRED before sending/buying/deleting
Rules: up to 5 actions per step; after your actions you get a fresh screenshot. Set "done": true with a
"reply" when the task is finished or impossible. Never invent coordinates for things you can't see.""".replace("DRAW_DOC", DRAW_DOC)

GUIDE_ONLY_DOC = "\nGUIDE-ONLY MODE: only point_at, scroll-free observation and wait are allowed; no clicking or typing."

MAX_ACTIONS = 5
GUIDE_ALLOWED = {"point_at", "wait", "ask_user"}


class StepReader:
    """Picks the steps out of a JSON reply while it is still being written."""

    _ACTIONS = re.compile(r'"actions"\s*:\s*\[')

    def __init__(self):
        self.text = ""
        self.pos = -1              # next character to look at, once the list of actions has begun
        self.start = self.depth = 0
        self.in_str = self.esc = self.over = False

    def feed(self, more: str) -> list[dict]:
        self.text += more
        found: list[dict] = []
        if self.pos < 0:
            t = self.text
            if "<think>" in t and "</think>" not in t:
                return found
            m = self._ACTIONS.search(t, max(0, t.rfind("</think>")))
            if not m:
                return found
            self.pos = m.end()
        while self.pos < len(self.text) and not self.over:
            c = self.text[self.pos]
            if self.in_str:
                if self.esc:
                    self.esc = False
                elif c == "\\":
                    self.esc = True
                elif c == '"':
                    self.in_str = False
            elif c == '"':
                self.in_str = True
            elif c == "{":
                if self.depth == 0:
                    self.start = self.pos
                self.depth += 1
            elif c == "}":
                self.depth -= 1
                if self.depth == 0:
                    try:
                        found.append(json.loads(self.text[self.start:self.pos + 1], strict=False))
                    except ValueError:
                        self.over = True      # leave it to extract_json to complain
            elif c == "]" and self.depth == 0:
                self.over = True
            self.pos += 1
        return found


def extract_json(text: str) -> dict:
    """Pull the first JSON object out of a model reply (tolerates <think>, code fences, chatter)."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S)
    if fence:
        text = fence.group(1)
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in reply")
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1], strict=False)   # allow raw line breaks in svg
    raise ValueError("unterminated JSON object in reply")


class LocalBrain(Brain):
    def __init__(self, executor, hooks, settings, http: httpx.Client | None = None):
        super().__init__(executor, hooks)
        self.settings = settings
        self.http = http or httpx.Client(timeout=120)
        self.history: list[str] = []   # short text log of earlier tasks, for follow-ups
        self.last_used = 0.0
        self._warmed = 0.0

    def reset(self) -> None:
        super().reset()
        self.history = []

    # ---- server ------------------------------------------------------------
    def list_models(self) -> list[str]:
        r = self.http.get(f"{self.settings.local_base_url.rstrip('/')}/models",
                          headers={"Authorization": f"Bearer {self.settings.local_api_key}"})
        r.raise_for_status()
        return [m["id"] for m in r.json().get("data", [])]

    def _body(self, system: str, user_text: str, image_b64: str = "", max_tokens: int = 4000) -> dict:
        # The picture goes first: when only the words change, the server can reuse its work on the picture.
        picture = [{"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}}] if image_b64 else []
        return {
            "model": self.settings.local_model,
            "temperature": 0.1,
            "max_tokens": max_tokens,   # a drawing needs room; ordinary steps stop long before this
            "stream": True,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": picture + [{"type": "text", "text": user_text}]},
            ],
            # Thinking slows grounding down and doesn't help it; servers that don't know this ignore it.
            "chat_template_kwargs": {"enable_thinking": False},
        }

    def _chat(self, reply: Reply, body: dict) -> str:
        """Reads the answer as it is written and passes on each step once it is complete. Returns the whole
        answer. Cancelling hangs up, which makes the server stop and leaves it free for the next request."""
        s = self.settings
        out, thoughts, reader = [], [], StepReader()

        def got(text: str) -> None:
            out.append(text)
            for act in reader.feed(text):
                reply.put(act)
        with self.http.stream("POST", f"{s.local_base_url.rstrip('/')}/chat/completions", json=body,
                              headers={"Authorization": f"Bearer {s.local_api_key}"}) as r:
            sock = r.extensions["network_stream"].get_extra_info("socket") if "network_stream" in r.extensions else None
            if sock is not None:
                reply.on_cancel = lambda: sock.shutdown(socket.SHUT_RDWR)
            try:
                if reply.cancelled.is_set():
                    raise Dropped()
                if r.status_code >= 400:
                    r.read()
                    raise RuntimeError(f"Local model server error {r.status_code}: {r.text[:300]}")
                for line in r.iter_lines():
                    if reply.cancelled.is_set():
                        raise Dropped()
                    # a server that can't stream answers with one plain JSON object
                    data = line[5:].strip() if line.startswith("data:") else line if line.startswith("{") else ""
                    if data == "[DONE]":
                        break
                    if data:
                        chunk = json.loads(data)
                        if "error" in chunk:
                            raise RuntimeError(f"Local model server error: {str(chunk['error'])[:300]}")
                        for c in chunk.get("choices") or []:
                            part = c.get("delta") or c.get("message") or {}
                            thoughts.append(part.get("reasoning_content") or "")
                            if part.get("content"):
                                got(part["content"])
            finally:
                reply.on_cancel = lambda: None   # the connection goes back to the pool
        if reply.cancelled.is_set():
            raise Dropped()
        if not out:
            got("".join(thoughts))      # some servers file the whole answer under reasoning
        return "".join(out)

    def warm(self) -> None:
        """Have the server load the model and read our instructions, so the first request doesn't wait for it."""
        if time.monotonic() - max(self.last_used, self._warmed) > 10 * 60 or not self._warmed:
            self._warmed = time.monotonic()
            self._chat(Reply(), self._body(self._system([]), "Reply with {}", max_tokens=1))

    # ---- coordinates ---------------------------------------------------------
    def _to_px(self, coord, size) -> list[float]:
        if not isinstance(coord, (list, tuple)) or len(coord) != 2:
            raise ActionError(f"bad coordinate {coord!r}")
        x, y = float(coord[0]), float(coord[1])
        if self.settings.local_coord_mode == "normalized_1000":
            return [x / 1000.0 * size[0], y / 1000.0 * size[1]]
        return [x, y]

    # ---- loop -----------------------------------------------------------------
    def _system(self, lessons: list[str]) -> str:
        s = self.settings
        coord_space = ("normalized 0-1000 (0,0 top-left, 1000,1000 bottom-right)"
                       if s.local_coord_mode == "normalized_1000" else "pixels of the screenshot")
        return (system_prompt(s.guide_only, s.custom_instructions, lessons, s.favorite_apps) + "\n\n"
                + ACTIONS_DOC.replace("COORD_SPACE", coord_space)
                + (GUIDE_ONLY_DOC if s.guide_only else ""))

    def _question(self, task: str, steps: list[str], frame) -> str:
        parts = []
        if self.history and time.monotonic() - self.last_used <= 15 * 60:
            parts.append("Earlier in this session:\n" + "\n".join(self.history[-6:]))
        parts.append(f"Task: {task}")
        if steps:
            parts.append("Steps so far:\n" + "\n".join(steps[-12:]))
        parts.append(f"Current screenshot ({frame.size[0]}x{frame.size[1]} px) is attached. "
                     + (self.executor.screen_note() + " " if frame is self.executor.frame else "") + "What next?")
        return "\n\n".join(parts)

    def _think_ahead(self, p: Prepared):
        return self._chat(p, self._body(self._system(p.lessons), self._question(p.task, [], p.frame),
                                        to_jpeg_b64(p.frame.image)))

    def _run(self, task: str, prepared: Prepared | None) -> None:
        s = self.settings
        ready = self._adopt(prepared)
        self.epoch += 1
        if time.monotonic() - self.last_used > 15 * 60:
            self.history = []
        system = self._system(self.lessons)
        steps: list[str] = []
        for step in range(s.local_max_steps):
            self.executor.check_stop()
            extra = self.news()
            if extra:
                steps.append("USER INTERJECTED: " + extra.removeprefix("The user just said: "))
            if ready and not extra:
                reply, frame = ready, self.executor.frame   # _adopt checked it against this frame
            else:
                if ready:
                    ready.cancel()
                self.hooks.status("Looking" if step == 0 else "Checking the result")
                frame = self.executor.screenshot()
                self.hooks.status("Thinking (local)")
                body = self._body(system, self._question(task, steps, frame), to_jpeg_b64(frame.image))
                reply = Reply().start(lambda r, b=body: self._chat(r, b))
            ready = None

            # Do each step as soon as the model has written it
            log = _StepLog(self, frame)
            try:
                for act in self._steps(reply):
                    log.do(act)
            except Dropped:
                log.lines.append("the rest was dropped, the user said something new first")
                steps.append(f"Step {step + 1}: " + "; ".join(log.lines))
                continue
            self.last_used = time.monotonic()
            try:
                plan = extract_json(reply.result)
            except ValueError:
                steps.append(f"Step {step + 1}: " + "; ".join(
                    log.lines + ["your reply was not valid JSON. Reply with JSON only."]))
                continue
            if plan.get("note"):
                self.hooks.progress(str(plan["note"]))
            for act in (plan.get("actions") or [])[log.count:]:    # any that couldn't be told apart earlier
                log.do(act)
            steps.append(f"Step {step + 1}: " + ("; ".join(log.lines) or "no actions"))

            # While the user talks, a reply without actions means "nothing to do until I hear more"
            idle = plan.get("done") or (self.talk and not self.talk.told_finished and not plan.get("actions"))
            if idle and not self.corrected():
                news = self.news_before_ending(str(plan.get("reply") or "") if plan.get("done") else "waiting")
                if news:
                    steps.append("USER INTERJECTED: " + news.removeprefix("The user just said: "))
                    continue
                said = str(plan.get("reply") or "Done.")
                self.history.append(f"- User: {task} -> {said}")
                self.hooks.reply(said)
                return
        self.hooks.reply("I stopped because this was taking too many steps.")

    def _do(self, name: str, act: dict, frame) -> str:
        s = self.settings
        if s.guide_only and name not in GUIDE_ALLOWED:
            return f"{name} refused (guide-only mode)"
        size = frame.size
        if name == "point_at":
            px = self._to_px(act.get("coordinate"), size)
            sx, sy = frame.to_screen(*px)
            self.hooks.point(sx, sy, str(act.get("label", "")))
            return f"pointed at {act.get('label', '')}"
        if name == "ask_user":
            return "ask_user: " + self.ask(str(act.get("question", "Continue?")))
        inp = {k: v for k, v in act.items() if k != "action"}
        refused = self.refused(name, inp)
        if refused:
            raise ActionError(refused)
        for key in ("coordinate", "start_coordinate"):
            if key in inp and inp[key] is not None:
                inp[key] = self._to_px(inp[key], size)
        if name == "draw":
            box = inp.get("canvas")
            if not isinstance(box, (list, tuple)) or len(box) != 4:
                raise ActionError("draw needs canvas [x0,y0,x1,y1]")
            inp["canvas"] = self._to_px(box[:2], size) + self._to_px(box[2:], size)
        self.hooks.status(name.replace("_", " ").capitalize())
        res = self.executor.run(name, inp)
        if res.is_error:
            raise ActionError(res.text)
        if name == "draw":
            return f"draw ({act.get('style') or 'clean'}): {res.text}"
        return f"{name} {json.dumps({k: v for k, v in act.items() if k != 'action'})[:80]} ok"


class _StepLog:
    """Does the steps of one reply and remembers how each went."""

    def __init__(self, brain: LocalBrain, frame):
        self.brain, self.frame = brain, frame
        self.lines: list[str] = []
        self.count = 0
        self.over = False

    def do(self, act) -> None:
        self.count += 1
        if self.over or self.count > MAX_ACTIONS:
            return
        self.brain.executor.check_stop()
        if self.brain.corrected():
            self.lines.append("the rest was dropped, the user said something new")
            self.over = True
            return
        name = str(act.get("action", "")).strip()
        try:
            self.lines.append(self.brain._do(name, act, self.frame))
            if name == "ask_user" and not self.lines[-1].endswith(": yes"):
                self.over = True    # whatever was planned after the question must not happen
        except Cancelled:
            raise
        except Exception as e:  # tell the model, let it recover
            self.lines.append(f"{name} FAILED: {e}")
            self.over = True
