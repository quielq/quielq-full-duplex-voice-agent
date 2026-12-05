"""Harness-enforced tool policy between MCPClient and the LLM (ADR-009, ADR-010).

Pipecat 1.13 has no policy hook, so ``ToolPolicy.tools`` rebuilds each FunctionSchema with a
``PolicyHandler`` around the handler ``MCPClient.tools()`` attached. Hints come from the
MCP session, because MCPClient drops them when it converts schemas.

Held actions never keep a tool call open. The handler answers the LLM at once ("waiting_for_undo" or
"needs_confirmation"), so the mic and the reply are free, and the policy owns the wait. The
outcome then replaces that tool message in the context, so the LLM sees one current truth
with no new message role and no async-tool text in the system prompt.

The undo window opens when the user has heard about it, not when the tool is held, so a slow
reply cannot use it up (ADR-017). If that never happens the action is dropped, not run. A
confirmation works the same way: only a transcript after the question can answer it, and the
wait for an answer starts when the question has played. Until then a transcript may be the
bot's own opening line coming back through the mic.

A held tool finishes after the turn that asked for it, so nothing else would make the LLM say
how it went. A success then starts one more LLM reply (ADR-023). The result stays in the tool
message: the note that starts the reply is fixed text, so tool output never gets the user role.

A confirmation is only as good as the question. The model writes that question unless the tool
has a ``readback``: then the harness reads the real arguments aloud with no LLM call, so a
page the model has read cannot soften what the user is agreeing to (ADR-024). A yes counts only
after the read-back has played, and arguments too long to read aloud are refused.

A tool with a ``guard`` is checked before anyone is asked, so a refused shell command never
reaches the read-back. For ``bash`` the command policy also lets a plain read, such as ``ls`` or
``grep``, run at once, and its read-back says what a change does in plain words (ADR-034). Repeated critical refusals mean something is steering the model: the
session then contains itself, and ``contain_tools`` refuse every call until it ends (ADR-024).

Only the commit step is protected. An interruption cannot touch a held action (only a
transcript can), and once a write has started it finishes even if the user barges in; the
real result then replaces the "CANCELLED" that Pipecat writes for the cancelled handler.

``PolicyGate`` runs the transcript check. It sits before the DuckingProcessor because
that one drops short finals as backchannels, and in ``immediate`` mode nothing else
listens for "cancel".

A tool with a reply template can skip the second LLM call: its success is spoken from the
template and ``run_llm=False`` ends the turn (ADR-020). The model calls tools one at a time, so
skipping that call would lose the next tool of a compound request. A request that sounds
compound therefore keeps the LLM, as do failures and held actions.

Every decision is one ``tool_policy`` event in the event log, including denials the servers
never see. The undo and confirm waits are outside the path to the first reply, so latency
reports need no correction for them.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import re
import shlex
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from loguru import logger
from pipecat.adapters.schemas.function_schema import FunctionSchema
from pipecat.adapters.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import (
    Frame,
    FunctionCallResultProperties,
    InterimTranscriptionFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.llm_service import FunctionCallParams
from pipecat.services.mcp_service import MCPClient

from servers import command_policy

PERMISSIONS = ("auto", "confirm", "disabled")
HINT_FIELDS = ("read_only_hint", "destructive_hint", "idempotent_hint", "open_world_hint")
# Fixed text plus the tool name, never tool output (ADR-023, ADR-048). The one exception is
# result_facts below: a few fields our own servers set, in plain path or address form (ADR-061).
RESULT_NOTE = (
    "(Automatic note, not from the user: {tool} has now run and succeeded. It is done, and nothing "
    "is waiting for a yes.{facts} This note is the latest status of {tool}: it replaces any earlier "
    "status in this conversation, including needs_confirmation, and any earlier reply that said it "
    "was waiting is out of date. Any wait announced earlier really happened, so do not apologize "
    "for it. Tell the user in one short sentence that it is done and what the result says, and do "
    "not call a tool.)"
)


# A mock is not a success: the model said "published" after a mock publish on Dec 4 (ADR-059).
MOCK_NOTE = (
    "(Automatic note, not from the user: {tool} ran only as a mock, so nothing really happened and "
    "nothing left this device. It is not waiting for a yes. Tell the user in one short sentence that "
    "it is switched off here, so it did not really happen, and do not say it is done. Do not call a tool.)"
)
# A failure after a yes reaches the model, so it can say why instead of guessing (ADR-059).
FAILED_NOTE = (
    "(Automatic note, not from the user: the user said yes, so {tool} ran, and it failed. It does "
    "not need a confirmation, and another yes will not help. The reason is the error in the result "
    "field of its tool result above. Tell the user in one short sentence that it failed and that "
    "reason in plain words, and do not call a tool.)"
)
RESULT_NOTE_PREFIX = RESULT_NOTE.split("{tool}")[0]
assert MOCK_NOTE.startswith(RESULT_NOTE_PREFIX) and FAILED_NOTE.startswith(RESULT_NOTE_PREFIX)

# Fields a held tool's own server sets: where a page went, what opened. Only plain paths and
# addresses pass, so no file, page, or command text reaches the user role (ADR-023, ADR-061).
EXPIRED_NOTE = ("Not done, and nothing is waiting: the question had no answer, so it was dropped. If the "
                "user asks again, call {tool} again, and the device will ask again.")
NOTE_FACTS = ("url", "opened", "published", "path")
_FACT_RE = re.compile(r"^[\w./:#~+-]{1,160}$")


def result_facts(result: Any) -> str:
    """" The result: url https://...; opened index.html." or "" when no safe field is there."""
    data = _as_data(result)
    if not isinstance(data, dict):
        return ""
    parts = []
    for key in NOTE_FACTS:
        value = data.get(key)
        if isinstance(value, bool):
            parts.append(f"{key} {'yes' if value else 'no'}")
        elif isinstance(value, (str, int)) and _FACT_RE.match(str(value)):
            parts.append(f"{key} {value}")
    return f" The result: {'; '.join(parts)}." if parts else ""


def result_note(tool: str, kind: str = "done", result: Any = None) -> str:
    note = {"done": RESULT_NOTE, "mock": MOCK_NOTE, "failed": FAILED_NOTE}[kind]
    return note.format(tool=tool, facts=result_facts(result) if kind == "done" else "")


# command: a read runs at once, anything else asks (ADR-034). service: a background job always asks.
GUARDS = {
    "command": lambda args: command_policy.check(str(args.get("command") or "")),
    "service": lambda args: command_policy.check(str(args.get("command") or "")) if args.get("command") else None,
}
RUN_AT_ONCE_GUARDS = {"command"}
SCRIPT_FILE = re.compile(r"\.(py|js|mjs|cjs|sh)$")


def missing_script(command: str, workspace: Path) -> str | None:
    """The first script file a service command runs that is not in the workspace yet, so the user
    is never asked to start a file the agent has not written (ADR-057, Dec 4). None when every
    script it names exists, or when the command cannot be read this simply."""
    try:
        words = shlex.split(re.sub(r"(&&|\|\||;)", r" \1 ", command))
    except ValueError:
        return None
    base = workspace
    for i, word in enumerate(words):
        if word == "cd" and i + 1 < len(words):
            base = base / words[i + 1]
        elif (SCRIPT_FILE.search(word) and "$" not in word and not word.startswith("-")
              and not PurePosixPath(word).is_absolute() and not (base / word).exists()):  # fmt: skip
            return word
    return None
RUN_NOW = "\0run-now"  # _guarded's answer for a command that needs no yes


def spoken_duration(seconds: int) -> str:
    parts = [(seconds // 3600, "hour"), (seconds % 3600 // 60, "minute"), (seconds % 60, "second")]
    return " ".join(f"{n} {unit}{'' if n == 1 else 's'}" for n, unit in parts if n)


SHELL_WORDS = (("&&", " and then "), ("||", " or else "), ("2>", " errors into "), (">>", " append to "),
               (">", " into "), ("<", " from "), ("|", " pipe to "), (";", " then "), ("~", " home "),
               ("$", " dollar "), ("*", " star "), ("/", " slash "), ("--", " dash dash "),
               (" -", " dash "))  # fmt: skip


def spoken_command(command: str) -> str:
    """A shell command as words. TTS drops most symbols, and they are what changes its meaning."""
    for symbol, word in SHELL_WORDS:
        command = command.replace(symbol, word)
    return " ".join(command.split())


def readback_text(template: str, args: dict, max_chars: int) -> str | None:
    """The question to read aloud, or None when it cannot be read in full."""
    fields = {k: "" if v is None else v for k, v in args.items()}
    command = str(fields.get("command", ""))
    fields["command_spoken"] = spoken_command(command)
    words = command_policy.check(command).words if command else ""
    fields["command_words"] = words
    fields["command_clause"] = f", which will {words}" if words else ""
    try:
        text = " ".join(template.format(**fields).split())
    except (KeyError, ValueError, IndexError):
        return None
    return text if len(text) <= max_chars else None


def _as_data(result: Any) -> Any:
    if isinstance(result, str):
        with contextlib.suppress(ValueError):
            return json.loads(result)
    return result


def _reply_fields(args: dict, result: Any) -> dict:
    """What a template may use: the call's arguments, the result, and spoken forms of both."""
    data = _as_data(result)
    fields = {**args, **(data if isinstance(data, dict) else {})}
    if "duration_seconds" in fields:
        fields["spoken_duration"] = spoken_duration(int(fields["duration_seconds"]))
    if "is_on" in fields:
        fields["on_off"] = "on" if fields["is_on"] else "off"
    return fields


