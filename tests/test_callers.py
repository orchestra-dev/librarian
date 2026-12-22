from pathlib import Path
from typing import Final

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
from librarian.shell.application import committed_by
from librarian.shell.infrastructure.callers import CallerStore, callers_path
from tests.support import FakeClock, add_worktree

LANE: Final = Subagent(session=SessionId("s"), agent="x")
TOOL_USE: Final = ToolUseId("toolu_1")


@pytest.mark.parametrize(
    "caller",
    FrozenList((LANE, Session(id=SessionId("s")), Named(name=AgentName("a")))),
)
def test_a_recorded_caller_is_read_once(
    callers: CallerStore,
    caller: Identity,
) -> None:
    recorded = Caller(tool_use=TOOL_USE, cwd="/repo/wb", agent=caller)
    callers.record_caller(recorded)
    assert callers.caller(TOOL_USE) == recorded
    assert callers.caller(TOOL_USE) is None


def test_a_caller_unread_for_an_hour_goes_stale(
    callers: CallerStore,
    clock: FakeClock,
) -> None:
    callers.record_caller(Caller(tool_use=TOOL_USE, cwd="/repo", agent=LANE))
    later = CallerStore(
        path=callers.path, clock=FakeClock(now=clock.now + 3600)
    )
    assert later.caller(TOOL_USE) is None


def test_a_caller_read_within_the_hour_is_found(
    callers: CallerStore,
    clock: FakeClock,
) -> None:
    recorded = Caller(tool_use=TOOL_USE, cwd="/repo", agent=LANE)
    callers.record_caller(recorded)
    later = CallerStore(
        path=callers.path, clock=FakeClock(now=clock.now + 3000)
    )
    assert later.caller(TOOL_USE) == recorded


def test_the_store_lives_in_the_users_state_folder(tmp_path: Path) -> None:
    environment = FrozenOrderedDict[str, str]((
        ("XDG_STATE_HOME", str(tmp_path)),
    ))
    assert callers_path(environment) == tmp_path / "librarian" / "callers.db"


def test_without_a_state_folder_the_store_lives_under_home() -> None:
    assert callers_path(FrozenOrderedDict[str, str]()) == (
        Path.home() / ".local" / "state" / "librarian" / "callers.db"
    )


def test_a_session_commits_as_its_subagent_last_seen_in_the_worktree(
    callers: CallerStore,
    clock: FakeClock,
    repo: Path,
    tmp_path: Path,
) -> None:
    lane, other = tmp_path / "lane", tmp_path / "other"
    add_worktree(repo, "lane", lane)
    add_worktree(repo, "other", other)
    (lane / "sub").mkdir()
    session = Session(id=SessionId("s"))
    main = Subagent(session=SessionId("s"), agent="y")
    callers.record_caller(Caller(tool_use=TOOL_USE, cwd=str(repo), agent=main))
    later = CallerStore(path=callers.path, clock=FakeClock(now=clock.now + 1))
    later.record_caller(
        Caller(tool_use=ToolUseId("toolu_2"), cwd=str(lane / "sub"), agent=LANE)
    )
    assert (
        committed_by(
            session,
            callers=later,
            start=lane,
            environment=FrozenOrderedDict[str, str](),
        )
        == LANE
    )
    assert (
        committed_by(
            session,
            callers=later,
            start=repo,
            environment=FrozenOrderedDict[str, str](),
        )
        == main
    )
    assert (
        committed_by(
            session,
            callers=later,
            start=other,
            environment=FrozenOrderedDict[str, str](),
        )
        == session
    )
    stranger = Session(id=SessionId("t"))
    assert (
        committed_by(
            stranger,
            callers=later,
            start=lane,
            environment=FrozenOrderedDict[str, str](),
        )
        == stranger
    )


def test_the_latest_caller_in_the_worktree_commits(
    callers: CallerStore,
    clock: FakeClock,
    repo: Path,
) -> None:
    session = Session(id=SessionId("s"))
    callers.record_caller(Caller(tool_use=TOOL_USE, cwd=str(repo), agent=LANE))
    later = CallerStore(path=callers.path, clock=FakeClock(now=clock.now + 1))
    later.record_caller(
        Caller(tool_use=ToolUseId("toolu_2"), cwd=str(repo), agent=session)
    )
    assert (
        committed_by(
            session,
            callers=later,
            start=repo,
            environment=FrozenOrderedDict[str, str](),
        )
        == session
    )
