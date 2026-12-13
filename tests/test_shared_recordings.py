from dataclasses import replace
from typing import Final
lazy from collections.abc import Sequence
lazy from pathlib import Path

from pygit2 import Repository, init_repository
from pygit2.enums import ResetMode
from std.collections import FrozenList, FrozenOrderedSet

from librarian.core import units
from librarian.core.keys import Version
from librarian.core.units import Check, Recorded, RuleTool, Tool, ToolName, Unit
from librarian.shell.application import (
    CaseRun,
    ModuleRun,
    SessionRuns,
    recorded,
    share_run,
)
from librarian.shell.interfaces.library import Keys
from tests.program import librarian_at, make_repo
from tests.support import FakeCode, commit, entry, symbol
lazy from librarian.core.reaches import UnitKey

RECORDINGS: Final = "refs/notes/librarian-recordings"
SHARED: Final = f"{RECORDINGS}:{RECORDINGS}"
HEADS: Final = "refs/heads/*:refs/heads/*"
TEST_FILE: Final = "tests/test_billing.py"
PYTEST: Final = Check(
    tool=Tool(name=ToolName("pytest"), version=Version("9")),
    rule=RuleTool(id="pytest"),
    config=FrozenList(),
    reach=Recorded(),
)
IMPORTED: Final = FrozenList((
    FakeCode(co_filename="billing.py", co_name="<module>", co_firstlineno=1),
    FakeCode(co_filename=TEST_FILE, co_name="<module>", co_firstlineno=1),
))
RAN: Final = FrozenList((
    FakeCode(co_filename="billing.py", co_name="total", co_firstlineno=6),
    FakeCode(co_filename="billing.py", co_name="amount", co_firstlineno=15),
    FakeCode(co_filename=TEST_FILE, co_name="test_amount", co_firstlineno=4),
))


def _codes(repo: Path, ran: Sequence[FakeCode]) -> FrozenList[FakeCode]:
    return FrozenList(
        replace(code, co_filename=str(repo / code.co_filename)) for code in ran
    )


def _record(repo: Path) -> None:
    librarian = librarian_at(repo)
    found = recorded(
        librarian,
        runs=SessionRuns(
            modules=FrozenList((
                ModuleRun(
                    path=repo / TEST_FILE,
                    codes=_codes(repo, IMPORTED),
                    opened=FrozenOrderedSet(),
                ),
            )),
            cases=FrozenList((
                CaseRun(
                    path=repo / TEST_FILE,
                    test="test_amount",
                    case=None,
                    codes=_codes(repo, RAN),
                    opened=FrozenOrderedSet(),
                ),
            )),
        ),
    )
    assert found.unrecorded == FrozenList()
    librarian.graph.record("recorded", recordings=found.recordings)
    share_run(librarian, run="recorded")


def _clone(repo: Path, into: Path, *refspecs: str) -> Path:
    cloned = init_repository(into)
    for name, refspec in enumerate((HEADS, *refspecs)):
        _ = cloned.remotes.create(str(name), str(repo), refspec).fetch()
    cloned.reset(Repository(repo).head.target, ResetMode.HARD)
    return into


def _keyed(repo: Path) -> UnitKey:
    opened = Keys.opened(librarian_at(repo))
    assert isinstance(opened, Keys)
    graph = opened.session.graph
    test = entry(graph.by_id, symbol(f"{TEST_FILE}::test_amount"))
    unit = Unit(check=PYTEST, subject=units.TestCase(test=test, case=None))
    return entry(opened.unit_keys((unit,)), unit)


def test_a_clone_with_the_shared_recordings_keys_as_the_recorder_did(
    repo: Path, tmp_path: Path
) -> None:
    commit(make_repo(repo, with_index=False), "tests")
    unrecorded = _keyed(_clone(repo, tmp_path / "before"))
    _record(repo)
    recorded = _keyed(repo)
    assert Repository(repo).references.get(RECORDINGS) is not None
    assert _keyed(_clone(repo, tmp_path / "shared", SHARED)) == recorded
    assert _keyed(_clone(repo, tmp_path / "alone")) == unrecorded
    assert recorded != unrecorded