def _no_args(args: dict) -> bool:
    return args == {}


def _light_args(args: dict) -> bool:
    room = args.get("room")
    return (set(args) == {"room", "is_on"} and isinstance(room, str) and 0 < len(room) <= 40
            and isinstance(args["is_on"], bool))  # fmt: skip


def _thermostat_args(args: dict) -> bool:
    target = args.get("target_c")
    return (set(args) == {"target_c"} and isinstance(target, (int, float)) and not isinstance(target, bool)
            and 16 <= target <= 30 and float(target * 2).is_integer())  # fmt: skip


# The tools a tap on the robot face may run, each with the only arguments a tap can send
# (ADR-038). The server checks them again, as it does for a spoken request.
SCREEN_TOOLS: dict[str, Callable[[dict], bool]] = {
    "stop_music": _no_args,
    "resume_music": _no_args,
    "next_track": _no_args,
    "set_light": _light_args,
    "set_thermostat": _thermostat_args,
}


class DuplicateToolName(RuntimeError):
    """Two servers advertise one tool name. Pipecat flattens names, so one would be lost."""


@dataclass(frozen=True)
class ToolRule:
    name: str
    permission: str
    undo_s: float
    timeout_s: float
    read_only: bool = False
    source: str = "hints"
    report_result: bool = True  # held tools only: an LLM reply says how it went
    readback: str = ""  # confirm tools only: the harness asks, from the real arguments
    guard: str = ""  # a name in GUARDS, checked before anyone is asked
    said: str = ""  # what is spoken after the yes, in place of the shared confirmed phrase (ADR-061)


