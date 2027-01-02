from io import StringIO
from pathlib import Path
from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedDict, OrderedMapping
from std.command import Argv
from std.program import parsed
from std.result import raised

from librarian.core.agents import AgentName, Named, Session, SessionId
from librarian.core.check import Decision, DecisionStatus
from librarian.core.code_graph import Level
from librarian.core.codemap import CodeMap, NoMergeBase, summary
from librarian.core.resync import IndexPolicy
from librarian.core.writes import Notification
from librarian.shell.interfaces.cli import (
    NO_AGENT,
    NOT_A_REPOSITORY,
    OK,
    REFUSED,
    Command,
    Days,
    Gate,
    Hook,
    Map,
    MapOutput,
    Mcp,
    MeasuredGraph,
    NotesPruneRuns,
    NotesPublish,
    NotesRetire,
    NotesSync,
    Promoted,
    Pull,
    main,
)
from tests import session_environment, settings_inputs
from tests.calls import call
from tests.fakes import EMPTY_MAP, FakeApplication, FakeOpener
from tests.session_environment import NOTIFY
from tests.support import function_named, sample

QUIET: Final = FrozenOrderedDict[str, str]()


MISUSED: Final = 2
SILENT: Final = Notification.SKIP


AS_A: Final = FrozenOrderedDict[str, str](("LIBRARIAN_AGENT", "a"))


BLOCKED: Final = Decision(
    status=DecisionStatus.BLOCKED,
    changes=FrozenList(),
    conflicts=FrozenList(),
    message="billing.py::total: you write its body, b writes its body",
)


CHANGED_MAP: Final = CodeMap(
    base="HEAD",
    symbols=EMPTY_MAP.symbols,
    changes=EMPTY_MAP.changes,
    impact=EMPTY_MAP.impact,
)


def _help(capsys: pytest.CaptureFixture[str], *argv: str) -> str:
    status = main(
        argv,
        environment=QUIET,
        open_application=FakeOpener(application=None),
    )
    assert status == OK
    return " ".join(capsys.readouterr().out.split())


def _run(
    application: FakeApplication,
    environment: OrderedMapping[str, str],
    *argv: str,
) -> int:
    return main(
        FrozenList(*argv, "--repo", "r"),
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
        "run the MCP server over stdio",
        "Claude Code PreToolUse hook (reads JSON on stdin)",
        "pre-commit check of staged changes",
        "write an HTML map of symbol dependencies to stdout",
    )


def test_map_help_names_its_options(capsys: pytest.CaptureFixture[str]) -> None:
    assert _says(
        _help(capsys, "map", "--help"),
        "show committed changes since the merge base with this revision",
        "path inside the repository (default: .)",
        "write a Markdown summary instead of the HTML",
        "write the measured graph as JSON, folded to symbol, file or package",
        "TOML profile of measures, categories and scales for --graph",
    )


def _parsed(*argv: str) -> Command:
    return raised(Argv("librarian", *argv) >> parsed(Command))


def test_parser_reads_every_command() -> None:
    assert _parsed("mcp") == Mcp()
    assert _parsed("hook") == Hook()
    assert _parsed("gate", "--repo", "r") == Gate(repo=Path("r"))
    assert _parsed("gate", "--agent", "a", "--no-notify") == Gate(
        agent="a", notify=Notification.SKIP
    )
    assert _parsed("map") == Map()
    assert _parsed("map", "--base", "HEAD", "--summary") == Map(
        base="HEAD", output=MapOutput.MARKDOWN
    )
    assert _parsed("map", "--graph", "symbol") == Map(
        measured=MeasuredGraph(graph=Level.SYMBOL)
    )


