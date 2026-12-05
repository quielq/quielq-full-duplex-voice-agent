"""Say something when the LLM fails. Without this the bot goes quiet and the user waits.

Groq rejected a ``set_timer`` of 0 seconds at schema validation (run 20261031-153429-ccce0b):
Pipecat pushed an ErrorFrame, no reply followed, and nothing was spoken. The phrase here is
fixed text with no LLM call, spoken at most once per turn. Pipeline errors stay in the event
log either way (``pipeline_error``, see bench/run_report.py).

With a ``NetworkWatch`` (ADR-037) the error is checked first: if the provider host cannot be
reached, the network phrase is said instead and this phrase is not, since it would need TTS.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable

from pipecat.frames.frames import ErrorFrame
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.services.llm_service import LLMService

# Pipecat 1.13 reports one TTS context that produced no audio as an error, though it keeps the
# service usable (tts_service.py, _on_audio_context_completed). It is a sentence with nothing to
# say, such as only punctuation between two tool calls, and it travels up through the LLM. On
# Dec 5 it made the harness say "Sorry, I had trouble with that" in the middle of a build, so the
# user had to say "I didn't say anything" (ADR-062). Several in a row is still an error.
SILENT_CONTEXT = re.compile(r"TTS context \S+ completed with no audio")


def harmless(error: object) -> bool:
    """An ErrorFrame that is not a failure: one TTS context with nothing to say."""
    return bool(SILENT_CONTEXT.fullmatch(str(error or "").strip()))


class LLMErrorRecovery(BaseObserver):
    def __init__(
        self,
        phrase: str,
        speak: Callable[[str], Awaitable[None]],
        turn_id: Callable[[], int],
        on_event: Callable[..., object] | None = None,
        network=None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._phrase = phrase
        self._speak = speak
        self._turn_id = turn_id
        self._on_event = on_event or (lambda *a, **k: None)
        self._spoken_turn: int | None = None
        self._network = network

    async def on_push_frame(self, data: FramePushed):
        if not isinstance(data.frame, ErrorFrame) or not isinstance(data.source, LLMService):
            return
        if harmless(data.frame.error):
            return
        if self._network is not None and await self._network.check("llm", data.frame.error):
            return
        turn = self._turn_id()
        if turn == self._spoken_turn:
            return
        self._spoken_turn = turn
        self._on_event("llm_error_spoken", phrase=self._phrase)
        await self._speak(self._phrase)
