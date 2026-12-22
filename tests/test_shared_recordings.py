from dataclasses import replace
from typing import Final
lazy from pathlib import Path

from pygit2 import Repository, init_repository
from pygit2.enums import ResetMode
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
lazy from std.collections import OrderedSequence

from librarian.core import units
from librarian.core.keys import Version
from librarian.core.observations import Synced
from librarian.core.units import (
    Check,
    Composed,
    Recorded,
    RuleId,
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
from librarian.shell.infrastructure.notes.store import KINDS, sync
from librarian.shell.interfaces.library import Keys
from tests.program import RepoIndex, librarian_at, make_repo, write_index
from tests.scip_fixtures import billing_index
from tests.support import FakeCode, commit, entry, symbol
lazy from librarian.core.reaches import UnitKey

RUNS: Final = "refs/notes/librarian-runs"
HEADS: Final = "refs/heads/*:refs/heads/*"
TEST_FILE: Final = "tests/test_billing.py"
PYTEST: Final = Check(
    tool=Tool(name=ToolName("pytest"), version=Version("9")),
    rule=RuleTool(id=RuleId("pytest")),
    config=FrozenList(),
    reach=Recorded(),
)
MUTMUT: Final = Check(
    tool=Tool(name=ToolName("mutmut"), version=Version("3")),
    rule=RuleTool(id=RuleId("mutmut")),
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

SHARED_REMOTE: Final = "shared"


def _codes(
    repo: Path,
    ran: OrderedSequence[FakeCode],
) -> OrderedSequence[FakeCode]:
    return FrozenList(
        replace(code, co_filename=str(repo / code.co_filename)) for code in ran
    )


def _record(repo: Path, ran: OrderedSequence[FakeCode] = RAN) -> None:
    librarian = librarian_at(repo)
    found = recorded(
        librarian,
        runs=SessionRuns(
            modules=FrozenList((
                ModuleRun(
                    path=repo / TEST_FILE,
                    codes=FrozenList(_codes(repo, IMPORTED)),
                    opened=FrozenOrderedSet(),
                ),
            )),
            cases=FrozenList((
                CaseRun(
                    path=repo / TEST_FILE,
                    test="test_amount",
                    case=None,
                    codes=FrozenList(_codes(repo, ran)),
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


def _keys(repo: Path) -> tuple[UnitKey, UnitKey]:
    opened = Keys.opened(librarian_at(repo))
    assert isinstance(opened, Keys)
    graph = opened.session.graph
    test = entry(graph.by_id, symbol(f"{TEST_FILE}::test_amount"))
    amount = entry(graph.by_id, symbol("billing.py::Invoice.amount"))
    case = Unit(check=PYTEST, subject=units.TestCase(test=test, case=None))
    mutant = Unit(
        check=MUTMUT,
        subject=units.Mutant(symbol=amount, mutation=units.EveryMutation()),
    )
    found = opened.analysis.static_unit_keys((case, mutant))
    return entry(found, case), entry(found, mutant)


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


def test_recording_and_sharing_runs_changes_no_key(
    repo: Path,
    tmp_path: Path,
) -> None:
    commit(make_repo(repo, index=RepoIndex.OMITTED), "tests")
    shared = tmp_path / "shared.git"
    _ = init_repository(shared, bare=True)
    ours = _sharing(_clone(repo, tmp_path / "ours"), shared=shared)
    write_index(ours, billing_index())
    unrecorded = _keys(ours)
    _record(ours)
    assert Repository(ours).references.get(RUNS) is not None
    assert _keys(ours) == unrecorded
    _synced(ours)
    theirs = _sharing(_clone(repo, tmp_path / "theirs"), shared=shared)
    _synced(theirs)
    write_index(theirs, billing_index())
    assert Repository(theirs).references.get(RUNS) is not None
    assert _keys(theirs) == unrecorded
