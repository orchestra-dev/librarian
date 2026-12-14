from dataclasses import replace
from typing import Final
lazy from pathlib import Path

import pytest
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.agents import (
    Identity,
    Named,
    Session,
    SessionId,
    Subagent,
    ToolUseId,
)
from librarian.core.holds import AgentName
from librarian.core.writes import Caller
from librarian.shell.infrastructure.callers import CallerStore, callers_path
from tests.support import FakeClock

LANE: Final = Subagent(session=SessionId("s"), agent="x")
TOOL_USE: Final = ToolUseId("toolu_1")


@pytest.mark.parametrize(
    "caller",
    FrozenList((LANE, Session(id=SessionId("s")), Named(name=AgentName("a")))),
)
def test_a_recorded_caller_is_read_once(
    callers: CallerStore, caller: Identity
) -> None:
    recorded = Caller(tool_use=TOOL_USE, cwd="/repo/wb", agent=caller)
    callers.record_caller(recorded)
    assert callers.caller(TOOL_USE) == recorded
    assert callers.caller(TOOL_USE) is None


def test_a_caller_unread_for_an_hour_goes_stale(
    callers: CallerStore, clock: FakeClock
) -> None:
    callers.record_caller(Caller(tool_use=TOOL_USE, cwd="/repo", agent=LANE))
    later = replace(callers, clock=FakeClock(now=clock.now + 3600))
    assert later.caller(TOOL_USE) is None


def test_a_caller_read_within_the_hour_is_found(
    callers: CallerStore, clock: FakeClock
) -> None:
    recorded = Caller(tool_use=TOOL_USE, cwd="/repo", agent=LANE)
    callers.record_caller(recorded)
    later = replace(callers, clock=FakeClock(now=clock.now + 3000))
    assert later.caller(TOOL_USE) == recorded


def test_the_store_lives_in_the_users_state_folder(tmp_path: Path) -> None:
    environment = FrozenOrderedDict[str, str]((
        ("XDG_STATE_HOME", str(tmp_path)),
    ))
    assert callers_path(environment) == tmp_path / "librarian" / "callers.db"


def test_without_a_state_folder_the_store_lives_under_home() -> None:
    assert callers_path(FrozenOrderedDict()) == (
        Path.home() / ".local" / "state" / "librarian" / "callers.db"
    )
