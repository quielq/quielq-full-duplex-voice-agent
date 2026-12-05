"""Spoken recovery when the LLM fails and when a spending cap is hit, on fakes."""

import asyncio
import json

import pytest
from pipecat.frames.frames import ErrorFrame
from pipecat.observers.base_observer import FramePushed
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from harness.bot import run_bot
from harness.config import load_config
from harness.events import EventLog, TurnEventObserver
from harness.fakes import RuleBasedLLMService, ToneTTSService
from harness.mcp_tools import TASK_SERVERS
from harness.providers import build_tts


@pytest.fixture
def cfg(tmp_path):
    cfg = load_config("mac")
    cfg.providers["stages"] = {"stt": "fake", "llm": "fake", "tts": "fake"}
    cfg.profile["paths"] = {"logs_dir": str(tmp_path / "logs"), "data_dir": str(tmp_path / "data")}
    return cfg


class RejectingLLM(RuleBasedLLMService):
    """Fails like Groq's schema validation: an ErrorFrame and no reply."""

    async def _respond(self, context) -> None:
        await self.push_error(error_msg="Tool call validation failed")


def run(cfg, tmp_path, **kwargs):
    return asyncio.run(
        run_bot(cfg, input_mode="text", data_dir=str(tmp_path / "data"), reply_timeout_s=5,
                handle_sigint=False, servers={"clock": TASK_SERVERS["clock"]}, **kwargs)  # fmt: skip
    )


def events(result):
    import json

    return [json.loads(line) for line in open(result.events_path)]


def test_a_failed_llm_call_is_spoken_once(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr("harness.bot.build_llm", lambda *a, **k: RejectingLLM())
    result = run(cfg, tmp_path, say="set a timer for zero seconds")
    assert cfg.profile["recovery"]["llm_error_phrase"] in result.spoken_text
    names = [e["event"] for e in events(result)]
    assert names.count("llm_error_spoken") == 1
    assert "reply_timeout" not in names


class SilentSentenceLLM(RuleBasedLLMService):
    """Passes up what Pipecat's TTS reports for a sentence with nothing to say, then replies."""

    async def _respond(self, context) -> None:
        await self.push_error(error_msg="TTS context 6ccff731 completed with no audio")
        await super()._respond(context)


def test_one_silent_tts_sentence_is_not_an_error_to_speak(cfg, tmp_path, monkeypatch):
    """Dec 5: "Sorry, I had trouble with that" in the middle of a build (ADR-062)."""
    from harness.recovery import harmless

    monkeypatch.setattr("harness.bot.build_llm", lambda *a, **k: SilentSentenceLLM())
    result = run(cfg, tmp_path, say="what time is it")
    assert cfg.profile["recovery"]["llm_error_phrase"] not in result.spoken_text
    assert "llm_error_spoken" not in [e["event"] for e in events(result)]
    assert not harmless("3 consecutive TTS contexts completed with no audio")




def _cap_hit_by(provider, monkeypatch):
    from harness import costs

    async def over(self):
        await self._on_cap_reached(provider)

    monkeypatch.setattr(costs.CostObserver, "flush_tts", over)


def test_the_cap_notice_is_a_stored_clip(cfg, tmp_path, monkeypatch):
    _cap_hit_by("groq", monkeypatch)
    result = run(cfg, tmp_path, say="hello")
    evs = events(result)
    assert [e for e in evs if e["event"] == "spend_cap_reached"]
    played = [e["phrase"] for e in evs if e["event"] == "phrase_played"]
    assert played == [cfg.profile["recovery"]["cap_clip"]] == ["cap_reached"]


def test_the_cap_notice_never_spends_on_the_capped_tts(cfg, tmp_path, monkeypatch):
    _cap_hit_by("cartesia", monkeypatch)
    monkeypatch.setattr("harness.bot.build_tts", lambda *a, **k: build_tts({**cfg.providers, "stages": {"tts": "fake"}}, a[1], **k))
    cfg.providers["stages"]["tts"] = "cartesia"
    result = run(cfg, tmp_path, say="hello")
    evs = events(result)
    # The clip plays, and no text went to the TTS for it.
    assert [e["phrase"] for e in evs if e["event"] == "phrase_played"] == ["cap_reached"]
    assert "limit" not in result.spoken_text


async def test_a_tts_error_is_logged_as_a_voice_failure(tmp_path):
    log = EventLog(tmp_path)
    await TurnEventObserver(log).on_push_frame(
        FramePushed(source=ToneTTSService(), destination=FrameProcessor(), frame=ErrorFrame("quota_exceeded"),
                    direction=FrameDirection.UPSTREAM, timestamp=0)  # fmt: skip
    )
    log.close()
    events = [json.loads(line)["event"] for line in log.path.read_text().splitlines()]
    assert events == ["pipeline_error", "tts_failed"]
