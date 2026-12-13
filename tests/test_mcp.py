from asyncio import run
from collections.abc import Mapping
from pathlib import Path
from typing import Final, TypedDict

import pytest
from mcp.client import Client
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import RequestParamsMeta
from pydantic import JsonValue, TypeAdapter
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.agents import (
    Committer,
    Named,
    Session,
    SessionId,
    Subagent,
    ToolUseId,
)
from librarian.core.holds import AgentName
from librarian.core.writes import Caller
from librarian.shell.infrastructure.callers import CallerStore
from librarian.shell.interfaces.mcp import TOOL_USE, AspectView, build_server
from tests.fakes import FakeApplication, FakeWorktrees, call
from tests.support import Structured, answer, call_tool

TOTAL: Final = "billing.py::total"
JSON: Final = TypeAdapter[JsonValue](JsonValue)
NAMED_A: Final = Named(name=AgentName("a"))
START: Final = Path("/home/lane")
OUTSIDE: Final = "librarian works inside a git repository"
CALLS: Final = FrozenList[tuple[str, Mapping[str, object]]]((
    (
        "claim",
        FrozenOrderedDict((
            (
                "reads",
                JSON.validate_json(
                    f'[{{"symbol": "{TOTAL}", "aspect": "signature"}}]'
                ),
            ),
        )),
    ),
    ("who_owns", FrozenOrderedDict((("target", TOTAL),))),
    ("my_holds", FrozenOrderedDict()),
    ("renew", FrozenOrderedDict()),
    ("dependents", FrozenOrderedDict((("symbol", TOTAL),))),
    ("dependencies", FrozenOrderedDict((("symbol", TOTAL),))),
    ("impact", FrozenOrderedDict((("symbols", FrozenList((TOTAL,))),))),
    ("symbols", FrozenOrderedDict((("path", "billing.py"),))),
    ("preview", FrozenOrderedDict((("path", "billing.py"),))),
    ("notices", FrozenOrderedDict()),
    ("release", FrozenOrderedDict()),
))
REACHED: Final = FrozenList((
    "resolve",
    "claim",
    "relative",
    "who_owns",
    "held",
    "renew",
    "dependents",
    "dependencies",
    "impact",
    "relative",
    "symbols",
    "relative",
    "diff",
    "notices",
    "release",
))


def _server(
    callers: CallerStore,
    worktrees: FakeWorktrees,
    *,
    fallback: Committer | None = NAMED_A,
) -> MCPServer:
    return build_server(
        callers, fallback=fallback, start=START, worktree=worktrees
    )


def _at(*found: tuple[Path, FakeApplication]) -> FakeWorktrees:
    return FakeWorktrees(found=FrozenOrderedDict(found))


async def _call(server: MCPServer, name: str, **arguments: object) -> None:
    _ = await server.call_tool(name, arguments)


def test_every_tool_reaches_the_application_through_the_server(
    callers: CallerStore,
) -> None:
    application = FakeApplication()
    server = _server(callers, _at((START, application)))

    async def scenario() -> None:
        for name, arguments in CALLS:
            await _call(server, name, **arguments)

    run(scenario())
    assert (
        FrozenList(found.method for found in application.log.calls) == REACHED
    )


def test_a_read_without_an_aspect_is_refused_before_claiming(
    callers: CallerStore,
) -> None:
    application = FakeApplication()
    server = _server(callers, _at((START, application)))
    with pytest.raises(ToolError, match="aspect"):
        run(
            _call(
                server,
                "claim",
                reads=JSON.validate_json(f'[{{"symbol": "{TOTAL}"}}]'),
            )
        )
    assert not application.log.calls


def _meta(tool_use: str) -> RequestParamsMeta:
    return RequestParamsMeta(**FrozenOrderedDict(((TOOL_USE, tool_use),)))


def test_a_tool_acts_for_the_caller_its_hook_recorded(
    callers: CallerStore,
) -> None:
    callers.record_caller(
        Caller(
            tool_use=ToolUseId("toolu_1"),
            cwd=str(START),
            agent=Subagent(session=SessionId("s"), agent="x"),
        )
    )
    application = FakeApplication()
    server = _server(
        callers, _at((START, application)), fallback=Session(id=SessionId("s"))
    )

    async def scenario() -> None:
        async with Client(server) as client:
            _ = await client.call_tool("my_holds", meta=_meta("toolu_1"))
            _ = await client.call_tool("my_holds", meta=_meta("toolu_2"))

    run(scenario())
    assert application.log.calls == FrozenList((
        call("held", AgentName("s/x")),
        call("held", AgentName("s")),
    ))


def test_a_recorded_caller_acts_in_the_worktree_holding_its_folder(
    callers: CallerStore,
) -> None:
    lane = Caller(
        tool_use=ToolUseId("toolu_1"),
        cwd="/repo/wb/src",
        agent=Subagent(session=SessionId("s"), agent="x"),
    )
    callers.record_caller(lane)
    application = FakeApplication()
    wb = FakeApplication()
    worktrees = _at((START, application), (Path(lane.cwd), wb))
    server = _server(callers, worktrees, fallback=None)

    async def scenario() -> None:
        async with Client(server) as client:
            _ = await call_tool(
                client,
                "claim",
                meta=_meta("toolu_1"),
                writes=FrozenList((AspectView(symbol=TOTAL, aspect="body"),)),
            )

    run(scenario())
    assert worktrees.log.calls == FrozenList((
        call("worktree", Path("/repo/wb/src")),
    ))
    assert FrozenList(found.method for found in wb.log.calls) == FrozenList((
        "resolve",
        "claim",
    ))
    assert not application.log.calls


class OutsideView(TypedDict, closed=True):
    cwd: str
    error: str


type OutsideAnswer = Structured[OutsideView]
OUTSIDE_ANSWER: Final = TypeAdapter[OutsideAnswer](OutsideAnswer)


def _outside(cwd: str) -> OutsideView:
    return OutsideView(cwd=cwd, error=f"{OUTSIDE}; {cwd} is not in one")


def test_outside_any_repository_every_tool_says_so(
    callers: CallerStore,
) -> None:
    server = _server(callers, _at())

    async def scenario() -> None:
        async with Client(server) as client:
            for name, arguments in CALLS:
                found = await call_tool(
                    client, name, meta=_meta("toolu_unrecorded"), **arguments
                )
                assert answer(found, adapter=OUTSIDE_ANSWER) == _outside(
                    str(START)
                )

    run(scenario())


def test_a_caller_outside_any_repository_hears_its_own_folder(
    callers: CallerStore,
) -> None:
    callers.record_caller(
        Caller(tool_use=ToolUseId("toolu_1"), cwd="/elsewhere", agent=NAMED_A)
    )
    server = _server(callers, _at())

    async def scenario() -> OutsideView:
        async with Client(server) as client:
            found = await client.call_tool("my_holds", meta=_meta("toolu_1"))
            return answer(found, adapter=OUTSIDE_ANSWER)

    assert run(scenario()) == _outside("/elsewhere")