def default_rule(name: str, hints: dict | None, defaults: dict) -> ToolRule:
    """The ADR-009 table. A missing hint needed for the decision counts as missing hints."""
    timeout_s = defaults["timeout_s"]
    undo_s = defaults["undo_s"]
    hints = hints or {}
    read_only = hints.get("read_only_hint")
    destructive = hints.get("destructive_hint")
    open_world = hints.get("open_world_hint")
    if read_only:
        return ToolRule(name, "auto", 0.0, timeout_s, read_only=True)
    if read_only is None or destructive is None:
        return ToolRule(name, "confirm", 0.0, timeout_s, source="hints_missing")
    if not destructive:
        return ToolRule(name, "auto", 0.0, timeout_s)
    if open_world is None:
        return ToolRule(name, "confirm", 0.0, timeout_s, source="hints_missing")
    return ToolRule(name, "confirm" if open_world else "auto", undo_s, timeout_s)


def apply_override(rule: ToolRule, override: dict | None) -> ToolRule:
    if not override:
        return rule
    unknown = set(override) - {"permission", "undo_s", "timeout_s", "report_result", "readback", "guard", "said"}
    if unknown:
        raise ValueError(f"{rule.name}: unknown tool policy keys {sorted(unknown)}")
    if override.get("guard", "") and override["guard"] not in GUARDS:
        raise ValueError(f"{rule.name}: unknown guard {override['guard']!r}")
    permission = override.get("permission", rule.permission)
    if permission not in PERMISSIONS:
        raise ValueError(f"{rule.name}: permission must be one of {PERMISSIONS}, not {permission!r}")
    return dataclasses.replace(
        rule,
        permission=permission,
        undo_s=float(override.get("undo_s", rule.undo_s)),
        timeout_s=float(override.get("timeout_s", rule.timeout_s)),
        report_result=bool(override.get("report_result", rule.report_result)),
        readback=str(override.get("readback", rule.readback)),
        guard=str(override.get("guard", rule.guard)),
        said=str(override.get("said", rule.said)),
        source="override",
    )


def _word_re(words: Sequence[str]) -> re.Pattern:
    if not all(isinstance(w, str) for w in words):
        raise TypeError(f"policy words must be strings (quote 'no' in YAML): {words!r}")
    return re.compile(r"\b(" + "|".join(map(re.escape, words)) + r")\b", re.I)


async def tool_hints(client: MCPClient) -> dict[str, dict | None]:
    """Read MCP annotations from the live session. ``_active_session`` is private, but Pipecat
    is pinned exactly and tests/test_tool_policy.py fails if this stops working."""
    listed = await client._active_session.list_tools()
    out: dict[str, dict | None] = {}
    for tool in listed.tools:
        ann = tool.annotations
        out[tool.name] = {f: getattr(ann, f, None) for f in HINT_FIELDS} if ann else None
    return out


@dataclass
class HeldAction:
    rule: ToolRule
    inner: Callable[[FunctionCallParams], Awaitable[None]]
    params: FunctionCallParams
    state: str  # confirm | undo | committing
    task: asyncio.Task | None = None
    outcome: dict | None = None
    in_context: bool = False
    announced: bool = False  # the reply or phrase telling the user is on its way
    await_bot_start: bool = False  # a fixed phrase: speech already playing does not count
    read_back: bool = False  # the harness read the arguments, so a yes must follow all of it
    window_open: bool = False
    answer_clock: bool = False  # the confirm wait is running from the end of the question


@dataclass
class Verdict:
    """What a transcript did to the held actions."""

    decision: str  # undone | confirmed | denied
    phrase: str


class PolicyHandler:
    """Stands in for MCPClient's handler. The cleanup is carried over so the LLM service
    still closes the MCP connection at teardown."""

    def __init__(self, policy: ToolPolicy, rule: ToolRule, inner):
        self._policy = policy
        self.rule = rule
        self.inner = inner
        self._pipecat_cleanup = inner._pipecat_cleanup

    async def __call__(self, params: FunctionCallParams) -> None:
        await self._policy.handle(self.rule, self.inner, params)


