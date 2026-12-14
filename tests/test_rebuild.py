from typing import Final
lazy from collections.abc import Sequence
lazy from pathlib import Path

import pytest
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.indexers import INDEXERS, IndexPlan, missing_message
from librarian.shell.interfaces.rebuild import NOT_A_REPOSITORY, OK, USAGE, main
from tests.fakes import FakeApplication, FakeOpener, call

ENVIRONMENT: Final = FrozenOrderedDict[str, str]((("LIBRARIAN_DB", "x"),))


def test_rebuild_builds_the_named_repository(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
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
    assert application.log.calls == FrozenList((call("build_index"),))
    assert not capsys.readouterr().err


def test_rebuild_names_each_missing_indexer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = IndexPlan(
        project="app",
        setup=FrozenList(),
        commands=FrozenList(),
        missing=INDEXERS,
        environment=None,
        tsconfig=None,
    )
    opener = FakeOpener(application=FakeApplication(plan=plan))
    assert (
        main(
            ["rebuild", str(tmp_path)],
            environment=ENVIRONMENT,
            open_application=opener,
        )
        == OK
    )
    assert capsys.readouterr().err == "".join(map(missing_message, INDEXERS))


@pytest.mark.parametrize(
    "arguments",
    FrozenList((FrozenList(("rebuild",)), FrozenList(("rebuild", "a", "b")))),
)
def test_rebuild_needs_one_repository(arguments: Sequence[str]) -> None:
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
