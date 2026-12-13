from dataclasses import replace
from functools import reduce
from typing import Final
lazy from collections.abc import Sequence
lazy from pathlib import Path

from pygit2 import Repository, init_repository
from pygit2.enums import ResetMode
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core import units
from librarian.core.keys import Version
from librarian.core.observations import Synced
from librarian.core.units import (
    Check,
    Composed,
    Recorded,
    RuleTool,
    Tool,
    ToolName,
    Unit,
)
from librarian.shell.application import (
    CaseRun,
    ModuleRun,
    SessionRuns,
    recorded,
    share_run,
)
from librarian.shell.infrastructure.notes import KINDS, sync
from librarian.shell.interfaces.library import Keys
from tests.program import librarian_at, make_repo
from tests.support import BILLING, FakeCode, commit, entry, stage, symbol
lazy from librarian.core.reaches import UnitKey

RECORDINGS: Final = "refs/notes/librarian-recordings"
RUNS: Final = "refs/notes/librarian-runs"
SHARED: Final = (f"{RECORDINGS}:{RECORDINGS}", f"{RUNS}:{RUNS}")
HEADS: Final = "refs/heads/*:refs/heads/*"
TEST_FILE: Final = "tests/test_billing.py"
PYTEST: Final = Check(
    tool=Tool(name=ToolName("pytest"), version=Version("9")),
    rule=RuleTool(id="pytest"),
    config=FrozenList(),
    reach=Recorded(),
)
MUTMUT: Final = Check(
    tool=Tool(name=ToolName("mutmut"), version=Version("3")),
    rule=RuleTool(id="mutmut"),
    config=FrozenList(),
    reach=Composed(by=PYTEST),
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

WITHOUT_TOTAL: Final = FrozenList(
    each for each in RAN if each.co_name != "total"
)
SHARED_REMOTE: Final = "shared"
UNCALLED: Final = ("return total(self.items)", "return len(self.items)")


def _codes(repo: Path, ran: Sequence[FakeCode]) -> FrozenList[FakeCode]:
    return FrozenList(
        replace(code, co_filename=str(repo / code.co_filename)) for code in ran
    )


def _record(repo: Path, ran: Sequence[FakeCode] = RAN) -> None:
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
                    codes=_codes(repo, ran),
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
    assert _keyed(_clone(repo, tmp_path / "shared", *SHARED)) == recorded
    assert _keyed(_clone(repo, tmp_path / "alone")) == unrecorded
    assert recorded != unrecorded


def _keys(repo: Path) -> tuple[UnitKey, UnitKey]:
    opened = Keys.opened(librarian_at(repo))
    assert isinstance(opened, Keys)
    graph = opened.session.graph
    test = entry(graph.by_id, symbol(f"{TEST_FILE}::test_amount"))
    amount = entry(graph.by_id, symbol("billing.py::Invoice.amount"))
    case = Unit(check=PYTEST, subject=units.TestCase(test=test, case=None))
    mutant = Unit(
        check=MUTMUT, subject=units.Mutant(symbol=amount, mutation="0")
    )
    found = opened.unit_keys((case, mutant))
    return entry(found, case), entry(found, mutant)


def _edited(repo: Path, *edits: tuple[str, str]) -> Path:
    text = reduce(lambda done, edit: done.replace(*edit), edits, BILLING)
    _ = (repo / "billing.py").write_text(text)
    stage(repo)
    commit(repo, "edit billing")
    return repo


def _sharing(repo: Path, *, shared: Path) -> Path:
    _ = Repository(repo).remotes.create(SHARED_REMOTE, str(shared))
    return repo


def _synced(repo: Path) -> None:
    found = sync(
        Repository(repo),
        kinds=KINDS,
        remote=SHARED_REMOTE,
        environment=FrozenOrderedDict[str, str](),
    )
    assert isinstance(found, Synced)


def test_two_trees_key_a_shared_test_from_their_own_recordings(
    repo: Path, tmp_path: Path
) -> None:
    commit(make_repo(repo, with_index=False), "tests")
    shared = tmp_path / "shared.git"
    _ = init_repository(shared, bare=True)
    ours = _sharing(_clone(repo, tmp_path / "ours"), shared=shared)
    theirs = _sharing(
        _edited(_clone(repo, tmp_path / "theirs"), UNCALLED), shared=shared
    )
    _record(ours)
    alone = _keys(ours)
    _synced(ours)
    _record(theirs, WITHOUT_TOTAL)
    their_alone = _keys(theirs)
    _synced(theirs)
    _synced(ours)
    assert _keys(ours) == alone
    assert _keys(theirs) == their_alone


def test_a_recording_whose_reads_all_changed_keys_the_case_statically(
    repo: Path, tmp_path: Path
) -> None:
    commit(make_repo(repo, with_index=False), "tests")
    _record(repo)
    edited = _edited(repo, ("i.price", "i.cost"), UNCALLED)
    unrecorded = _clone(edited, tmp_path / "unrecorded")
    assert _keys(edited) == _keys(unrecorded)