def test_parser_reads_every_notes_command() -> None:
    plan = Path("plan.json")
    assert _parsed("notes-sync") == NotesSync(remote="origin")
    assert _parsed("notes-prune-runs", "--keep-days", "30") == NotesPruneRuns(
        keep_days=Days(30)
    )
    assert _parsed("notes-retire", "7") == NotesRetire(number=7)
    main_plan = _parsed("notes-publish", "plan.json")
    assert main_plan == NotesPublish(plan=plan)
    assert _parsed("notes-publish", "plan.json", "--pr", "7") == NotesPublish(
        plan=plan, scope=Pull(pr=7)
    )
    promoted = ("--promote", "7", "--merge-plan", "merged.json")
    assert _parsed("notes-publish", "plan.json", *promoted) == NotesPublish(
        plan=plan, scope=Promoted(promote=7, merge_plan=Path("merged.json"))
    )


@pytest.mark.parametrize(
    ("line", "reason"),
    FrozenList(
        ("", "librarian: missing a command"),
        (
            "notes-publish plan.json --promote 7",
            "librarian notes-publish: missing --merge-plan, which goes with --promote",
        ),
        (
            "notes-publish plan.json --pr 7 --promote 7",
            "librarian notes-publish: --pr and --promote cannot be used together",
        ),
        (
            "map --profile map.toml",
            "librarian map: missing --graph, which goes with --profile",
        ),
    ),
)
def test_an_incomplete_command_line_says_what_is_missing(
    line: str,
    reason: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    status = main(
        line.split(),
        environment=QUIET,
        open_application=FakeOpener(application=None),
    )
    assert status == MISUSED
    first, *_ = capsys.readouterr().err.splitlines()
    assert first == reason


def test_the_repository_opens_with_the_environment() -> None:
    opener = FakeOpener(application=FakeApplication())
    assert (
        main(["map", "--repo", "r"], environment=AS_A, open_application=opener)
        == OK
    )
    assert opener.opened == FrozenList(call("open", Path("r"), AS_A))


def test_outside_a_repository_is_refused() -> None:
    with pytest.raises(SystemExit) as stopped:
        _ = main(
            FrozenList("map", "--repo", "r"),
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
    assert application.log.calls == FrozenList(
        call("gate", Named(name=AgentName("b")), NOTIFY)
    )
    assert not capsys.readouterr().err


def test_gate_takes_the_agent_from_the_environment() -> None:
    application = FakeApplication()
    assert _run(application, AS_A, "gate") == OK
    assert application.log.calls == FrozenList(
        call("gate", Named(name=AgentName("a")), NOTIFY)
    )


def test_gate_names_the_claude_code_session_without_an_agent(
    tmp_path: Path,
) -> None:
    application = FakeApplication()
    assert (
        _run(application, session_environment.in_session(tmp_path), "gate")
        == OK
    )
    assert application.log.calls == FrozenList(
        call("gate", Session(id=SessionId("s")), NOTIFY)
    )


def test_gate_reports_a_refusal(capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(FakeApplication(decision=BLOCKED), AS_A, "gate") == REFUSED
    assert capsys.readouterr().err == f"{BLOCKED.message}\n"


def test_gate_without_notify_asks_for_none() -> None:
    application = FakeApplication()
    assert _run(application, AS_A, "gate", "--no-notify") == OK
    assert application.log.calls == FrozenList(
        call("gate", Named(name=AgentName("a")), SILENT)
    )


def test_map_writes_the_page(capsys: pytest.CaptureFixture[str]) -> None:
    application = FakeApplication(codemapped=CHANGED_MAP)
    assert _run(application, QUIET, "map") == OK
    assert application.log.calls == FrozenList(call("codemap", None, "default"))
    output = capsys.readouterr().out
    first, last = sample("data/web/page-boundaries.html").splitlines()
    assert output.startswith(first)
    assert 'id="map-data"' in output
    assert "Codebase map: changes since HEAD" in output
    assert output.rstrip().endswith(last)


MEASURED_MAP: Final = CodeMap(
    base=None,
    symbols=FrozenList(function_named("a/b.py::total")),
    changes=EMPTY_MAP.changes,
    impact=EMPTY_MAP.impact,
    counts=FrozenOrderedDict.of({
        "a/b.py::total": FrozenOrderedDict.of({"tokens": 7, "branches": 1})
    }),
)
GRAPH_PROFILE: Final = """[measures.ints.queries]
python = "(integer) @count"

[scales.size.measures]
tokens = 2
"""
BUILT_IN_NAMES: Final = ("statements", "literals", "branches", "nesting")
MEASURED_NODES: Final = (
    '"nodes":[{"id":"a/b.py","kind":"file","file":"a/b.py","package":"",'
    '"symbols":1,"kinds":{"function":1},"counts":{"code":{"tokens":7,"branches":1}},'
    '"scores":{"weighted":11.0,"tokens":7.0,"statements":0.0},"cycle":null}]'
)


def test_map_graph_writes_the_weighed_graph_as_json(
    capsys: pytest.CaptureFixture[str],
) -> None:
    application = FakeApplication(codemapped=MEASURED_MAP)
    assert _run(application, QUIET, "map", "--graph", "file") == OK
    assert application.log.calls == FrozenList(
        call("codemap", None, "default", *BUILT_IN_NAMES)
    )
    output = capsys.readouterr().out
    assert output.startswith('{"level":"file","measures":["tokens","lines",')
    assert MEASURED_NODES in output
    assert output.endswith('"links":[],"cycles":[],"limitations":[]}')


def test_map_graph_folds_to_the_named_level_with_a_profile(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    profile = tmp_path / "map.toml"
    _ = profile.write_text(GRAPH_PROFILE)
    application = FakeApplication(codemapped=MEASURED_MAP)
    arguments = ("map", "--graph", "symbol", "--profile", str(profile))
    assert _run(application, QUIET, *arguments, "--inventory", "billing") == OK
    assert application.log.calls == FrozenList(
        call("codemap", None, "billing", *BUILT_IN_NAMES, "ints")
    )
    output = capsys.readouterr().out
    assert output.startswith('{"level":"symbol",')
    assert '"id":"a/b.py::total","kind":"function"' in output
    assert '"scores":{"size":14.0}' in output


def test_map_graph_refuses_a_profile_it_cannot_use(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    profile = tmp_path / "map.toml"
    application = FakeApplication()
    arguments = ("map", "--graph", "file", "--profile", str(profile))
    assert _run(application, QUIET, *arguments) == REFUSED
    assert capsys.readouterr().err.startswith(f"librarian: {profile}: ")
    _ = profile.write_text('[measures.x.queries]\nrust = "(nothing) @count"\n')
    assert _run(application, QUIET, *arguments) == REFUSED
    refused = capsys.readouterr()
    assert refused.err.startswith(
        "librarian: measure x has no valid rust query: "
    )
    assert not refused.out
    assert not application.log.calls


def test_map_graph_without_a_merge_base_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    application = FakeApplication(codemapped=NoMergeBase(revision="main"))
    assert _run(application, QUIET, "map", "--graph", "package") == REFUSED
    assert capsys.readouterr().err == (
        "librarian: HEAD shares no history with 'main'\n"
    )


def test_an_explicit_index_build_precedes_the_map_on_a_trusted_checkout() -> (
    None
):
    application = FakeApplication()
    assert _run(application, QUIET, "map", "--build-index", "--summary") == OK
    assert application.log.calls == FrozenList(
        call("build_index", IndexPolicy.BUILD_IF_NEEDED),
        call("codemap", None, "default"),
    )


def test_map_refuses_an_explicit_build_when_the_installation_is_unverified(
    repo: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    info = settings_inputs.installed(repo, "six", top_level="six\n")
    (info / "RECORD").unlink()
    arguments = ("map", "--build-index", "--summary", "--repo", str(repo))
    assert main(arguments, environment=QUIET) == REFUSED
    assert capsys.readouterr() == (
        "",
        "librarian: could not validate the installed package metadata\n",
    )


def test_map_marks_changes_since_the_base() -> None:
    application = FakeApplication()
    assert _run(application, QUIET, "map", "--base", "HEAD") == OK
    assert application.log.calls == FrozenList(
        call("codemap", "HEAD", "default")
    )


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
