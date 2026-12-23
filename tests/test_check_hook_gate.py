from io import StringIO
from json import dumps
from pathlib import Path, PurePath
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.agents import Named
from librarian.core.check import Decision, DecisionStatus
from librarian.core.holds import AgentName
from librarian.core.writes import (
    ALLOWED,
    BLOCKED,
    EDIT,
    UNNAMED,
    WRITE,
    HookPath,
    ToolInput,
    WriteRequest,
)
from librarian.shell.interfaces import hook
from tests import hook_paths
from tests.calls import call
from tests.fakes import FakeApplication, FakeOpener

AS_A: Final = FrozenOrderedDict[str, str]((("LIBRARIAN_AGENT", "a"),))


OLD: Final = "sum(i.price"


NEW: Final = "math.fsum(i.price"


REFUSED: Final = Decision(
    status=DecisionStatus.BLOCKED,
    changes=FrozenList(),
    conflicts=FrozenList(),
    message="billing.py::total: you write its body, a writes its body",
)


def _payload(repo: Path) -> StringIO:
    encoded = dumps(
        FrozenOrderedDict((
            ("session_id", "s"),
            ("cwd", str(repo)),
            ("tool_name", EDIT),
            (
                "tool_input",
                FrozenOrderedDict((
                    ("file_path", str(repo / "billing.py")),
                    ("old_string", OLD),
                    ("new_string", NEW),
                )),
            ),
        )),
        default=dict,
    )
    return StringIO(encoded)


def test_hook_asks_the_application_and_allows(tmp_path: Path) -> None:
    application = FakeApplication()
    opener = FakeOpener(application=application)
    err = StringIO()
    assert (
        hook.run(
            stdin=_payload(tmp_path),
            stderr=err,
            env=AS_A,
            cwd=hook_paths.nowhere,
            open_application=opener,
        )
        == ALLOWED
    )
    assert opener.opened == FrozenList((call("open", tmp_path, AS_A),))
    assert application.log.calls == FrozenList((
        call(
            "check_write",
            WriteRequest(
                tool=EDIT,
                target=PurePath(tmp_path / "billing.py"),
                agent=Named(name=AgentName("a")),
                tool_input=ToolInput(
                    file_path=HookPath(str(tmp_path / "billing.py")),
                    old_string=OLD,
                    new_string=NEW,
                ),
            ),
        ),
    ))
    assert not err.getvalue()


def test_hook_blocks_with_the_refusal(tmp_path: Path) -> None:
    opener = FakeOpener(application=FakeApplication(checked=REFUSED))
    err = StringIO()
    assert (
        hook.run(
            stdin=_payload(tmp_path),
            stderr=err,
            env=AS_A,
            cwd=hook_paths.nowhere,
            open_application=opener,
        )
        == BLOCKED
    )
    assert err.getvalue() == f"{REFUSED.message}\n"


def test_hook_allows_what_the_application_does_not_judge(
    tmp_path: Path,
) -> None:
    opener = FakeOpener(application=FakeApplication(checked=None))
    err = StringIO()
    assert (
        hook.run(
            stdin=_payload(tmp_path),
            stderr=err,
            env=AS_A,
            cwd=hook_paths.nowhere,
            open_application=opener,
        )
        == ALLOWED
    )
    assert not err.getvalue()


def test_hook_blocks_an_edit_without_an_agent_or_a_session() -> None:
    opener = FakeOpener(application=FakeApplication())
    err = StringIO()
    encoded = dumps(
        FrozenOrderedDict((
            ("tool_name", WRITE),
            (
                "tool_input",
                FrozenOrderedDict((("file_path", "/repo/a.py"),)),
            ),
        )),
        default=dict,
    )
    payload = StringIO(encoded)
    assert (
        hook.run(
            stdin=payload,
            stderr=err,
            env=FrozenOrderedDict[str, str](),
            cwd=hook_paths.nowhere,
            open_application=opener,
        )
        == BLOCKED
    )
    assert err.getvalue() == f"{UNNAMED}\n"
    assert not opener.opened


def test_hook_ignores_other_tools() -> None:
    opener = FakeOpener(application=FakeApplication())
    encoded = dumps(
        FrozenOrderedDict((
            ("tool_name", "Bash"),
            ("tool_input", FrozenOrderedDict((("command", "ls"),))),
        )),
        default=dict,
    )
    payload = StringIO(encoded)
    assert (
        hook.run(
            stdin=payload,
            stderr=StringIO(),
            env=FrozenOrderedDict[str, str](),
            cwd=hook_paths.nowhere,
            open_application=opener,
        )
        == ALLOWED
    )
    assert not opener.opened


def test_hook_ignores_malformed_payloads() -> None:
    opener = FakeOpener(application=FakeApplication())
    assert (
        hook.run(
            stdin=StringIO("not json"),
            stderr=StringIO(),
            env=FrozenOrderedDict[str, str](),
            cwd=hook_paths.nowhere,
            open_application=opener,
        )
        == ALLOWED
    )
    assert not opener.opened


def test_hook_judges_relative_paths_from_the_working_directory(
    tmp_path: Path,
) -> None:
    application = FakeApplication()
    opener = FakeOpener(application=application)
    encoded = dumps(
        FrozenOrderedDict((
            ("tool_name", WRITE),
            (
                "tool_input",
                FrozenOrderedDict((
                    ("file_path", "billing.py"),
                    ("content", "x = 1\n"),
                )),
            ),
        )),
        default=dict,
    )
    payload = StringIO(encoded)

    def here() -> Path:
        return tmp_path

    assert (
        hook.run(
            stdin=payload,
            stderr=StringIO(),
            env=AS_A,
            cwd=here,
            open_application=opener,
        )
        == ALLOWED
    )
    assert opener.opened == FrozenList((call("open", tmp_path, AS_A),))
    (checked,) = application.log.calls
    (request,) = checked.arguments
    assert isinstance(request, WriteRequest)
    assert request.target == tmp_path / "billing.py"


def test_hook_allows_writes_outside_a_checkout(tmp_path: Path) -> None:
    err = StringIO()
    assert (
        hook.run(
            stdin=_payload(tmp_path),
            stderr=err,
            env=AS_A,
            cwd=hook_paths.nowhere,
            open_application=FakeOpener(application=None),
        )
        == ALLOWED
    )
    assert not err.getvalue()
