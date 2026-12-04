"""Free, deterministic stand-ins for ASR, LLM, and TTS. These are the default for every stage.

* ``ScriptedSTTService`` runs on real VAD segments and returns the next scripted line.
* ``RuleBasedLLMService`` calls ``set_timer`` (or other advertised tools) for requests it
  recognises, then confirms from the tool result. It never touches the network.
* ``ToneTTSService`` yields a quiet tone whose length tracks the text, sentence by sentence.
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
import struct
import uuid
from collections.abc import AsyncGenerator, Sequence

from pipecat.frames.frames import (
    Frame,
    FunctionCallFromLLM,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
)
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.llm_service import LLMService
from pipecat.services.settings import LLMSettings, STTSettings, TTSSettings
from pipecat.services.stt_service import SegmentedSTTService
from pipecat.services.tts_service import TextAggregationMode, TTSService
from pipecat.utils.time import time_now_iso8601

from harness.tool_policy import RESULT_NOTE_PREFIX


def _unsupported(cls, **given):
    """Settings object with every field None (unsupported) except the ones given."""
    names = [f.name for f in dataclasses.fields(cls) if f.name != "extra"]
    return cls(**{n: None for n in names} | given)


class ScriptedSTTService(SegmentedSTTService):
    """Returns scripted lines, one per VAD speech segment, repeating the last when it runs out."""

    def __init__(self, script: Sequence[str], **kwargs):
        kwargs.setdefault("settings", _unsupported(STTSettings, model="fake-scripted"))
        super().__init__(**kwargs)
        self._script = list(script) or ["hello"]
        self._i = 0

    @property
    def wants_wav_segments(self) -> bool:
        return False

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame | None, None]:
        text = self._script[min(self._i, len(self._script) - 1)]
        self._i += 1
        yield TranscriptionFrame(text=text, user_id="", timestamp=time_now_iso8601())


_NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45,
    "fifty": 50, "sixty": 60, "ninety": 90,
}  # fmt: skip
_UNIT_SECONDS = {"second": 1, "minute": 60, "hour": 3600}
_TIMER_RE = re.compile(
    r"timer for (?:(\d+)|([a-z-]+)) (second|minute|hour)s?", re.IGNORECASE
)


def parse_timer_request(text: str) -> int | None:
    """Return the requested duration in seconds, or None. Uses the last value, so
    self-corrections like "ten, no, fifteen minutes" are a later concern for the real LLM."""
    m = _TIMER_RE.search(text)
    if not m:
        return None
    n = int(m.group(1)) if m.group(1) else _NUMBER_WORDS.get(m.group(2).lower())
    if n is None:
        return None
    return n * _UNIT_SECONDS[m.group(3).lower()]


def say_duration(seconds: int) -> str:
    for unit, size in (("hour", 3600), ("minute", 60), ("second", 1)):
        if seconds % size == 0 and seconds >= size:
            n = seconds // size
            words = {1: "one", 2: "two", 3: "three", 5: "five", 10: "ten"}
            return f"{words.get(n, str(n))} {unit}{'' if n == 1 else 's'}"
    return f"{seconds} seconds"


# A long reply to interrupt in the barge-in test (about 12 s of speech).
STORY = (
    "Once there was a lighthouse keeper named Ana who lived alone on a small rocky island. "
    "Every evening she climbed the narrow stairs to light the great lamp before sunset. "
    "One stormy night a fishing boat lost its way and drifted toward the jagged rocks. "
    "Ana swung the beam across the waves until the captain finally saw the light. "
    "The boat turned just in time, and the crew waved their lanterns in thanks. "
    "From then on, the village called her the keeper of the second dawn."
)


_CANCEL_RE = re.compile(r"\bcancel\b.*\b(timer|alarm)\b")
_ALARM_RE = re.compile(r"alarm for (\d\d:\d\d)")
_NOTE_RE = re.compile(r"add a note (?:to |that )?(.+)")
_THERMOSTAT_RE = re.compile(r"set the thermostat to (\d+)")
_MESSAGE_RE = re.compile(r"send a message to (\w+) saying (.+)")
_LIGHT_RE = re.compile(r"turn (on|off) the (bedroom|kitchen|living room) light")
_DIM_RE = re.compile(r"dim the (bedroom|kitchen|living room) light to (\d+)")
_PLAY_RE = re.compile(r"\bplay (?:some )?(.+)")
_VOLUME_RE = re.compile(r"set the volume to (\d+)")
_SIDE_TALK_RE = re.compile(r"\b(pass (me )?the|did you see|can you believe|your mom|my boss|lunch)\b")


def _text_of(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, list):  # content parts
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content or ""


def _decode(content):
    """MCP tool results reach the context as a JSON-encoded string of JSON text,
    so decode until it stops being a string."""
    result = content
    try:
        for _ in range(3):
            if not isinstance(result, str):
                break
            result = json.loads(result)
    except json.JSONDecodeError:
        return content
    return result


def _timers_in(result) -> list | None:
    """The listing from list_timers, or None if this result is not one."""
    timers = result.get("timers") if isinstance(result, dict) else None
    return timers if isinstance(timers, list) else None


def _tool_names(context) -> set[str]:
    tools = getattr(context, "tools", None)
    standard = getattr(tools, "standard_tools", None) or []
    return {t.name for t in standard}


class RuleBasedLLMService(LLMService):
    """A scripted LLM. Speaks in short sentences and streams word by word."""

    def __init__(self, **kwargs):
        kwargs.setdefault("settings", _unsupported(LLMSettings, model="fake-rules"))
        super().__init__(**kwargs)

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            await self.push_frame(LLMFullResponseStartFrame())
            await self._respond(frame.context)
            await self.push_frame(LLMFullResponseEndFrame())
        else:
            await self.push_frame(frame, direction)

    async def _stream(self, text: str) -> None:
        for i, word in enumerate(text.split(" ")):
            await self._push_llm_text(word if i == 0 else " " + word)

    async def _respond(self, context) -> None:
        messages = context.get_messages()
        last = messages[-1] if messages else {}
        role = last.get("role")

        if role == "tool":
            if not await self._follow_up(context, last.get("content")):
                await self._stream(self._confirm(last.get("content")))
            return

        text = _text_of(last) if role == "user" else ""
        low = (text or "").lower()
        if (text or "").startswith(RESULT_NOTE_PREFIX):
            if "only as a mock" in text:
                await self._stream("That's switched off here, so it didn't really happen.")
            elif "failed" in text:
                await self._stream("That didn't work.")
            else:
                await self._stream("That's finished.")
            return
        if await self._tool_rule(context, low):
            return
        seconds = parse_timer_request(text or "")
        if seconds is not None and "set_timer" in _tool_names(context):
            await self.run_function_calls(
                [
                    FunctionCallFromLLM(
                        function_name="set_timer",
                        tool_call_id=f"call_{uuid.uuid4().hex[:12]}",
                        arguments={"duration_seconds": seconds, "label": ""},
                        context=context,
                    )
                ]
            )
            return
        if "story" in low:
            await self._stream(STORY)
            return
        if low.startswith(("stop", "wait", "cancel", "pause")):
            await self._stream("Okay, I'll stop there.")
            return
        await self._stream(f"I heard: {text}." if text else "Sorry, could you repeat that?")

    async def _call(self, context, name: str, arguments: dict) -> None:
        await self.run_function_calls(
            [
                FunctionCallFromLLM(
                    function_name=name,
                    tool_call_id=f"call_{uuid.uuid4().hex[:12]}",
                    arguments=arguments,
                    context=context,
                )
            ]
        )

    async def _tool_rule(self, context, low: str) -> bool:
        """Requests for the clock's other tools. Returns True when a tool was called."""
        tools = _tool_names(context)
        if "stay_silent" in tools and _SIDE_TALK_RE.search(low):
            await self._call(context, "stay_silent", {"reason": "side conversation"})
            return True
        if _CANCEL_RE.search(low) and "list_timers" in tools:
            await self._call(context, "list_timers", {})  # the id comes from the listing
            return True
        if "list_timers" in tools and re.search(r"\b(what|which|list)\b.*\b(timers|alarms)\b", low):
            await self._call(context, "list_timers", {})
            return True
        if "get_time" in tools and re.search(r"\bwhat(.s| is)? (the )?(time|date|day)\b|\bwhat day\b", low):
            await self._call(context, "get_time", {})
            return True
        m = _ALARM_RE.search(low)
        if m and "set_alarm" in tools:
            await self._call(context, "set_alarm", {"time_hhmm": m.group(1), "label": ""})
            return True
        m = _NOTE_RE.search(low)
        if m and "add_note" in tools:
            await self._call(context, "add_note", {"text": m.group(1)})
            return True
        if "list_notes" in tools and re.search(r"\b(read|delete)\b.*\bnotes?\b", low):
            await self._call(context, "list_notes", {})
            return True
        m = _THERMOSTAT_RE.search(low)
        if m and "set_thermostat" in tools:
            await self._call(context, "set_thermostat", {"target_c": float(m.group(1))})
            return True
        if "get_thermostat" in tools and "thermostat" in low:
            await self._call(context, "get_thermostat", {})
            return True
        m = _MESSAGE_RE.search(low)
        if m and "send_message" in tools:
            await self._call(context, "send_message", {"to": m.group(1), "body": m.group(2)})
            return True
        if await self._media_rule(context, low, tools):
            return True
        return await self._general_rule(context, low, tools)

    async def _general_rule(self, context, low: str, tools: set[str]) -> bool:
        """Requests for the knowledge, docs, and workspace tools (ADR-021)."""
        rules = [
            ("start_task", r"\bin the background,? (.+)", lambda m: {"goal": m.group(1)}),
            ("call_contact", r"\bcall (\w+)$", lambda m: {"to": m.group(1)}),
            ("get_weather", r"\bweather\b", lambda m: {}),
            ("search", r"\bsearch the web for (.+)", lambda m: {"query": m.group(1)}),
            ("fetch_content", r"\bfetch (\S+)", lambda m: {"url": m.group(1)}),
            ("local_search", r"\bsearch my documents for (.+)", lambda m: {"query": m.group(1)}),
            ("index_documents", r"\bindex my documents\b", lambda m: {}),
            ("write_file", r"\bwrite (\w+) to (\S+)", lambda m: {"path": m.group(2), "content": m.group(1)}),
            ("read_file", r"\bread the file (\S+)", lambda m: {"path": m.group(1)}),
            ("check_page", r"\bcheck the page (\S+)", lambda m: {"path": m.group(1)}),
            ("export_table", r"\bexport (select .+) to (\S+\.(?:js|json))$", lambda m: {"sql": m.group(1), "path": m.group(2)}),
            ("grep", r"\bgrep for (\w+)", lambda m: {"pattern": m.group(1)}),
            ("list_files", r"\bwhat files\b", lambda m: {}),
            ("bash", r"\brun the command (.+)", lambda m: {"command": m.group(1)}),
            ("serve", r"\brestart the service ([\w-]+)", lambda m: {"action": "restart", "name": m.group(1)}),
            ("serve", r"\bstart the service ([\w-]+) with (.+)",
             lambda m: {"action": "start", "name": m.group(1), "command": m.group(2)}),
        ]
        for tool, pattern, args in rules:
            m = re.search(pattern, low)
            if m and tool in tools:
                await self._call(context, tool, args(m))
                return True
        return False

    async def _media_rule(self, context, low: str, tools: set[str]) -> bool:
        if "list_lights" in tools and "which lights" in low:
            await self._call(context, "list_lights", {})
            return True
        m = _LIGHT_RE.search(low)
        if m and "set_light" in tools:
            await self._call(context, "set_light", {"room": m.group(2), "is_on": m.group(1) == "on"})
            return True
        m = _DIM_RE.search(low)
        if m and "set_light" in tools:
            await self._call(context, "set_light", {"room": m.group(1), "is_on": True, "brightness": int(m.group(2))})
            return True
        m = _VOLUME_RE.search(low)
        if m and "set_volume" in tools:
            await self._call(context, "set_volume", {"level": int(m.group(1))})
            return True
        if "stop_music" in tools and "stop the music" in low:
            await self._call(context, "stop_music", {})
            return True
        if "resume_music" in tools and "resume the music" in low:
            await self._call(context, "resume_music", {})
            return True
        if "next_track" in tools and re.search(r"next (song|track)|skip", low):
            await self._call(context, "next_track", {})
            return True
        if "open_in_browser" in tools and "in the browser" in low:
            await self._call(context, "open_in_browser", {"path": "page.html"})
            return True
        if "open_served_page" in tools and "open the served page" in low:
            await self._call(context, "open_served_page", {"name": "web", "path": "index.html"})
            return True
        if "open_published_site" in tools and "open the published site" in low:
            await self._call(context, "open_published_site", {"site": "demo"})
            return True
        if "publish_site" in tools and re.search(r"\bpublish\b", low):
            await self._call(context, "publish_site", {"folder": "site", "site": "demo"})
            return True
        if "restart_track" in tools and "from the start" in low:
            await self._call(context, "restart_track", {})
            return True
        if "previous_track" in tools and re.search(r"previous (song|track)", low):
            await self._call(context, "previous_track", {})
            return True
        if "get_now_playing" in tools and re.search(r"what(.s| is)? (song|music)|what song", low):
            await self._call(context, "get_now_playing", {})
            return True
        m = _PLAY_RE.search(low)
        if m and "play_music" in tools:
            await self._call(context, "play_music", {"query": m.group(1)})
            return True
        return False

    async def _follow_up(self, context, content) -> bool:
        """After a listing: delete or cancel the first item if asked to, else report."""
        result = _decode(content)
        user = next(m for m in reversed(context.get_messages()) if m.get("role") == "user")
        notes = result.get("notes") if isinstance(result, dict) else None
        if isinstance(notes, list):
            if "delete" in (_text_of(user) or "").lower() and notes:
                await self._call(context, "delete_note", {"note_id": notes[0]["id"]})
            else:
                await self._stream("You have one note." if len(notes) == 1 else f"You have {len(notes)} notes.")
            return True
        timers = _timers_in(result)
        if timers is None:
            return False
        wants_cancel = _CANCEL_RE.search((_text_of(user) or "").lower())
        if not wants_cancel or "cancel_timer" not in _tool_names(context):
            await self._stream(f"You have {len(timers)} timers." if len(timers) != 1 else "You have one timer.")
        elif timers:
            await self._call(context, "cancel_timer", {"timer_id": timers[0]["id"]})
        else:
            await self._stream("You have no timers to cancel.")
        return True

    @staticmethod
    def _confirm(content) -> str:
        result = _decode(content)
        if isinstance(result, str):
            return "Done."
        if isinstance(result, dict) and result.get("status") == "waiting_for_undo":
            return f"Okay, that happens in {result['runs_in_seconds']:g} seconds unless you say cancel."
        if isinstance(result, dict) and result.get("status") == "needs_confirmation":
            return "Are you sure?"
        if isinstance(result, dict) and result.get("status") == "denied":
            return "Sorry, I can't do that."
        if isinstance(result, dict) and "task_id" in result:
            return "Okay, I'm working on that in the background. I'll tell you when it's done."
        if isinstance(result, dict) and "spoken_time" in result:
            return f"It's {result['spoken_time']} on {result['weekday']}, {result['date']}."
        if isinstance(result, dict) and "target_c" in result:
            return f"The thermostat is set to {result['target_c']:g} degrees."
        if isinstance(result, dict) and "remaining_seconds" in result:
            return f"Done. Timer set for {say_duration(int(result['remaining_seconds']))}."
        if isinstance(result, dict) and result.get("error"):
            return "Sorry, that did not work."
        return "Done."


