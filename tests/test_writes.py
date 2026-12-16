from pathlib import PurePath
from typing import Final

import pytest
from std.collections import FrozenList

from librarian.core.agents import Named, Session, SessionId, Subagent, ToolUseId
from librarian.core.check import Decision, DecisionStatus
from librarian.core.holds import AgentName
from librarian.core.writes import (
    ALLOWED,
    BLOCKED,
    REPLACE_ALL,
    Caller,
    EditInput,
    HookPath,
    SubagentId,
    ToolCall,
    ToolInput,
    Unnamed,
    WriteRequest,
    exit_code,
    hook_request,
    new_content,
    report,
)

TEXT: Final = b"a = 1\nb = 1\n"


def edit(old: str, new: str) -> EditInput:
    return EditInput(old_string=old, new_string=new)


def test_a_write_tool_with_a_path_becomes_a_request() -> None:
    payload = ToolCall(
        tool_name="Edit",
        tool_input=ToolInput(file_path=HookPath("a.py")),
        cwd=HookPath("/repo"),
        session_id=SessionId("s1"),
    )
    request = hook_request(payload, named=None, cwd="/elsewhere")
    assert isinstance(request, WriteRequest)
    assert request.tool == "Edit"
    assert request.target == PurePath("/repo/a.py")
    assert request.agent == Session(id=SessionId("s1"))


def test_the_agent_name_wins_over_the_session() -> None:
    payload = ToolCall(
        tool_name="Write",
        tool_input=ToolInput(file_path=HookPath("a")),
        session_id=SessionId("s"),
    )
    named = hook_request(payload, named="agent", cwd="/cwd")
    assert isinstance(named, WriteRequest)
    assert named.agent == Named(name=AgentName("agent"))
    assert named.target == PurePath("/cwd/a")


def test_a_subagent_is_named_by_its_session_and_its_id() -> None:
    payload = ToolCall(
        tool_name="Edit",
        tool_input=ToolInput(file_path=HookPath("a")),
        session_id=SessionId("s"),
        agent_id=SubagentId("x"),
    )
    request = hook_request(payload, named=None, cwd="/cwd")
    assert isinstance(request, WriteRequest)
    assert request.agent == Subagent(
        session=SessionId("s"), agent=SubagentId("x")
    )


@pytest.mark.parametrize("tool", FrozenList(("mcp__librarian__claim", "Bash")))
def test_a_librarian_tool_or_bash_call_names_its_caller(tool: str) -> None:
    payload = ToolCall(
        tool_name=tool,
        tool_use_id=ToolUseId("toolu_1"),
        session_id=SessionId("s"),
        agent_id=SubagentId("x"),
        cwd=HookPath("/repo"),
    )
    assert hook_request(payload, named=None, cwd="/cwd") == Caller(
        tool_use=ToolUseId("toolu_1"),
        cwd="/repo",
        agent=Subagent(session=SessionId("s"), agent=SubagentId("x")),
    )


def test_other_tool_calls_and_unnamed_callers_record_nothing() -> None:
    other = ToolCall(
        tool_name="mcp__other__claim",
        tool_use_id=ToolUseId("t"),
        session_id=SessionId("s"),
    )
    unnamed = ToolCall(
        tool_name="mcp__librarian__claim", tool_use_id=ToolUseId("t")
    )
    assert hook_request(other, named=None, cwd="/") is None
    assert hook_request(unnamed, named=None, cwd="/") is None


def test_a_write_without_an_agent_or_a_session_is_unnamed() -> None:
    payload = ToolCall(
        tool_name="Write", tool_input=ToolInput(file_path=HookPath("a"))
    )
    assert hook_request(payload, named=None, cwd="/cwd") == Unnamed()


def test_other_tools_and_missing_paths_are_not_requests() -> None:
    assert hook_request(ToolCall(tool_name="Edit"), named=None, cwd="/") is None
    read = ToolCall(
        tool_name="Read", tool_input=ToolInput(file_path=HookPath("a"))
    )
    assert hook_request(read, named=None, cwd="/") is None
    blank = ToolCall(
        tool_name="Edit", tool_input=ToolInput(file_path=HookPath(""))
    )
    assert hook_request(blank, named=None, cwd="/") is None


def test_write_takes_the_content_and_nothing_without_it() -> None:
    assert (
        new_content("Write", tool_input=ToolInput(content="x"), current=None)
        == b"x"
    )
    assert new_content("Write", tool_input=ToolInput(), current=TEXT) is None


def test_edit_replaces_the_first_match_unless_asked_for_all() -> None:
    once = ToolInput(old_string="1", new_string="2")
    every = ToolInput(old_string="1", new_string="2", replacement=REPLACE_ALL)
    assert (
        new_content("Edit", tool_input=once, current=TEXT) == b"a = 2\nb = 1\n"
    )
    assert (
        new_content("Edit", tool_input=every, current=TEXT) == b"a = 2\nb = 2\n"
    )


def test_an_edit_that_does_not_apply_gives_nothing() -> None:
    assert (
        new_content(
            "Edit",
            tool_input=ToolInput(old_string="9", new_string="2"),
            current=TEXT,
        )
        is None
    )
    assert (
        new_content("Edit", tool_input=ToolInput(new_string="2"), current=TEXT)
        is None
    )
    assert (
        new_content(
            "Edit",
            tool_input=ToolInput(old_string="1", new_string="2"),
            current=None,
        )
        is None
    )


def test_multi_edit_applies_each_edit_in_order() -> None:
    edits = FrozenList((edit("a", "c"), edit("c = 1", "c = 3")))
    assert (
        new_content(
            "MultiEdit", tool_input=ToolInput(edits=edits), current=TEXT
        )
        == b"c = 3\nb = 1\n"
    )
    assert (
        new_content("MultiEdit", tool_input=ToolInput(), current=TEXT) == TEXT
    )


def test_the_decision_sets_the_exit_code_and_report() -> None:
    allowed = Decision(
        status=DecisionStatus.ALLOWED,
        changes=FrozenList(),
        conflicts=FrozenList(),
        message="",
    )
    blocked = Decision(
        status=DecisionStatus.BLOCKED,
        changes=FrozenList(),
        conflicts=FrozenList(),
        message="no",
    )
    assert (exit_code(allowed), report(allowed)) == (ALLOWED, "")
    assert (exit_code(blocked), report(blocked)) == (BLOCKED, "no\n")
