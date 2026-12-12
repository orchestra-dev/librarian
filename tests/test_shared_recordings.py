from typing import Final, final
lazy from pathlib import Path

from pygit2 import Repository, init_repository
from pygit2.enums import ResetMode
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.core.holds import CheckRun
from librarian.core.keys import CheckName, Key, Scope, Tool, Version
from librarian.core.recordings import Covered
from librarian.shell.application import CaseRun, record_run, recorded, share_run
from librarian.shell.interfaces.library import Keys
from tests.program import librarian_at, make_repo
from tests.support import FakeCode, commit, repo_path, tracked_file

RECORDINGS: Final = "refs/notes/librarian-recordings"
SHARED: Final = f"{RECORDINGS}:{RECORDINGS}"
HEADS: Final = "refs/heads/*:refs/heads/*"
TEST_FILE: Final = "tests/test_billing.py"
RUN: Final = CheckRun(
    check=CheckName("pytest"),
    scope=Scope(path=repo_path("tests"), part=None),
    pins=FrozenOrderedDict[Tool, Version](((Tool("pytest"), Version("9")),)),
)
RAN: Final = (
    ("billing.py", "<module>", 1),
    ("billing.py", "total", 6),
    ("billing.py", "amount", 15),
    (TEST_FILE, "<module>", 1),
    (TEST_FILE, "test_amount", 4),
)


@final
@record
class Keyed:
    test: Key
    covered: FrozenOrderedSet[str]
    symbols: FrozenList[Key]


def _record(repo: Path) -> None:
    codes = FrozenList(
        FakeCode(
            co_filename=str(repo / path), co_name=name, co_firstlineno=line
        )
        for path, name, line in RAN
    )
    librarian = librarian_at(repo)
    found = recorded(
        librarian,
        runs=FrozenList((
            CaseRun(
                path=repo / TEST_FILE,
                test="test_amount",
                case=None,
                codes=codes,
                opened=FrozenOrderedSet(),
            ),
        )),
    )
    record_run(librarian, run="recorded", recordings=found)
    share_run(librarian, run="recorded")


def _clone(repo: Path, into: Path, *refspecs: str) -> Path:
    cloned = init_repository(into)
    for name, refspec in enumerate((HEADS, *refspecs)):
        _ = cloned.remotes.create(str(name), str(repo), refspec).fetch()
    cloned.reset(Repository(repo).head.target, ResetMode.HARD)
    return into


def _keyed(repo: Path) -> Keyed:
    keys = Keys.opened(librarian_at(repo))
    assert isinstance(keys, Keys)
    found = keys.symbols_in(tracked_file(keys.tree, "billing.py"))
    assert isinstance(found, FrozenList)
    coverages = keys.coverages(found)
    return Keyed(
        test=keys.test_key(RUN, test=tracked_file(keys.tree, TEST_FILE)),
        covered=FrozenOrderedSet(
            str(each.symbol.id)
            for each in coverages.symbols
            if isinstance(each, Covered)
        ),
        symbols=FrozenList(
            keys.covered_keys(RUN, coverages=coverages).values()
        ),
    )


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
    assert recorded.test != unrecorded.test
    assert "billing.py::total" in recorded.covered
    assert unrecorded.covered == FrozenOrderedSet()
