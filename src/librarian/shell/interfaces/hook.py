import os
import sys
from pathlib import Path
from typing import Final, NotRequired, Protocol, TypedDict
lazy from collections.abc import Callable, Mapping, Sequence
lazy from typing import IO

from pydantic import TypeAdapter, ValidationError
from std.collections import FrozenList

from librarian.core.agents import AGENT_ENV
from librarian.core.writes import (
    ALLOWED,
    BLOCKED,
    Caller,
    EditInput,
    ToolCall,
    ToolInput,
    Unnamed,
    WriteRequest,
    exit_code,
    hook_request,
    report,
)
from librarian.shell.application import Librarian, callers_at
lazy from librarian.core.check import Decision


class EditPayload(TypedDict, extra_items=object):
    old_string: NotRequired[str]
    new_string: NotRequired[str]
    replace_all: NotRequired[bool]


class ToolPayload(TypedDict, extra_items=object):
    old_string: NotRequired[str]
    new_string: NotRequired[str]
    replace_all: NotRequired[bool]
    file_path: NotRequired[str]
    content: NotRequired[str]
    edits: NotRequired[Sequence[EditPayload]]


class Payload(TypedDict, extra_items=object):
    tool_name: NotRequired[str]
    tool_input: NotRequired[ToolPayload]
    cwd: NotRequired[str]
    session_id: NotRequired[str]
    agent_id: NotRequired[str]
    tool_use_id: NotRequired[str]


PAYLOAD: Final = TypeAdapter(Payload)


class Application(Protocol):
    def check_write(self, request: WriteRequest) -> Decision | None: ...


class Opener(Protocol):
    def __call__(
        self, start: Path, *, environment: Mapping[str, str]
    ) -> Application | None: ...


def _edit(edit: EditPayload) -> EditInput:
    return EditInput(
        old_string=edit.get("old_string"),
        new_string=edit.get("new_string"),
        replace_all=edit.get("replace_all", False),
    )


def _edits(tool_input: ToolPayload) -> FrozenList[EditInput] | None:
    match tool_input.get("edits"):
        case None:
            return None
        case edits:
            return FrozenList(map(_edit, edits))


def _tool_input(tool_input: ToolPayload | None) -> ToolInput | None:
    match tool_input:
        case None:
            return None
        case found:
            return ToolInput(
                old_string=found.get("old_string"),
                new_string=found.get("new_string"),
                replace_all=found.get("replace_all", False),
                file_path=found.get("file_path"),
                content=found.get("content"),
                edits=_edits(found),
            )


def _tool_call(payload: Payload) -> ToolCall:
    return ToolCall(
        tool_name=payload.get("tool_name"),
        tool_input=_tool_input(payload.get("tool_input")),
        cwd=payload.get("cwd"),
        session_id=payload.get("session_id"),
        agent_id=payload.get("agent_id"),
        tool_use_id=payload.get("tool_use_id"),
    )


def _decode(text: str) -> ToolCall:
    try:
        return _tool_call(PAYLOAD.validate_json(text))
    except ValidationError:
        return ToolCall()


def _decision(
    request: WriteRequest, *, env: Mapping[str, str], open_application: Opener
) -> Decision | None:
    match open_application(Path(request.target).parent, environment=env):
        case None:
            return None
        case librarian:
            return librarian.check_write(request)


def _judge(
    request: WriteRequest,
    *,
    stderr: IO[str],
    env: Mapping[str, str],
    open_application: Opener,
) -> int:
    match _decision(request, env=env, open_application=open_application):
        case None:
            return ALLOWED
        case decision:
            _ = stderr.write(report(decision))
            return exit_code(decision)


def run(
    *,
    stdin: IO[str] = sys.stdin,
    stderr: IO[str] = sys.stderr,
    env: Mapping[str, str] = os.environ,
    cwd: Callable[[], Path] = Path.cwd,
    open_application: Opener = Librarian.at,
) -> int:
    match hook_request(
        _decode(stdin.read()), named=env.get(AGENT_ENV), cwd=str(cwd())
    ):
        case None:
            return ALLOWED
        case Unnamed() as unnamed:
            _ = stderr.write(f"{unnamed}\n")
            return BLOCKED
        case Caller() as caller:
            callers_at(env).record_caller(caller)
            return ALLOWED
        case request:
            return _judge(
                request,
                stderr=stderr,
                env=env,
                open_application=open_application,
            )
