from typing import Final
lazy from collections.abc import Iterable
lazy from pathlib import Path

import pytest
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.resync import IndexPolicy
from librarian.shell.interfaces.rebuild.command import (
    NOT_A_REPOSITORY,
    OK,
    USAGE,
    main,
)
from tests import settings_inputs
from tests.calls import call
from tests.fakes import FakeApplication, FakeOpener
from tests.indexer import RecordedIndex
from tests.program import InProcessLaunch

ENVIRONMENT: Final = FrozenOrderedDict[str, str]((("LIBRARIAN_DB", "x"),))


def test_rebuild_builds_the_named_repository(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    application = FakeApplication()
    opener = FakeOpener(application=application)
    assert (
        main(
            ["rebuild", str(tmp_path)],
            environment=ENVIRONMENT,
            open_application=opener,
        )
        == OK
    )
    assert opener.opened == FrozenList((call("open", tmp_path, ENVIRONMENT),))
    assert application.log.calls == FrozenList((
        call("build_index", IndexPolicy.CLAIM),
    ))
    assert not capsys.readouterr().err


@pytest.mark.parametrize(
    "arguments",
    FrozenList((FrozenList(("rebuild",)), FrozenList(("rebuild", "a", "b")))),
)
def test_rebuild_needs_one_repository(arguments: Iterable[str]) -> None:
    opener = FakeOpener(application=FakeApplication())
    with pytest.raises(SystemExit) as stopped:
        _ = main(arguments, environment=ENVIRONMENT, open_application=opener)
    assert stopped.value.code == USAGE
    assert not opener.opened


def test_rebuild_outside_a_repository_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as stopped:
        _ = main(
            FrozenList(("rebuild", str(tmp_path))),
            environment=ENVIRONMENT,
            open_application=FakeOpener(application=None),
        )
    assert stopped.value.code == NOT_A_REPOSITORY


def test_rebuild_reports_an_incomplete_installation(repo: Path) -> None:
    info = settings_inputs.installed(repo, "six", top_level="six\n")
    (info / "RECORD").unlink()
    with pytest.raises(SystemExit) as stopped:
        _ = main(
            FrozenList(("rebuild", str(repo))),
            environment=FrozenOrderedDict[str, str](),
        )
    assert (
        stopped.value.code
        == "librarian: could not validate the installed package metadata"
    )


def test_rebuild_reports_undecodable_output_without_repeating_the_build(
    repo: Path,
) -> None:
    launcher = InProcessLaunch(
        indexer=RecordedIndex(data=b"\xff"), commands=FrozenList(("index",))
    )

    def refusal() -> str:
        with pytest.raises(SystemExit) as stopped:
            _ = main(
                FrozenList(("rebuild", str(repo))),
                environment=FrozenOrderedDict[str, str](),
                open_application=launcher.opened,
            )
        return str(stopped.value.code)

    failure = refusal()
    assert (
        failure
        == "librarian: compiler indexing failed during index output decoding"
    )
    assert refusal() == failure


def test_delayed_rebuild_cannot_fall_back_to_the_parent_project(
    repo: Path,
) -> None:
    with pytest.raises(SystemExit) as stopped:
        _ = main(
            FrozenList(("rebuild", str(repo / "removed"))),
            environment=FrozenOrderedDict[str, str](),
        )
    assert stopped.value.code == NOT_A_REPOSITORY
    assert not (repo / ".git" / "librarian").exists()
