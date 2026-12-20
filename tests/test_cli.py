from io import StringIO
from pathlib import Path
from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedDict, OrderedMapping

from librarian.core.agents import Named, Session, SessionId, Subagent, ToolUseId
from librarian.core.check import Decision, DecisionStatus
from librarian.core.codemap import CodeMap, NoMergeBase, summary
from librarian.core.holds import AgentName
from librarian.core.writes import Caller
from librarian.shell.application import Notification, callers_at
from librarian.shell.interfaces.cli import (
    NO_AGENT,
    NOT_A_REPOSITORY,
    OK,
    REFUSED,
    GateCommand,
    HookCommand,
    MapCommand,
    MapOutput,
    McpCommand,
    main,
    parse,
)
from librarian.shell.interfaces.map.render import page
from tests.fakes import EMPTY_MAP, FakeApplication, FakeOpener, call

QUIET: Final = FrozenOrderedDict[str, str]()
NOTIFY: Final = Notification.SEND
SILENT: Final = Notification.SKIP
AS_A: Final = FrozenOrderedDict[str, str]((("LIBRARIAN_AGENT", "a"),))
BLOCKED: Final = Decision(
    status=DecisionStatus.BLOCKED,
    changes=FrozenList(),
    conflicts=FrozenList(),
    message="billing.py::total: you write its body, b writes its body",
)
CHANGED_MAP: Final = CodeMap(
    base="HEAD",
    symbols=EMPTY_MAP.symbols,
    edges=EMPTY_MAP.edges,
    changes=EMPTY_MAP.changes,
    impact=EMPTY_MAP.impact,
)


def _help(capsys: pytest.CaptureFixture[str], *argv: str) -> str:
    with pytest.raises(SystemExit) as stopped:
        _ = main(
            argv,
            environment=QUIET,
            open_application=FakeOpener(application=None),
        )
    assert stopped.value.code == 0
    return " ".join(capsys.readouterr().out.split())


def _run(
    application: FakeApplication,
    environment: OrderedMapping[str, str],
    *argv: str,
) -> int:
    return main(
        FrozenList(("--repo", "r", *argv)),
        environment=environment,
        open_application=FakeOpener(application=application),
    )


def _says(text: str, *phrases: str) -> bool:
    return all(f" {phrase} " in f" {text} " for phrase in phrases)


def test_help_names_every_command(capsys: pytest.CaptureFixture[str]) -> None:
    text = _help(capsys, "--help")
    assert text.startswith("usage: librarian ")
    assert _says(
        text,
        "Explore the codebase graph behind check reuse and agent holds.",
        "path inside the repository (default: cwd)",
        "run the MCP server over stdio",
        "Claude Code PreToolUse hook (reads JSON on stdin)",
        "pre-commit check of staged changes",
        "write an HTML map of symbol dependencies to stdout",
    )


def test_map_help_names_its_options(capsys: pytest.CaptureFixture[str]) -> None:
    assert _says(
        _help(capsys, "map", "--help"),
        "show committed changes since the merge base with this revision",
        "write a Markdown summary instead of the HTML",
    )


def test_parser_reads_every_command() -> None:
    assert parse(("mcp",)) == McpCommand(repo=".")
    assert parse(("hook",)) == HookCommand(repo=".")
    assert parse(("--repo", "r", "gate")) == GateCommand(
        repo="r", notify=Notification.SEND
    )
    assert parse(("gate", "--agent", "a", "--no-notify")) == GateCommand(
        repo=".", agent="a", notify=Notification.SKIP
    )
    assert parse(("map",)) == MapCommand(repo=".", output=MapOutput.HTML)
    assert parse(("map", "--base", "HEAD", "--summary")) == MapCommand(
        repo=".", base="HEAD", output=MapOutput.MARKDOWN
    )


