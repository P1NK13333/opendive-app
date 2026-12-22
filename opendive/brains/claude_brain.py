"""Claude as the brain, through the computer use toolset (computer_toolset_20260801)."""
from __future__ import annotations

import time
from typing import Any

from ..drawing import DRAW_DOC
from ..executor import ActionResult, Cancelled, parse_combo
from ..screen import to_jpeg_b64
from ..spending import Spending, cost_of
from .base import CONNECTION_IDLE, Brain, Dropped, Prepared, Reply, claude_client, system_prompt

ACTION_MEMBERS = [
    "left_click", "right_click", "middle_click", "double_click", "triple_click",
    "left_click_drag", "mouse_move", "left_mouse_down", "left_mouse_up",
    "scroll", "type", "key", "hold_key",
]

BETA_FALLBACK = "server-side-fallback-2026-07-01"
BETA_UPDATES = "thinking-display-updates-2026-08-18"

NOT_EXECUTED = "Not executed: an earlier computer action in this turn failed."
CORRECTED = "Not executed: the user said something new first. Take it into account."
IDLE_RESET_SECONDS = 15 * 60
# Steps that may be done while Claude is still writing the next ones. The others wait for the whole answer.
EARLY = {"screenshot", "zoom", "cursor_position", "mouse_move", "scroll", "wait", "type", "key",
         "left_click", "double_click", "triple_click", "right_click", "middle_click"}
COMMIT_KEYS = {"enter", "delete", "backspace"}
MAX_TURNS = 150


def draw_tool() -> dict:
    return {
        "name": "draw",
        "description": "Draw a picture with the mouse in the drawing app that is open, in one go, from an SVG. "
                       "Select a pen, pencil or brush tool in the app first. " + DRAW_DOC,
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "canvas": {"type": "array", "items": {"type": "integer"},
                           "description": "[x0, y0, x1, y1] in screenshot pixels: the blank drawing area only, "
                                          "without toolbars, rulers or scroll bars"},
                "svg": {"type": "string", "description": "The picture as <svg>...</svg>"},
                "style": {"type": "string", "enum": ["clean", "sketch"],
                          "description": "clean: smooth, exact lines. sketch: loose, doubled, hand-drawn lines; "
                                         "use it when the user says sketch or wants a hand-drawn look"},
            },
            "required": ["canvas", "svg", "style"],
            "additionalProperties": False,
        },
    }


def custom_tools() -> list[dict]:
    return [
        {
            "name": "point_at",
            "description": "Show the user where something is on screen by drawing a pointer at an (x, y) "
                           "coordinate in screenshot pixels, with a short label. Use for 'where is...' / "
                           "'how do I...' questions instead of clicking.",
            "strict": True,
            "input_schema": {
                "type": "object",
                "properties": {
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "label": {"type": "string", "description": "2-6 words shown next to the pointer"},
                },
                "required": ["x", "y", "label"],
                "additionalProperties": False,
            },
        },
        {
            "name": "ask_user",
            "description": "Ask the user to confirm before an irreversible or outward-facing step "
                           "(sending, posting, buying, deleting, submitting, sharing personal data). "
                           "Returns 'yes' or 'no'.",
            "strict": True,
            "input_schema": {
                "type": "object",
                "properties": {"question": {"type": "string", "description": "One short yes/no question"}},
                "required": ["question"],
                "additionalProperties": False,
            },
        },
    ]


def image_block(img) -> dict:
    # a JPEG: every earlier screenshot is uploaded again with each step, so size counts
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": to_jpeg_b64(img, 90, sharp=True)}}


def may_start_early(block: Any) -> bool:
    if getattr(block, "toolset_name", None) != "computer" or block.name not in EARLY:
        return False
    text = str(_block_input(block).get("text", ""))
    if block.name == "type":
        return "\n" not in text
    return block.name != "key" or not COMMIT_KEYS & set(parse_combo(text))


def _block_input(block: Any) -> dict:
    inp = getattr(block, "input", None)
    if inp is None:
        return {}
    if isinstance(inp, dict):
        return inp
    if hasattr(inp, "model_dump"):
        return inp.model_dump(exclude_none=True)
    return dict(inp)