class ToneTTSService(TTSService):
    """Quiet 440 Hz tone, about 60 ms per character, so playback length tracks text length.

    With ``word_timestamps=True`` it reports each word's start time the way Cartesia does,
    so Pipecat releases text in step with playback and can truncate on interruption.
    """

    def __init__(self, *, ms_per_char: float = 60.0, word_timestamps: bool = False, **kwargs):
        kwargs.setdefault("text_aggregation_mode", TextAggregationMode.SENTENCE)
        kwargs.setdefault("settings", _unsupported(TTSSettings, model="fake-tone"))
        if word_timestamps:
            kwargs["push_text_frames"] = False
        super().__init__(**kwargs)
        self._ms_per_char = ms_per_char
        self._word_timestamps = word_timestamps
        # Like ElevenLabs and Rime, keep a running offset so sentence-relative word times
        # line up across the sentences of one reply (context).
        self._ctx_id: str | None = None
        self._cumulative_s = 0.0

    def can_generate_metrics(self) -> bool:
        return True

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame | None, None]:
        sr = self.sample_rate
        total = int(sr * len(text) * self._ms_per_char / 1000)
        chunk = sr // 50  # 20 ms frames
        await self.start_ttfb_metrics()
        # Word times are reported after the first audio chunk, as ElevenLabs' HTTP service does.
        if context_id != self._ctx_id:
            self._ctx_id, self._cumulative_s = context_id, 0.0
        times, pos = [], 0
        for word in text.split():
            pos = text.index(word, pos)
            times.append((word, self._cumulative_s + pos * self._ms_per_char / 1000))
            pos += len(word)
        self._cumulative_s += total / sr
        for start in range(0, total, chunk):
            n = min(chunk, total - start)
            samples = (
                int(1500 * math.sin(2 * math.pi * 440 * (start + k) / sr)) for k in range(n)
            )
            audio = struct.pack(f"<{n}h", *samples)
            await self.stop_ttfb_metrics()
            yield TTSAudioRawFrame(audio=audio, sample_rate=sr, num_channels=1, context_id=context_id)
            if self._word_timestamps and start == 0:
                await self.add_word_timestamps(times, context_id)