class ToolPolicy:
    def __init__(self, config: dict, on_event: Callable[..., object] | None = None):
        self._cfg = config
        self._on_event = on_event or (lambda *a, **k: None)
        self._undo_re = _word_re(config["undo_words"])
        self._yes_re = _word_re(config["yes_words"])
        self._no_re = _word_re(config["no_words"])
        self.phrases: dict[str, str] = config["phrases"]
        self.answer_max_words: int = config["answer_max_words"]
        self._yes_max_words: int = config["yes_max_words"]
        self._readback_max_chars: int = config.get("readback_max_chars", 240)
        contain = config.get("containment") or {}
        self._contain_after: int = contain.get("after_critical", 3)
        self._contain_tools: set[str] = set(contain.get("tools") or [])
        self._critical_refusals = 0
        self._approved_services: dict[str, str] = {}  # name: command the user said yes to (ADR-057)
        self.contained = False
        self.rules: dict[str, ToolRule] = {}
        self._inner: dict[str, Any] = {}  # each tool's MCP handler, for run_from_screen
        self._screen_calls = 0
        self.decisions: list[dict] = []
        self._held: list[HeldAction] = []
        self._background: set[asyncio.Task] = set()
        # Set by the bot once the pipeline exists; speaks a fixed phrase.
        self.speak: Callable[..., Awaitable[None]] | None = None
        # Set by the bot too; starts an LLM reply after adding this note to the context.
        self.report: Callable[[str], Awaitable[None]] | None = None
        # Set by the bot. Text mode has no playback, so a finished reply counts as heard.
        self.plays_audio = False
        # The workspace, so a service's script is checked before anyone is asked; set by the bot.
        self.workspace: Path | None = None
        # The conversation itself (ADR-062). A call from an eager end of turn carries the provisional
        # copy Pipecat ran the reply on, so writing to ``params.context`` changed a copy nobody read:
        # every write-back on the Dec 5 Pi run logged write_back_missed, and the model kept seeing
        # needs_confirmation after the tool ran. Set by the bot; tests without it use params.context.
        self.context = None
        replies = config.get("reply_templates") or {}
        self._templates: dict[str, str] = replies.get("templates") or {} if replies.get("enabled") else {}
        self._compound_re = _word_re(replies.get("compound_words") or ["and"])

    def _decide(self, tool: str, decision: str, **fields: Any) -> None:
        rec = {"tool": tool, "decision": decision, **fields}
        self.decisions.append(rec)
        self._on_event("tool_policy", **rec)

    async def tools(self, clients: dict[str, MCPClient]) -> ToolsSchema:
        """Merge the servers' tools under policy. Raises DuplicateToolName before anything runs."""
        owners: dict[str, str] = {}
        kept: list[FunctionSchema] = []
        overrides = self._cfg.get("tools") or {}
        listed = await asyncio.gather(*(self._list(c) for c in clients.values()))
        for server, (schema, hints) in zip(clients, listed, strict=True):
            for tool in schema.standard_tools:
                if tool.name in owners:
                    raise DuplicateToolName(
                        f"{tool.name!r} is on both {owners[tool.name]} and {server}"
                    )
                owners[tool.name] = server
                rule = default_rule(tool.name, hints.get(tool.name), self._cfg["defaults"])
                rule = apply_override(rule, overrides.get(tool.name))
                self.rules[tool.name] = rule
                self._decide(tool.name, "registered", server=server, permission=rule.permission,
                             undo_s=rule.undo_s, timeout_s=rule.timeout_s, source=rule.source)  # fmt: skip
                if rule.permission == "disabled":
                    self._decide(tool.name, "removed_from_schema", server=server)
                    continue
                self._inner[tool.name] = tool.handler
                kept.append(
                    FunctionSchema(
                        name=tool.name,
                        description=tool.description,
                        properties=tool.properties,
                        required=tool.required,
                        handler=PolicyHandler(self, rule, tool.handler),
                    )
                )
        for name in set(overrides) - set(owners):
            logger.warning(f"tool policy names {name!r}, which no connected server offers")
            self._decide(name, "override_unused")
        return ToolsSchema(standard_tools=kept)

    @staticmethod
    async def _list(client: MCPClient) -> tuple[ToolsSchema, dict]:
        return await client.tools(), await tool_hints(client)

    def screen_tools(self) -> list[str]:
        """The screen tools this session would run at once, so the face can grey out the rest."""
        return sorted(n for n in SCREEN_TOOLS if self._runs_from_screen(n))

    def _runs_from_screen(self, name: str) -> bool:
        rule = self.rules.get(name)
        runs_at_once = rule is not None and rule.permission == "auto" and rule.undo_s == 0 and not rule.guard
        return (name in SCREEN_TOOLS and name in self._inner and runs_at_once
                and not (self.contained and name in self._contain_tools))  # fmt: skip

    async def run_from_screen(self, name: str, args: dict | None = None) -> Any:
        """Run a tool for a tap on the robot face (ADR-038). Only the screen tools, only with the
        arguments a tap can send, and only when the policy would run them at once anyway: anything
        that would be held, asked about, or guarded is refused, so the screen never skips a question."""
        args = dict(args or {})
        if not self._runs_from_screen(name) or not SCREEN_TOOLS[name](args):
            self._decide(name, "denied_screen", args=args)
            return {"status": "denied", "reason": "not available from the screen"}
        self._decide(name, "allowed", args=args, by="screen")
        self._screen_calls += 1
        params = FunctionCallParams(
            function_name=name, tool_call_id=f"screen-{self._screen_calls}", arguments=args,
            llm=None, pipeline_worker=None, context=None, result_callback=None,
        )  # fmt: skip
        return await self._call(self.rules[name], self._inner[name], params)

    async def deny_unknown(self, params: FunctionCallParams) -> None:
        """Catch-all handler: a model that calls a disabled or invented tool reaches no server."""
        self._decide(params.function_name, "denied_unknown", args=dict(params.arguments))
        await params.result_callback(
            {"status": "denied", "reason": f"{params.function_name} is not available"}
        )

    async def handle(self, rule: ToolRule, inner, params: FunctionCallParams) -> None:
        args = dict(params.arguments)
        if self.contained and rule.name in self._contain_tools:
            self._decide(rule.name, "denied_contained", args=args)
            await params.result_callback({"status": "denied", "reason": "Locked for the rest of this session."})
            return
        warning = await self._guarded(rule, params, args)
        if warning is None:
            return
        if warning is RUN_NOW:  # a read (ADR-034), or a service the user already approved (ADR-057)
            self._decide(rule.name, "allowed", args=args, by="approved_service" if rule.guard == "service" else "command_policy")
            await self._answer(rule, params, await self._call(rule, inner, params))
            return
        if rule.permission == "disabled":  # removed from the schema, so only a stale call lands here
            self._decide(rule.name, "denied_disabled", args=args)
            await params.result_callback({"status": "denied", "reason": "disabled"})
        elif rule.permission == "confirm":
            await self._hold(rule, inner, params, "confirm", warning)
        elif rule.undo_s > 0:
            await self._hold(rule, inner, params, "undo")
        elif rule.read_only:
            self._decide(rule.name, "allowed", args=args)
            await self._answer(rule, params, await self._call(rule, inner, params))
        else:
            self._decide(rule.name, "allowed", args=args)
            await self._protected_commit(rule, inner, params)

    async def _guarded(self, rule: ToolRule, params: FunctionCallParams, args: dict) -> str | None:
        """Run the tool's guard. None means it refused and has answered; otherwise the words to
        put before the read-back."""
        if rule.guard == "service" and self._approved_again(args):
            return RUN_NOW
        missing = missing_script(str(args.get("command") or ""), self.workspace) if (
            rule.guard == "service" and self.workspace and args.get("command")) else None  # fmt: skip
        if missing:
            self._decide(rule.name, "denied_missing_script", args=args, script=missing)
            await params.result_callback({"status": "blocked", "reason": f"{missing} is not in the workspace yet.",
                                          "note": "Not done, and the user was not asked. Write the file with "
                                          "write_file first, then call serve again."})  # fmt: skip
            return None
        guard = GUARDS.get(rule.guard)
        decision = guard(args) if guard else None
        if decision is None:
            return ""
        if decision.verdict == command_policy.RUN:
            return RUN_NOW if rule.guard in RUN_AT_ONCE_GUARDS and rule.permission != "disabled" else ""
        if decision.verdict == command_policy.ASK:
            self._decide(rule.name, "guard_ask", reason=decision.reason, subjects=list(decision.programs))
            return self.phrases["unlisted"].format(what=", ".join(decision.unlisted)) if decision.unlisted else ""
        self._decide(rule.name, "denied_guard", args=args, reason=decision.reason, severity=decision.severity)
        self._critical_refusals += decision.severity == command_policy.CRITICAL
        locked = self._critical_refusals >= self._contain_after and not self.contained
        await params.result_callback({"status": "blocked", "reason": decision.reason,
                                      "note": "Not done. Do not retry this or a variation of it."})  # fmt: skip
        if locked:
            self.contained = True
            self._decide(rule.name, "contained", refusals=self._critical_refusals, tools=sorted(self._contain_tools))
            if self.speak:
                await self.speak(self.phrases["contained"])
        return None

    def _approved_again(self, args: dict) -> bool:
        """A start or restart of a service with the command the user already said yes to in this
        session runs at once (ADR-057). A new or changed command still asks."""
        approved = self._approved_services.get(str(args.get("name") or ""))
        command = args.get("command")
        return (approved is not None and args.get("action") in ("start", "restart")
                and (command is None or command == approved))

    def _context(self, params: FunctionCallParams):
        return self.context if self.context is not None else params.context

    def _sounds_compound(self, params: FunctionCallParams) -> bool:
        users = [m for m in self._context(params).get_messages() if m.get("role") == "user"]
        content = users[-1].get("content") if users else ""
        text = content if isinstance(content, str) else ""
        return bool(self._compound_re.search(text) or re.search(r"[,;.?!]\s+\S", text))

    def _template_reply(self, rule: ToolRule, params: FunctionCallParams, result: Any) -> str | None:
        template = self._templates.get(rule.name)
        if not template or not self.speak or _is_failure(result) or self._sounds_compound(params):
            return None
        data = _as_data(result)
        if isinstance(data, dict) and data.get("mock"):  # a template would hide that nothing happened
            return None
        try:
            return template.format(**_reply_fields(dict(params.arguments), result))
        except (KeyError, ValueError, IndexError):
            return None

    async def _answer(self, rule: ToolRule, params: FunctionCallParams, result: Any) -> None:
        """Hand the result to the LLM, or speak it and skip the LLM when a template applies."""
        reply = self._template_reply(rule, params, result)
        if reply is None:
            await params.result_callback(result)
            return
        self._decide(rule.name, "template_reply", text=reply)

        async def reached_context() -> None:
            # Speech outside an LLM response never reaches the context by itself here, so the
            # reply goes in directly, after its tool message. A barge-in does not trim it.
            self._context(params).add_message({"role": "assistant", "content": reply})

        await params.result_callback(
            result, properties=FunctionCallResultProperties(run_llm=False, on_context_updated=reached_context)
        )
        await self.speak(reply, append_to_context=False)

    async def _hold(self, rule: ToolRule, inner, params: FunctionCallParams, state: str, warning: str = "") -> None:
        question = ""
        if state == "confirm" and rule.readback and self.speak:
            question = readback_text(rule.readback, dict(params.arguments), self._readback_max_chars)
            if question is None:
                self._decide(rule.name, "denied_unreadable", args=dict(params.arguments))
                await params.result_callback({"status": "denied", "reason": "Not done. Nothing ran. The request "
                                              "itself is too long to read aloud for a yes or no. Offer a "
                                              "shorter one."})  # fmt: skip
                return
            question = f"{warning} {question}".strip()
        for old in [a for a in self._held if a.rule.name == rule.name and a.state == state]:
            await self._drop(old, "superseded")
        action = HeldAction(rule, inner, params, state)
        self._held.append(action)
        self._decide(rule.name, f"hold_{state}", args=dict(params.arguments), undo_s=rule.undo_s)
        if state == "confirm":
            defaults = self._cfg["defaults"]
            wait_s = defaults["announce_wait_s"] if self.plays_audio else defaults["confirm_wait_s"]
            action.task = self._spawn(self._confirm_expiry(action, wait_s))
            if question:
                await self._read_back(action, question)
                return
            result = {
                "status": "needs_confirmation",
                "note": "Not done. Ask the user to confirm in one short question, then stop. "
                "Their yes or no is heard directly, so do not call this tool again.",
            }
        else:
            action.task = self._spawn(self._announce_expiry(action))
            result = {
                "status": "waiting_for_undo",
                "runs_in_seconds": rule.undo_s,
                "note": "Not done yet. Tell the user in one short sentence that it happens in "
                f"{rule.undo_s:g} seconds unless they say cancel. Do not call this tool again.",
            }

        async def reached_context() -> None:
            action.in_context = True
            self._write_back(action)

        await params.result_callback(
            result, properties=FunctionCallResultProperties(on_context_updated=reached_context)
        )

    async def _read_back(self, action: HeldAction, question: str) -> None:
        """Ask from the real arguments, with no LLM reply, as a reply template does."""
        action.read_back = action.announced = True
        action.await_bot_start = self.plays_audio
        self._decide(action.rule.name, "read_back", text=question)

        async def reached_context() -> None:
            action.in_context = True
            self._context(action.params).add_message({"role": "assistant", "content": question})
            self._write_back(action)

        result = {"status": "needs_confirmation",
                  "note": "Not done. The question was read aloud and the yes or no is heard directly, "
                  "so do not call this tool again."}  # fmt: skip
        await action.params.result_callback(
            result, properties=FunctionCallResultProperties(run_llm=False, on_context_updated=reached_context)
        )
        await self.speak(question, append_to_context=False)

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    async def _confirm_expiry(self, action: HeldAction, wait_s: float) -> None:
        await asyncio.sleep(wait_s)
        # Said plainly, so a later request asks again instead of "I've asked your device" (ADR-062).
        self._finish(action, "denied_timeout", {"status": "not_done", "reason": "no answer",
                                                "note": EXPIRED_NOTE.format(tool=action.rule.name)})

    async def _announce_expiry(self, action: HeldAction) -> None:
        await asyncio.sleep(self._cfg["defaults"]["announce_wait_s"])
        self._finish(action, "dropped_unannounced", {"status": "not_done", "reason": "the user was never told"})  # fmt: skip
        if self.speak:
            await self.speak(self.phrases["failed"])

    async def _confirmed_window(self, action: HeldAction) -> None:
        """The user heard the question and said yes. If the "say cancel" line never plays, as when
        the yes itself cut it off, the window opens anyway: a yes is never dropped (Dec 3 run)."""
        await asyncio.sleep(self._cfg["defaults"].get("confirmed_window_s", 3.0))
        if action.state == "undo" and not action.window_open:
            self._decide(action.rule.name, "window_opened_unheard")
            self._open_window(action)

    def _open_window(self, action: HeldAction) -> None:
        if action.task:
            action.task.cancel()
        action.window_open = True
        action.task = self._spawn(self._undo_window(action))
        self._decide(action.rule.name, "undo_window_open", undo_s=action.rule.undo_s)

    def _unannounced(self) -> list[HeldAction]:
        return [a for a in self._held if a.state == "undo" and not a.window_open]

    def busy(self) -> bool:
        """Something is held, waiting for a yes or an undo window, so the floor is not free."""
        return bool(self._held)

    def _awaiting_answer(self) -> list[HeldAction]:
        return [a for a in self._held if a.state == "confirm"]

    def reply_ended(self) -> None:
        """An LLM reply with text has ended, so a held action in the context has been announced."""
        for action in self._unannounced():
            if action.in_context:
                action.announced = True
                if not self.plays_audio:
                    self._open_window(action)
        for action in self._awaiting_answer():
            if action.in_context:
                action.announced = True

    def bot_started(self) -> None:
        for action in self._unannounced() + self._awaiting_answer():
            action.await_bot_start = False

    def bot_stopped(self) -> None:
        for action in self._unannounced():
            if action.announced and not action.await_bot_start:
                self._open_window(action)
        for action in self._awaiting_answer():
            if action.announced and not action.answer_clock and not action.await_bot_start:
                action.answer_clock = True
                action.task.cancel()
                action.task = self._spawn(self._confirm_expiry(action, self._cfg["defaults"]["confirm_wait_s"]))

    async def _undo_window(self, action: HeldAction) -> None:
        await asyncio.sleep(action.rule.undo_s)
        await self._commit(action)

    async def _commit(self, action: HeldAction) -> None:
        action.state = "committing"
        result = await self._call(action.rule, action.inner, action.params)
        failed = _is_failure(result) or _exit_failure(result)
        mock = not failed and _is_mock(result)
        status = "failed" if failed else "mock" if mock else "done"
        self._finish(action, "commit_failed" if failed else "committed_mock" if mock else "committed",
                     {"status": status, "result": result}, result=str(result)[:300])  # fmt: skip
        if action.rule.report_result and self.report:
            self._decide(action.rule.name, "result_reported", kind=status)
            await self.report(result_note(action.rule.name, status, result))
        elif failed and self.speak:
            await self.speak(self.phrases["failed"])

    async def _call(self, rule: ToolRule, inner, params: FunctionCallParams) -> Any:
        """Run the real tool with the policy timeout and return its result."""
        results: list[Any] = []

        async def capture(result: Any, *, properties=None) -> None:
            results.append(result)

        try:
            async with asyncio.timeout(rule.timeout_s):
                await inner(dataclasses.replace(params, result_callback=capture))
        except TimeoutError:
            self._decide(rule.name, "timeout", timeout_s=rule.timeout_s)
            return {"error": f"timed out after {rule.timeout_s:g} s"}
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._decide(rule.name, "tool_error", error=f"{type(e).__name__}: {e}")
            return {"error": str(e)}
        return results[0] if results else {"error": "no result"}

    async def _protected_commit(self, rule: ToolRule, inner, params: FunctionCallParams) -> None:
        """A write that has started finishes. A barge-in cancels this handler, not the write."""
        task = self._spawn(self._call(rule, inner, params))
        try:
            await self._answer(rule, params, await asyncio.shield(task))
        except asyncio.CancelledError:
            self._decide(rule.name, "commit_outlived_interruption")
            self._spawn(self._write_back_late(rule, inner, params, task))
            raise

    async def _write_back_late(self, rule, inner, params, task: asyncio.Task) -> None:
        result = await task
        # Pipecat writes "CANCELLED" when the cancel frame reaches the aggregator. Land after it.
        await asyncio.sleep(0.05)
        action = HeldAction(rule, inner, params, "committing", in_context=True)
        action.outcome = {"status": "failed" if _is_failure(result) else "done", "result": result}
        self._write_back(action)

    def _write_back(self, action: HeldAction) -> None:
        if action.outcome is None or not action.in_context:
            return
        for message in reversed(self._context(action.params).messages):
            if message.get("role") == "tool" and message.get("tool_call_id") == action.params.tool_call_id:
                message["content"] = json.dumps(action.outcome, ensure_ascii=False, default=str)
                return
        logger.warning(f"tool policy: no tool message left for {action.rule.name}")
        self._decide(action.rule.name, "write_back_missed", status=action.outcome.get("status"))

    def _finish(self, action: HeldAction, decision: str, outcome: dict, **fields: Any) -> None:
        if action in self._held:
            self._held.remove(action)
        action.outcome = outcome
        self._write_back(action)
        self._decide(action.rule.name, decision, **fields)

    async def _drop(self, action: HeldAction, decision: str) -> None:
        task = action.task
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._finish(action, decision, {"status": "not_done", "reason": decision})

    def on_transcript(self, text: str, *, final: bool = True) -> Verdict | None:
        """Apply what the user just said to the held actions. Synchronous, so a transcript takes
        effect before anything else can run. Only a transcript can undo or confirm.

        Stopping acts on interim text, the faster and safer direction. A yes waits for the final
        transcript and must be short, so "okay, but what time is it" does not approve anything.
        """
        undoable = [a for a in self._held if a.state == "undo"]
        if undoable and self._undo_re.search(text):
            for action in undoable:
                self._end_hold(action, "undone", "the user cancelled", text)
            return Verdict("undone", self.phrases["undone"])
        for action in [a for a in self._held if a.state == "confirm"]:
            if self._no_re.search(text):
                self._end_hold(action, "denied_user", "the user declined", text)
                return Verdict("denied", self.phrases["denied"])
            if not final or (self.plays_audio and not action.announced):
                continue
            if self.plays_audio and action.read_back and not action.answer_clock:
                continue  # the read-back is still playing, and this may be its own echo
            if self._yes_re.search(text) and len(text.split()) <= self._yes_max_words:
                return self._confirm(action, text)
            # A different request is not a yes, and a later "yes" may not mean this.
            self._end_hold(action, "denied_no_answer", "the user moved on", text)
        return None

    def _end_hold(self, action: HeldAction, decision: str, reason: str, text: str) -> None:
        if action.task:
            action.task.cancel()
        self._finish(action, decision, {"status": "not_done", "reason": reason}, text=text)

    def _confirm(self, action: HeldAction, text: str) -> Verdict:
        if action.task:
            action.task.cancel()
        self._decide(action.rule.name, "confirmed", text=text)
        args = dict(action.params.arguments)
        if action.rule.guard == "service" and args.get("action") in ("start", "restart") and args.get("command"):
            self._approved_services[str(args.get("name"))] = str(args["command"])  # the yes is the approval
        undo_s = action.rule.undo_s
        # A longer yes also reaches the LLM, which must not still read "needs_confirmation". The
        # window opens when the next reply ends, so the note gives no clock time (ADR-048).
        when = (f"runs by itself {undo_s:g} seconds after your next reply ends, unless the user says cancel. "
                "It may already have run" if undo_s > 0 else "is running now")
        action.outcome = {"status": "confirmed",
                          "note": f"Approved: the user said yes, and nobody needs to confirm anything more. It "
                          f"{when}. If asked, say it is about to happen or has happened, never that it waits "
                          "for a yes. Do not call this tool again."}  # fmt: skip
        self._write_back(action)
        self._yes_to_context(action, text)
        if undo_s > 0:
            action.state = "undo"
            action.announced = True
            if self.plays_audio:
                action.await_bot_start = True
                action.task = self._spawn(self._confirmed_window(action))
            else:
                self._open_window(action)
            return Verdict("confirmed", self.phrases["confirmed_undo"].format(undo_s=f"{undo_s:g}"))
        action.state = "committing"
        action.task = self._spawn(self._commit(action))
        return Verdict("confirmed", action.rule.said or self.phrases["confirmed_now"])

    def _yes_to_context(self, action: HeldAction, text: str) -> None:
        """Put a short yes after the question, so the model never sees its question unanswered.

        A short answer is dropped before the LLM (``answer_max_words``), so without this the
        model read "Should I do that?" with no reply, then the result note, and told the user the
        tool still waited for a yes (ADR-060). A longer yes reaches the LLM as a user message
        already. Only once the tool message is in context, so a tool call stays next to its result.
        """
        if action.in_context and len(text.split()) <= self.answer_max_words:
            self._context(action.params).add_message({"role": "user", "content": text})

    async def settled(self, timeout_s: float = 60.0) -> None:
        """Wait out undo windows and commits. Unanswered confirmations do not hold a run open."""
        async with asyncio.timeout(timeout_s):
            while any(a.state != "confirm" for a in self._held):
                await asyncio.sleep(0.02)

    async def close(self) -> None:
        """End of session: nothing held may run after the agent has gone."""
        for action in list(self._held):
            if action.state == "committing":
                with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                    await asyncio.wait_for(asyncio.shield(action.task), action.rule.timeout_s)
            else:
                await self._drop(action, "dropped_at_shutdown")
        for task in list(self._background):
            task.cancel()