class ClaudeBrain(Brain):
    def __init__(self, executor, hooks, settings, client=None, spending: Spending | None = None):
        super().__init__(executor, hooks)
        self.spending = spending or Spending()
        self.settings = settings
        self._client = client
        self.messages: list[dict] = []
        self.last_used = 0.0
        self._warmed = 0.0
        self.tools_key = None
        self.use_extras = True   # betas (fallbacks, progress notes); turned off if the account rejects them
        self.spent = 0.0
        self.system = ""

    @property
    def client(self):
        if self._client is None:
            self._client = claude_client(self.settings)
        return self._client

    def warm(self) -> None:
        """Load the library and open the connection, with a request that is free."""
        if time.monotonic() - max(self.last_used, self._warmed) > CONNECTION_IDLE / 2:
            self._warmed = time.monotonic()
            self.client.with_options(max_retries=0, timeout=10).models.retrieve(self.settings.claude_model)

    def reset(self) -> None:
        super().reset()
        self.messages = []

    # ---- request ---------------------------------------------------------
    def _tools(self) -> list[dict]:
        toolset: dict = {"type": "computer_toolset_20260801"}
        if self.settings.guide_only:
            toolset["configs"] = {m: {"enabled": False} for m in ACTION_MEMBERS}
        return [toolset] + custom_tools() + ([] if self.settings.guide_only else [draw_tool()])

    def _open(self, tools, messages, system):
        """The request, not sent until it is entered."""
        s = self.settings
        kwargs: dict = dict(
            model=s.claude_model,
            max_tokens=16000,
            system=system or system_prompt(s.guide_only, s.custom_instructions, None, s.favorite_apps),
            tools=tools,
            messages=messages,
            output_config={"effort": s.claude_effort},
            cache_control={"type": "ephemeral"},  # the screenshot history is re-sent every turn
        )
        if s.claude_fast_mode:
            kwargs["speed"] = "fast"
        if self.use_extras:
            betas = [BETA_UPDATES]
            kwargs["thinking"] = {"type": "adaptive", "display": "updates"}
            if s.claude_fallbacks:
                betas.append(BETA_FALLBACK)
                kwargs["fallbacks"] = "default"
            return self.client.beta.messages.stream(betas=betas, **kwargs)
        return self.client.messages.stream(**kwargs)

    def _call(self, reply: Reply, tools, messages, system):
        """Send it and pass on each block as soon as Claude has finished writing it. Returns the whole message."""
        import anthropic
        self.spending.check(self.settings.claude_daily_limit)

        def read():
            with self._open(tools, messages, system) as stream:
                try:
                    for ev in stream:
                        if reply.cancelled.is_set():
                            raise Dropped()     # leaving the block hangs up
                        if ev.type == "content_block_stop":
                            reply.put(ev.content_block)
                    return stream.get_final_message()
                finally:
                    # it costs the same whether or not it ends up being used
                    self._track_usage(getattr(stream, "current_message_snapshot", None))
        try:
            return read()
        except anthropic.BadRequestError as e:
            msg = str(e).lower()
            if self.use_extras and any(w in msg for w in ("beta", "fallback", "display", "thinking")):
                self.use_extras = False
                return read()
            if self.settings.claude_fast_mode and "speed" in msg:
                self.settings.claude_fast_mode = False
                return read()
            raise
        except anthropic.RateLimitError:
            if self.settings.claude_fast_mode:
                # fast mode has its own rate limit; fall back to standard speed
                self.settings.claude_fast_mode = False
                return read()
            raise

    def _track_usage(self, resp):
        u = getattr(resp, "usage", None)
        if not u:
            return
        cost = cost_of(self.settings.claude_model, u)
        self.spent += cost
        self.spending.add(cost)
        limit = self.settings.claude_daily_limit
        self.hooks.usage(f"~${self.spent:.2f} this session, ${self.spending.today:.2f} today"
                         + (f" of ${limit:.2f}" if limit > 0 else ""))

    # ---- loop ------------------------------------------------------------
    def _opening(self, task: str, frame, lessons: list[str]) -> tuple[list[dict], str, str]:
        """(messages, system, tools key) for the first request of a task. Changes nothing."""
        key = repr(self._tools())
        messages, system = list(self.messages), self.system
        # Changing tools or a long gap starts a fresh conversation (keeps cache + history valid)
        if key != self.tools_key or time.monotonic() - self.last_used > IDLE_RESET_SECONDS or not messages:
            messages = []
            # lessons are fixed for the whole conversation so the cached prefix stays valid
            system = system_prompt(self.settings.guide_only, self.settings.custom_instructions,
                                   lessons, self.settings.favorite_apps)
        content = [
            image_block(frame.image),
            {"type": "text", "text": f"(Current screen, {frame.size[0]}x{frame.size[1]}.{self._note(frame)})\n\n{task}"},
        ]
        if messages and messages[-1]["role"] == "user":
            # a previous task was stopped right after its tool results; keep roles alternating
            messages[-1] = {"role": "user", "content": list(messages[-1]["content"]) + content}
        else:
            messages.append({"role": "user", "content": content})
        return messages, system, key

    def _think_ahead(self, p: Prepared):
        p.opening = self._opening(p.task, p.frame, p.lessons)
        messages, system, _ = p.opening
        return self._call(p, self._tools(), messages, system)

    def _add(self, content: list[dict]) -> None:
        """Add to the last user message (a new dict: a prepared request may still be using the old one)."""
        last = self.messages[-1]
        self.messages[-1] = {**last, "content": list(last["content"]) + content}

    def _run(self, task: str, prepared: Prepared | None) -> None:
        tools = self._tools()
        reply = self._adopt(prepared)
        self.epoch += 1
        if reply:
            self.messages, self.system, self.tools_key = reply.opening
        else:
            self.hooks.status("Looking at your screen")
            self.messages, self.system, self.tools_key = self._opening(
                task, self.executor.screenshot(), self.lessons)
        self.last_used = time.monotonic()

        for _ in range(MAX_TURNS):
            self.executor.check_stop()
            if reply is None:
                self.hooks.status("Thinking")
                messages, system = list(self.messages), self.system
                reply = Reply().start(lambda r, m=messages, s=system: self._call(r, tools, m, s))
            turn = _Turn(self)
            try:
                for block in self._steps(reply):
                    turn.take(block)
                    if turn.stopped:
                        raise Cancelled()
            except Cancelled:
                reply.cancel()
                self._add([{"type": "text", "text": turn.so_far() + "(Then the user stopped you.)"}])
                raise
            except Dropped:     # the user corrected us: don't wait for the rest of an outdated answer
                self._add([{"type": "text", "text": turn.so_far() + self.news()}] + self._screen_after(turn))
                reply = None
                continue
            resp, reply = reply.result, None
            self.last_used = time.monotonic()

            if resp.stop_reason == "refusal":
                self.messages = []  # start clean so the next request has a valid history
                self.hooks.reply("Sorry, I can't help with that one.")
                return
            if resp.stop_reason == "schema_enforcement_failed":     # not usable: ask again
                self._add([{"type": "text", "text": turn.so_far() + "Carry on."}] + self._screen_after(turn))
                continue

            self.messages.append({"role": "assistant", "content": resp.content or [{"type": "text", "text": "(waiting)"}]})
            if not turn.calls:
                news = self.news_before_ending(" ".join(turn.texts) or "waiting")
                if news:   # the user added something meanwhile: carry on with that
                    self.messages.append({"role": "user", "content": [{"type": "text", "text": news}]})
                    continue
                self.hooks.reply(" ".join(turn.texts) or "Done.")
                return
            if turn.texts:
                self.hooks.progress(" ".join(turn.texts))

            results = turn.finish()
            if self.executor.stop_event.is_set():
                # history is complete (every call answered); surface the stop to the caller
                self.messages.append({"role": "user", "content": results})
                self.messages.append({"role": "assistant", "content": [{"type": "text", "text": "(Stopped.)"}]})
                raise Cancelled()
            news = self.news()
            if news:
                results.append({"type": "text", "text": news})
            self.messages.append({"role": "user", "content": results + self._screen_after(turn)})

        self.hooks.reply("I stopped because this was taking too many steps.")

    def _screen_after(self, turn: "_Turn") -> list[dict]:
        """What the screen looks like now, so Claude doesn't need a whole round just to ask for it."""
        if self.executor.acted_at is None or not turn.acted:
            return []
        self.hooks.status("Checking the result")
        image = image_block(self.executor.screenshot().image)
        return [image, {"type": "text", "text": f"(The screen now.{self._note(self.executor.frame)})"}]

    def _note(self, frame) -> str:
        note = self.executor.screen_note() if frame is self.executor.frame else ""
        return " " + note if note else ""