def test_a_command_is_required(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        _ = main(
            FrozenList(),
            environment=QUIET,
            open_application=FakeOpener(application=None),
        )
    assert stopped.value.code == 2
    assert "required: command" in capsys.readouterr().err


def test_the_repository_opens_with_the_environment() -> None:
    opener = FakeOpener(application=FakeApplication())
    assert (
        main(["--repo", "r", "map"], environment=AS_A, open_application=opener)
        == OK
    )
    assert opener.opened == FrozenList((call("open", Path("r"), AS_A),))


def test_outside_a_repository_is_refused() -> None:
    with pytest.raises(SystemExit) as stopped:
        _ = main(
            FrozenList(("--repo", "r", "map")),
            environment=QUIET,
            open_application=FakeOpener(application=None),
        )
    assert stopped.value.code == NOT_A_REPOSITORY


def test_gate_needs_an_agent() -> None:
    application = FakeApplication()
    with pytest.raises(SystemExit) as stopped:
        _ = _run(application, QUIET, "gate")
    assert stopped.value.code == NO_AGENT
    assert not application.log.calls


def test_gate_gates_for_the_named_agent(
    capsys: pytest.CaptureFixture[str],
) -> None:
    application = FakeApplication()
    assert _run(application, AS_A, "gate", "--agent", "b") == OK
    assert application.log.calls == FrozenList((
        call("gate", Named(name=AgentName("b")), NOTIFY),
    ))
    assert not capsys.readouterr().err


def test_gate_takes_the_agent_from_the_environment() -> None:
    application = FakeApplication()
    assert _run(application, AS_A, "gate") == OK
    assert application.log.calls == FrozenList((
        call("gate", Named(name=AgentName("a")), NOTIFY),
    ))


def _in_session(tmp_path: Path) -> OrderedMapping[str, str]:
    return FrozenOrderedDict((
        ("CLAUDE_CODE_SESSION_ID", "s"),
        ("XDG_STATE_HOME", str(tmp_path / "state")),
    ))


def test_gate_names_the_claude_code_session_without_an_agent(
    tmp_path: Path,
) -> None:
    application = FakeApplication()
    assert _run(application, _in_session(tmp_path), "gate") == OK
    assert application.log.calls == FrozenList((
        call("gate", Session(id=SessionId("s")), NOTIFY),
    ))


def test_gate_names_the_subagent_the_hook_saw_in_the_worktree(
    repo: Path, tmp_path: Path
) -> None:
    environment = _in_session(tmp_path)
    lane = Subagent(session=SessionId("s"), agent="x")
    callers_at(environment).record_caller(
        Caller(tool_use=ToolUseId("toolu_1"), cwd=str(repo), agent=lane)
    )
    application = FakeApplication()
    assert (
        main(
            FrozenList(("--repo", str(repo), "gate")),
            environment=environment,
            open_application=FakeOpener(application=application),
        )
        == OK
    )
    assert application.log.calls == FrozenList((call("gate", lane, NOTIFY),))


def test_gate_reports_a_refusal(capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(FakeApplication(decision=BLOCKED), AS_A, "gate") == REFUSED
    assert capsys.readouterr().err == f"{BLOCKED.message}\n"


def test_gate_without_notify_asks_for_none() -> None:
    application = FakeApplication()
    assert _run(application, AS_A, "gate", "--no-notify") == OK
    assert application.log.calls == FrozenList((
        call("gate", Named(name=AgentName("a")), SILENT),
    ))


def test_map_writes_the_page(capsys: pytest.CaptureFixture[str]) -> None:
    application = FakeApplication(codemapped=CHANGED_MAP)
    assert _run(application, QUIET, "map") == OK
    assert application.log.calls == FrozenList((
        call("codemap", None, "default"),
    ))
    assert capsys.readouterr().out == page(CHANGED_MAP)


def test_an_explicit_index_build_precedes_the_map_on_a_trusted_checkout() -> (
    None
):
    application = FakeApplication()
    assert _run(application, QUIET, "map", "--build-index", "--summary") == OK
    assert application.log.calls == FrozenList((
        call("build_index"),
        call("codemap", None, "default"),
    ))


def test_map_marks_changes_since_the_base() -> None:
    application = FakeApplication()
    assert _run(application, QUIET, "map", "--base", "HEAD") == OK
    assert application.log.calls == FrozenList((
        call("codemap", "HEAD", "default"),
    ))


def test_map_without_a_merge_base_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    application = FakeApplication(codemapped=NoMergeBase(revision="master"))
    assert _run(application, QUIET, "map", "--base", "master") == REFUSED
    assert capsys.readouterr() == (
        "",
        "librarian: HEAD shares no history with 'master'\n",
    )


def test_map_summary_writes_markdown(
    capsys: pytest.CaptureFixture[str],
) -> None:
    application = FakeApplication(codemapped=CHANGED_MAP)
    assert _run(application, QUIET, "map", "--summary") == OK
    assert capsys.readouterr().out == summary(CHANGED_MAP)


def test_the_hook_allows_an_edit_outside_any_repository(tmp_path: Path) -> None:
    edited = tmp_path / "notes.md"
    payload = (
        f'{{"tool_name": "Write", "session_id": "s",'
        f' "tool_input": {{"file_path": "{edited}"}}}}'
    )
    assert (
        main(
            ("hook",),
            environment=QUIET,
            open_application=FakeOpener(application=None),
            stdin=StringIO(payload),
        )
        == OK
    )