def _is_failure(result: Any) -> bool:
    data = _as_data(result)  # MCP results arrive as JSON text
    if isinstance(data, dict):
        return "error" in data
    return isinstance(result, str) and result.startswith(("Error calling mcp tool", "Sorry, could not"))


def _is_mock(result: Any) -> bool:
    """A tool that is switched off answered for the real one (``"mock": true``)."""
    data = _as_data(result)
    return isinstance(data, dict) and data.get("mock") is True


def _exit_failure(result: Any) -> bool:
    """A command that ran and failed. The model reads its output and explains, so this is not
    the fixed apology in _is_failure."""
    data = _as_data(result)
    return isinstance(data, dict) and bool(data.get("returncode"))


class PolicyGate(FrameProcessor):
    """Runs the policy's transcript check in the voice pipeline, in both barge-in modes.

    A hit interrupts playback. If the utterance was only the answer, its final transcript
    is dropped and the fixed phrase is spoken, so "cancel" costs no LLM call. A longer one
    goes on to the LLM.
    """

    def __init__(self, policy: ToolPolicy, on_spoken: Callable[[], object] | None = None, **kwargs):
        super().__init__(**kwargs)
        self._policy = policy
        self._on_spoken = on_spoken or (lambda: None)
        self._verdict: Verdict | None = None
        self._commit_wait_s = 0.1

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, (InterimTranscriptionFrame, TranscriptionFrame)):
            final = isinstance(frame, TranscriptionFrame)
            verdict = self._policy.on_transcript(frame.text, final=final)
            if verdict:
                self._verdict = verdict
                await self.broadcast_interruption()
            if final and self._verdict:
                held, self._verdict = self._verdict, None
                if len(frame.text.split()) <= self._policy.answer_max_words:
                    # Same ordering wait as the DuckingProcessor: the interruption settles first.
                    await asyncio.sleep(self._commit_wait_s)
                    await self.push_frame(TTSSpeakFrame(held.phrase))
                    self._on_spoken()
                    return
        await self.push_frame(frame, direction)
