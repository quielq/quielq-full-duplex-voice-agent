"""Drop a spoken waiting phrase the model writes before a tool call (ADR-041).

The prompt says to call a tool with no words before it, and the device plays its own waiting
clip (ADR-033). Some models say one anyway: on Nov 4 DeepSeek V4.1 Flash said "I'll check your
documents" before its tool call. Spoken, that doubles up with the clip.

This sits between the LLM and the TTS. A reply whose first words could start a waiting phrase
(``let me``, ``I'll check``, ``one moment``, ...) is held until its first sentence ends. Then:

- a tool call in the same response drops the held sentence and logs ``preamble_dropped``;
- more text, or the end of the response, releases it unchanged.

Any other reply passes at once, so the latency of an ordinary answer does not change.

``hold_all=True`` is stricter, and off everywhere (Quiel, Dec 2, ADR-055: it cost 459 ms at first audio): every response is held until it
ends, and dropped whole if it called a tool. That catches narration a stock phrase list cannot,
such as "I need to find the pilot details first", at the cost of waiting for the end of the
answering response before speech starts. The
dropped words never reach the TTS, so they stay out of the context too. Pipecat announces a
tool call with ``FunctionCallsStartedFrame``, a system frame that can overtake queued text, so
the call is remembered for the rest of the response.

``turn_id`` turns on quiet work (ADR-062), on in the bot: once the model has said one line in a
user turn, each later response in that turn is held as ``hold_all`` holds it. A response that
calls another tool is dropped, and the one that ends the job is said. So a build says its first
line and its last, not "I'll read the page next" before every step: the Dec 5 chart build said
six lines over 69 s though the prompt allowed two. The first line of a turn is never held, so a
plain answer, or the answer after one quick tool, starts as fast as before.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from pipecat.frames.frames import (
    Frame,
    FunctionCallsStartedFrame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

# Lowercase openings of a waiting phrase. A reply is held only while it could still start one.
STARTS = (
    "let me",
    "i'll check",
    "i'll look",
    "i'll find",
    "i'll search",
    "i'll get",
    "i will check",
    "i will look",
    "i'm checking",
    "i'm looking",
    "checking",
    "looking that up",
    "one moment",
    "one sec",
    "just a moment",
    "just a sec",
    "give me a",
    "hold on",
    "sure, let me",
    "sure let me",
    "okay, let me",
    "okay let me",
    "ok, let me",
    "alright, let me",
)
SENTENCE_END = re.compile(r"[.!?…](\s|$)")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("’", "'")).lstrip().lower()


class PreambleFilter(FrameProcessor):
    def __init__(self, on_event: Callable[..., object] | None = None, starts=STARTS, *, hold_all: bool = False,
                 turn_id: Callable[[], int] | None = None, **kwargs):  # fmt: skip
        super().__init__(**kwargs)
        self._starts = tuple(starts)
        self._always_hold = hold_all
        self._turn_id = turn_id
        self._spoken_turn: int | None = None  # the user turn in which a line was said
        self._on_event = on_event or (lambda *a, **k: None)
        self._reset()

    def _reset(self) -> None:
        self._held: list[LLMTextFrame] = []
        self._deciding = True  # still at the start of the response
        self._tool_called = False
        self._hold_all = self._always_hold or (
            self._turn_id is not None and self._spoken_turn is not None and self._spoken_turn == self._turn_id())

    def _said(self, frames) -> None:
        if self._turn_id is not None and any(f.text.strip() for f in frames):
            self._spoken_turn = self._turn_id()

    def _text(self) -> str:
        return "".join(f.text for f in self._held)

    def _could_be_preamble(self, text: str) -> bool:
        if self._hold_all:
            return True
        n = _norm(text)
        return any(s.startswith(n) or n.startswith(s) for s in self._starts)

    async def _release(self) -> None:
        held, self._held = self._held, []
        self._deciding = False
        self._said(held)
        for f in held:
            await self.push_frame(f, FrameDirection.DOWNSTREAM)

    def _drop(self) -> None:
        if self._held:
            self._on_event("preamble_dropped", text=self._text().strip()[:120],
                           **({"quiet": True} if self._hold_all and not self._always_hold else {}))
        self._held = []
        self._deciding = self._hold_all  # hold_all keeps holding text after the call too

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if direction != FrameDirection.DOWNSTREAM:
            await self.push_frame(frame, direction)
            return
        if isinstance(frame, LLMFullResponseStartFrame):
            tool_called = self._tool_called  # a call that overtook this start still counts
            self._reset()
            self._tool_called = tool_called
        elif isinstance(frame, FunctionCallsStartedFrame):
            self._tool_called = True
            if self._held and (self._hold_all or SENTENCE_END.search(self._text())):
                self._drop()
        elif isinstance(frame, InterruptionFrame):
            self._reset()
        elif isinstance(frame, LLMTextFrame) and self._deciding:
            await self._on_text(frame)
            return
        elif isinstance(frame, LLMTextFrame):
            self._said([frame])
        elif isinstance(frame, LLMFullResponseEndFrame):
            if self._held and self._tool_called:
                self._drop()
            else:
                await self._release()
            await self.push_frame(frame, direction)
            self._reset()
            return
        await self.push_frame(frame, direction)

    async def _on_text(self, frame: LLMTextFrame) -> None:
        if self._hold_all:
            self._held.append(frame)  # decided at the tool call or the end of the response
            return
        text = self._text()
        if text and SENTENCE_END.search(text):
            # The held sentence is a waiting phrase and the reply goes on: say it after all.
            if self._tool_called:
                self._drop()
                self._held = [frame]
                self._deciding = True
                await self._recheck()
            else:
                self._held.append(frame)
                await self._release()
            return
        self._held.append(frame)
        await self._recheck()

    async def _recheck(self) -> None:
        text = self._text()
        if not self._could_be_preamble(text):
            await self._release()
        elif self._tool_called and SENTENCE_END.search(text):
            self._drop()
