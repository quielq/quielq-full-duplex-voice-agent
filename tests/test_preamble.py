"""ADR-041: a waiting phrase the model writes before a tool call is dropped. No spend."""

from pipecat.frames.frames import (
    FunctionCallFromLLM,
    FunctionCallsStartedFrame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
)
from pipecat.tests.utils import SleepFrame, run_test

from harness.preamble import PreambleFilter


def _call():
    fc = FunctionCallFromLLM(function_name="local_search", tool_call_id="c", arguments={}, context=None)
    return FunctionCallsStartedFrame(function_calls=[fc])


def _reply(*tokens):
    return [LLMFullResponseStartFrame(), *[LLMTextFrame(t) for t in tokens]]


async def _spoken(frames, **kw):
    events = []
    proc = PreambleFilter(on_event=lambda name, **f: events.append((name, f)), **kw)
    down, _ = await run_test(proc, frames_to_send=frames + [SleepFrame(0.02)], expected_down_frames=None)
    return "".join(f.text for f in down if isinstance(f, LLMTextFrame)), events


async def test_preamble_before_a_tool_call_is_dropped():
    text, events = await _spoken([*_reply("I'll", " check your", " documents."), _call(), LLMFullResponseEndFrame()])
    assert text == ""
    assert events == [("preamble_dropped", {"text": "I'll check your documents."})]


async def test_a_call_that_overtakes_the_text_still_drops_it():
    # FunctionCallsStartedFrame is a system frame and can arrive before queued text.
    text, _ = await _spoken([LLMFullResponseStartFrame(), _call(), LLMTextFrame("Let me look that up."),
                             LLMFullResponseEndFrame()])  # fmt: skip
    assert text == ""


async def test_a_waiting_phrase_with_no_tool_call_is_kept():
    text, events = await _spoken([*_reply("Let me", " think."), LLMFullResponseEndFrame()])
    assert text == "Let me think." and events == []
    text, _ = await _spoken([*_reply("One moment.", " It is three o'clock."), LLMFullResponseEndFrame()])
    assert text == "One moment. It is three o'clock."


async def test_ordinary_replies_pass_at_once():
    events = []
    proc = PreambleFilter(on_event=lambda name, **f: events.append(name))
    frames = [*_reply("It is", " sunny"), SleepFrame(0.02)]
    down, _ = await run_test(proc, frames_to_send=frames, expected_down_frames=None)
    # Both tokens are out before the response ends: nothing was held.
    assert [f.text for f in down if isinstance(f, LLMTextFrame)] == ["It is", " sunny"]
    text, _ = await _spoken([*_reply("I", "'m sorry,", " I can't."), _call(), LLMFullResponseEndFrame()])
    assert text == "I'm sorry, I can't."


async def test_text_after_the_tool_result_is_spoken():
    frames = [*_reply("Let me check."), _call(), LLMFullResponseEndFrame(),
              *_reply("Mayon Builders is managed by Ana Cruz."), LLMFullResponseEndFrame()]  # fmt: skip
    text, _ = await _spoken(frames)
    assert text == "Mayon Builders is managed by Ana Cruz."


async def test_interruption_clears_held_text():
    text, _ = await _spoken([*_reply("Let me"), InterruptionFrame(), *_reply("Sure."), LLMFullResponseEndFrame()])
    assert text == "Sure."


async def test_hold_all_drops_any_narration_in_a_response_that_calls_a_tool():
    narration = [*_reply("I need to find", " the pilot details first.", " The slide is key."), _call(),
                 LLMTextFrame("So I'll read it."), LLMFullResponseEndFrame(),
                 *_reply("Cebu has nine, per the Fleet Strategy deck, slide four."), LLMFullResponseEndFrame()]  # fmt: skip
    text, events = await _spoken(narration, hold_all=True)
    assert text == "Cebu has nine, per the Fleet Strategy deck, slide four."
    assert events and events[0][0] == "preamble_dropped"
    text, _ = await _spoken(narration)  # the default filter lets this narration through
    assert "I need to find" in text


async def test_after_the_first_line_of_a_turn_only_the_last_response_is_said():
    """Dec 5: a chart build said six lines over 69 s (ADR-062). Same turn, four responses."""
    turn = {"id": 7}
    # A system frame overtakes queued ones, so each call waits for its response's text, as live.
    wait = SleepFrame(0.01)
    frames = [*_reply("I'll add charts to the dashboard."), wait, _call(), LLMFullResponseEndFrame(),
              *_reply("The data is already there, so I'll edit the page."), wait, _call(), LLMFullResponseEndFrame(),
              *_reply("Moving the script below app.js."), wait, _call(), LLMFullResponseEndFrame(),
              *_reply("I added two charts.", " The check passed."), LLMFullResponseEndFrame()]  # fmt: skip
    text, events = await _spoken(frames, turn_id=lambda: turn["id"])
    assert text == "I'll add charts to the dashboard.I added two charts. The check passed."
    assert [f.get("quiet") for name, f in events] == [True, True]


async def test_a_new_turn_and_a_first_answer_after_a_silent_call_are_said_at_once():
    turn = {"id": 1}
    events = []
    proc = PreambleFilter(on_event=lambda name, **f: events.append(name), turn_id=lambda: turn["id"])
    # A tool called with no words, then its answer: the answer is the first line, so it is not held.
    frames = [LLMFullResponseStartFrame(), SleepFrame(0.01), _call(), LLMFullResponseEndFrame(), *_reply("It is", " three."),
              SleepFrame(0.02)]  # fmt: skip
    down, _ = await run_test(proc, frames_to_send=frames, expected_down_frames=None)
    assert [f.text for f in down if isinstance(f, LLMTextFrame)] == ["It is", " three."]
