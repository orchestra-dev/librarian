from typing import Final
lazy from pathlib import Path

from pygit2 import Commit, init_repository
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core import holds
from librarian.core.keys import Key
from librarian.core.outcomes import (
    Failed,
    Finding,
    NonDeterministic,
    Observed,
    Passed,
)
from librarian.shell.infrastructure.notes import Outcomes
from librarian.shell.infrastructure.notes.snapshots import materialize
from tests.support import repo_path

REF: Final = "refs/notes/librarian-outcomes"
UNCHANGED: Final = Key("unchanged")
EDITED: Final = Key("edited")
REMOVED: Final = Key("removed")
NEW: Final = Key("new")
UNPROVEN: Final = Key("unproven")
CONFLICT: Final = Key("conflict")
PASSED: Final = Observed(outcome=Passed(), commit=holds.Commit("old"))
FAILED: Final = Observed(
    outcome=Failed(
        first=Finding(
            path=repo_path("check.py"),
            span=None,
            rule="check",
            message="failed",
        ),
        rest=FrozenList(),
    ),
    commit=holds.Commit("new"),
)


def test_snapshot_retains_applicable_legacy_observations(
    tmp_path: Path,
) -> None:
    repository = init_repository(tmp_path)
    outcomes = Outcomes(repository=repository)
    outcomes.put(
        FrozenOrderedDict(
            (key, PASSED) for key in (UNCHANGED, EDITED, REMOVED, CONFLICT)
        )
    )
    legacy = repository.lookup_reference(REF).peel(Commit)
    outcomes.put(FrozenOrderedDict(((NEW, PASSED), (CONFLICT, FAILED))))
    observed = repository.lookup_reference(REF).peel(Commit)
    same_tree = (UNCHANGED, CONFLICT, UNPROVEN)
    before = outcomes.noted(same_tree)

    tip = materialize(
        repository, keys=(*same_tree, NEW), sources=(legacy.id, observed.id)
    )
    snapshot = repository[tip].peel(Commit)
    repository.lookup_reference(REF).set_target(tip)

    assert not snapshot.parents
    assert all(len(entry.name or "") == 2 for entry in snapshot.tree)
    after = outcomes.noted((*same_tree, NEW, EDITED, REMOVED))
    assert after[UNCHANGED] == before[UNCHANGED] == PASSED
    assert after[NEW] == PASSED
    assert after[EDITED] is after[REMOVED] is after[UNPROVEN] is None
    before_conflict = before[CONFLICT]
    after_conflict = after[CONFLICT]
    assert isinstance(before_conflict, NonDeterministic)
    assert isinstance(after_conflict, NonDeterministic)
    assert set(after_conflict.observed) == set(before_conflict.observed)
