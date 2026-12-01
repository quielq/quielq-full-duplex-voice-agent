"""A response that speaks and then calls a tool does not end a scripted turn (ME4 baseline, Nov 25)."""

from pipecat.frames.frames import (
    FunctionCallFromLLM,
    FunctionCallsStartedFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
)
from pipecat.observers.base_observer import FramePushed
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from harness.events import EventLog, TurnEventObserver


async def push(obs: TurnEventObserver, frame) -> None:
    await obs.on_push_frame(FramePushed(source=FrameProcessor(), destination=FrameProcessor(), frame=frame,
                                        direction=FrameDirection.DOWNSTREAM, timestamp=0))  # fmt: skip


async def response(obs: TurnEventObserver, text: str, calls_tool: bool) -> None:
    await push(obs, LLMFullResponseStartFrame())
    await push(obs, LLMTextFrame(text))
    if calls_tool:
        call = FunctionCallFromLLM(function_name="read_document", tool_call_id="c1", arguments={}, context=None)
        await push(obs, FunctionCallsStartedFrame(function_calls=[call]))
    await push(obs, LLMFullResponseEndFrame())


async def test_text_before_a_tool_call_is_not_the_answer(tmp_path):
    obs = TurnEventObserver(EventLog(tmp_path))
    await response(obs, "I'll check the fleet register.", calls_tool=True)
    assert not obs.reply_done.is_set()
    await response(obs, "Twenty-three trucks are registered at Cebu.", calls_tool=False)
    assert obs.reply_done.is_set()


async def test_a_plain_reply_ends_the_turn(tmp_path):
    obs = TurnEventObserver(EventLog(tmp_path))
    await response(obs, "Done. Timer set for one minute.", calls_tool=False)
    assert obs.reply_done.is_set()
