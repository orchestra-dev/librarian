from pathlib import PurePath
from typing import Final

from std.collections import FrozenList

from librarian.core.agents import Session, SessionId
from librarian.core.writes import (
    REPLACE_ALL,
    REPLACE_FIRST,
    EditInput,
    HookPath,
    ToolCall,
    ToolInput,
    WriteRequest,
    hook_request,
    new_content,
)

TEXT: Final = b"x x x\n"


def test_the_payload_cwd_wins_over_the_hook_cwd() -> None:
    tool_input = ToolInput(file_path=HookPath("a.py"), content="x")
    payload = ToolCall(
        tool_name="Write", tool_input=tool_input, cwd=HookPath("/repo")
    )
    request = hook_request(payload, named="agent", cwd="/hook")
    assert isinstance(request, WriteRequest)
    assert request.target == PurePath("/repo/a.py")
    assert request.tool_input == tool_input


def test_an_empty_payload_cwd_falls_back_to_the_hook_cwd() -> None:
    payload = ToolCall(
        tool_name="MultiEdit",
        tool_input=ToolInput(file_path=HookPath("a.py")),
        cwd=HookPath(""),
        session_id=SessionId("s"),
    )
    request = hook_request(payload, named=None, cwd="/hook")
    assert isinstance(request, WriteRequest)
    assert request.target == PurePath("/hook/a.py")
    assert request.agent == Session(id=SessionId("s"))


def test_a_single_edit_replaces_one_match_or_every_match() -> None:
    once = ToolInput(old_string="x", new_string="y", replacement=REPLACE_FIRST)
    every = ToolInput(old_string="x", new_string="y", replacement=REPLACE_ALL)
    assert new_content("Edit", tool_input=once, current=TEXT) == b"y x x\n"
    assert new_content("Edit", tool_input=every, current=TEXT) == b"y y y\n"


def test_multi_edit_replaces_one_match_or_every_match() -> None:
    edits = FrozenList((
        EditInput(old_string="x", new_string="y"),
        EditInput(old_string="x", new_string="z", replacement=REPLACE_ALL),
    ))
    assert (
        new_content(
            "MultiEdit", tool_input=ToolInput(edits=edits), current=TEXT
        )
        == b"y z z\n"
    )


def test_a_failed_edit_in_a_multi_edit_gives_nothing() -> None:
    edits = FrozenList((
        EditInput(old_string="q", new_string="y"),
        EditInput(old_string="x", new_string="z"),
    ))
    assert (
        new_content(
            "MultiEdit", tool_input=ToolInput(edits=edits), current=TEXT
        )
        is None
    )


def test_an_edit_ignores_a_list_of_edits() -> None:
    edits = FrozenList((EditInput(old_string="x", new_string="y"),))
    tool_input = ToolInput(old_string="x", new_string="z", edits=edits)
    assert (
        new_content("Edit", tool_input=tool_input, current=TEXT) == b"z x x\n"
    )


def test_edits_keep_bytes_that_are_not_utf8() -> None:
    raw = b"\xff x\n"
    edit = ToolInput(old_string="x", new_string="y")
    assert new_content("Edit", tool_input=edit, current=raw) == b"\xff y\n"


def test_write_encodes_the_content_as_utf8() -> None:
    written = new_content(
        "Write", tool_input=ToolInput(content="é"), current=b"old"
    )
    assert written == "é".encode()