class _Turn:
    """Does the steps of one answer, in order, starting while the answer is still being written."""

    def __init__(self, brain: ClaudeBrain):
        self.b = brain
        self.texts: list[str] = []
        self.calls: list = []
        self.results: list[dict] = []    # of the first calls; the others are still waiting
        self.done: list[str] = []
        self.failed = False
        self.stopped = False
        self.acted = False

    def take(self, block) -> None:
        t = getattr(block, "type", None)
        if t == "text" and block.text.strip():
            self.texts.append(block.text.strip())
        elif t == "thinking" and (getattr(block, "thinking", "") or "").strip():
            self.b.hooks.progress(block.thinking.strip())
        elif t == "tool_use":
            self.calls.append(block)
            if len(self.results) == len(self.calls) - 1 and may_start_early(block):
                self.results.append(self._do(block))

    def finish(self) -> list[dict]:
        for block in self.calls[len(self.results):]:
            self.results.append(self._do(block))
        return self.results

    def so_far(self) -> str:
        return f"(You had already done this: {', '.join(self.done)}.) " if self.done else ""

    def _do(self, b) -> dict:
        brain, ex = self.b, self.b.executor
        toolset = getattr(b, "toolset_name", None)
        base = {"type": "tool_result", "tool_use_id": b.id}
        if toolset:
            base["toolset_name"] = toolset
        if self.stopped or ex.stop_event.is_set():
            # answer every call so the history stays valid, then stop
            self.stopped = True
            return {**base, "is_error": True, "content": "Stopped by the user."}
        if self.failed:
            return {**base, "is_error": True, "content": NOT_EXECUTED}
        if brain.corrected():
            # the user corrected us: drop the rest of this plan instead of finishing it first
            return {**base, "is_error": True, "content": CORRECTED}
        inp = _block_input(b)
        try:
            refused = brain.refused(b.name, inp) if toolset == "computer" else ""
            if refused:
                r = ActionResult(text=refused, is_error=True)
            elif toolset == "computer" and b.name in ("screenshot", "zoom"):
                brain.hooks.status(_describe(b.name, inp))
                if b.name == "zoom":
                    return {**base, "content": [image_block(ex.zoom(inp))]}
                content = [image_block(ex.screenshot().image)]
                if ex.screen_note():
                    content.append({"type": "text", "text": ex.screen_note()})
                return {**base, "content": content}
            elif toolset == "computer" or (b.name == "draw" and not brain.settings.guide_only):
                brain.hooks.status("Drawing" if b.name == "draw" else _describe(b.name, inp))
                self.acted = True
                r = ex.run(b.name, inp)
            elif b.name == "point_at":
                frame = ex.frame or ex.screenshot()
                sx, sy = frame.to_screen(inp.get("x", 0), inp.get("y", 0))
                brain.hooks.point(sx, sy, str(inp.get("label", "")))
                r = ActionResult(text="Pointer shown.")
            elif b.name == "ask_user":
                r = ActionResult(text=brain.ask(str(inp.get("question", "Continue?"))))
                if r.text != "yes":     # whatever was planned after the question must not happen
                    self.failed = True
                    return {**base, "content": [{"type": "text", "text": r.text}]}
            else:
                r = ActionResult(text=f"Unknown tool {b.name}", is_error=True)
        except Cancelled:
            self.stopped = True
            return {**base, "is_error": True, "content": "Stopped by the user."}
        except Exception as e:  # report to the model, keep going
            r = ActionResult(text=f"{type(e).__name__}: {e}", is_error=True)
        if r.is_error:
            self.failed = True
            return {**base, "is_error": True, "content": r.text}
        self.done.append(_describe(b.name, inp))
        return {**base, "content": [{"type": "text", "text": r.text}]}


def _describe(name: str, inp: dict) -> str:
    if name == "type":
        t = str(inp.get("text", ""))
        return f"Typing \u201c{t[:30]}{'…' if len(t) > 30 else ''}\u201d"
    if name == "key":
        return f"Pressing {inp.get('text', '')}"
    if name == "screenshot":
        return "Looking"
    if name == "zoom":
        return "Zooming in"
    if name == "scroll":
        return f"Scrolling {inp.get('scroll_direction', '')}"
    if name == "wait":
        return "Waiting"
    return name.replace("_", " ").capitalize()
