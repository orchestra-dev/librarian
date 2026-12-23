from enum import Enum
from functools import reduce
from pathlib import PurePath
from typing import Final, NewType, final, override
lazy from collections.abc import Iterable

from std.collections import FrozenList, FrozenOrderedSet
from std.record import record

from librarian.core.agents import SessionId, ToolUseId, identity
lazy from librarian.core.agents import Identity
lazy from librarian.core.check import Decision

UNNAMED: Final = "Librarian blocked this edit: it has no agent to hold it. Run it as a Claude Code hook, which names the session, or set LIBRARIAN_AGENT."
ALLOWED: Final = 0
BLOCKED: Final = 2


HookPath = NewType("HookPath", str)
SubagentId = NewType("SubagentId", str)


@final
@record
class ReplaceFirst:
    pass


@final
@record
class ReplaceAll:
    pass


type Replacement = ReplaceFirst | ReplaceAll

REPLACE_FIRST: Final = ReplaceFirst()
REPLACE_ALL: Final = ReplaceAll()


@final
@record
class EditInput:
    old_string: str | None = None
    new_string: str | None = None
    replacement: Replacement = REPLACE_FIRST


@final
@record
class ToolInput:
    old_string: str | None = None
    new_string: str | None = None
    replacement: Replacement = REPLACE_FIRST
    file_path: HookPath | None = None
    content: str | None = None
    edits: FrozenList[EditInput] | None = None


@final
@record
class ToolCall:
    tool_name: str | None = None
    tool_input: ToolInput | None = None
    cwd: HookPath | None = None
    session_id: SessionId | None = None
    agent_id: SubagentId | None = None
    tool_use_id: ToolUseId | None = None


WRITE: Final = "Write"
EDIT: Final = "Edit"
MULTI_EDIT: Final = "MultiEdit"
WRITE_TOOLS: Final = FrozenOrderedSet((WRITE, EDIT, MULTI_EDIT))
LIBRARIAN_TOOLS: Final = "mcp__librarian__"
BASH: Final = "Bash"


@final
@record
class WriteRequest:
    tool: str
    target: PurePath
    agent: Identity
    tool_input: ToolInput


@final
@record
class Caller:
    tool_use: ToolUseId
    cwd: str
    agent: Identity


@final
@record
class Unnamed:
    @override
    def __str__(self) -> str:
        return UNNAMED


def hook_request(
    call: ToolCall,
    *,
    named: str | None,
    cwd: str,
) -> WriteRequest | Caller | Unnamed | None:
    where = call.cwd or cwd
    agent = identity(named=named, session=call.session_id, agent=call.agent_id)
    match call, agent:
        case ToolCall(
            tool_name=str() as tool,
            tool_input=ToolInput(file_path=str() as file_path) as tool_input,
        ), _ if tool in WRITE_TOOLS and file_path:
            if agent is None:
                return Unnamed()
            return WriteRequest(
                tool=tool,
                target=PurePath(where) / file_path,
                agent=agent,
                tool_input=tool_input,
            )
        case ToolCall(
            tool_name=str() as tool, tool_use_id=str() as tool_use
        ), found if (
            tool.startswith(LIBRARIAN_TOOLS) or tool == BASH
        ) and found is not None:
            return Caller(tool_use=ToolUseId(tool_use), cwd=where, agent=found)
        case _:
            return None


def _apply(text: str | None, edit: EditInput) -> str | None:
    match text, edit:
        case str(), EditInput(
            old_string=str() as old, new_string=str() as new
        ) if old in text:
            return text.replace(
                old, new, -1 if isinstance(edit.replacement, ReplaceAll) else 1
            )
        case _:
            return None


def _edits(tool: str, *, tool_input: ToolInput) -> Iterable[EditInput]:
    if tool == MULTI_EDIT:
        return tool_input.edits or ()
    return (
        EditInput(
            old_string=tool_input.old_string,
            new_string=tool_input.new_string,
            replacement=tool_input.replacement,
        ),
    )


def _written(tool_input: ToolInput) -> bytes | None:
    match tool_input.content:
        case str() as content:
            return content.encode()
        case None:
            return None


def new_content(
    tool: str,
    *,
    tool_input: ToolInput,
    current: bytes | None,
) -> bytes | None:
    if tool == WRITE:
        return _written(tool_input)
    if current is None:
        return None
    original: str | None = current.decode(errors="surrogateescape")
    text = reduce(_apply, _edits(tool, tool_input=tool_input), original)
    return text.encode(errors="surrogateescape") if text is not None else None


def exit_code(decision: Decision) -> int:
    return ALLOWED if decision.allowed else BLOCKED


def report(decision: Decision) -> str:
    return "" if decision.allowed else f"{decision.message}\n"


class Notification(Enum):
    SEND = "send"
    SKIP = "skip"
