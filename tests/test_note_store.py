from concurrent.futures import ProcessPoolExecutor
from typing import Final

from pygit2 import Commit, Repository, Tree
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
lazy from std.collections import OrderedSequence

from librarian.core import holds
from librarian.core.keys import Key
from librarian.core.observations import Refused, Synced
from librarian.core.outcomes import NonDeterministic, Observed, Passed
from librarian.core.recordings import CaseRecording, Recording
from librarian.shell.infrastructure.notes.store import (
    LOCAL_OUTCOMES,
    RUNS,
    Outcomes,
    RecordingNotes,
    fetched,
    sync,
)
from tests import note_repositories
from tests.note_repositories import (
    DATA,
    FAILED,
    LOCAL_ENVIRONMENT,
    NOTED_RECORDING,
    PASSED,
    RUN_NOTES,
    SHOP,
    SHOP_CASE,
    SHOP_RECORDING,
    TWO,
    UNIT,
    Clones,
)
from tests.support import FakeClock, entry

THREE: Final = 3


def test_writing_the_same_recording_twice_adds_nothing(clones: Clones) -> None:
    store = RecordingNotes(repository=clones.ours, clock=FakeClock(now=1))
    store.put(FrozenList((NOTED_RECORDING,)))
    tip = note_repositories.tip(clones.ours)
    later = RecordingNotes(repository=clones.ours, clock=FakeClock(now=10))
    later.put((NOTED_RECORDING,))
    assert note_repositories.tip(clones.ours) == tip


def test_run_notes_ignore_traversal_order(
    clones: Clones,
) -> None:
    symbols = FrozenOrderedSet(reversed(SHOP))
    opened = FrozenOrderedSet(reversed(DATA))
    reordered = amend(
        SHOP_CASE,
        to(CaseRecording, symbols=symbols, opened=opened),
    )
    second = amend(
        SHOP_RECORDING, to(Recording, cases=FrozenList((reordered,)))
    )
    store = RecordingNotes(repository=clones.ours)
    store.put((SHOP_RECORDING,))
    tip = note_repositories.tip(clones.ours)
    store.put((second,))
    assert note_repositories.tip(clones.ours) == tip


def test_a_log_keeps_every_value_added(clones: Clones) -> None:
    about = note_repositories.about(clones.ours, "a")
    log = note_repositories.runs(clones.ours)
    assert log.get(about) == FrozenList[int]()
    log.add(FrozenOrderedDict(((about, 1),)))
    log.add(FrozenOrderedDict(((about, 2),)))
    assert log.get(about) == FrozenList((1, 2))


def test_two_clones_that_sync_end_with_the_same_notes(clones: Clones) -> None:
    shared = note_repositories.about(clones.ours, "shared")
    ours = note_repositories.about(clones.ours, "ours")
    note_repositories.runs(clones.ours).add(
        FrozenOrderedDict(((shared, 4), (ours, 1)))
    )
    note_repositories.runs(clones.theirs).add(FrozenOrderedDict(((shared, 5),)))
    for repository in (clones.ours, clones.theirs, clones.ours):
        assert sync(
            repository,
            kinds=RUN_NOTES,
            remote="origin",
            environment=LOCAL_ENVIRONMENT,
        ) == Synced(kinds=RUN_NOTES)
    assert (
        note_repositories.tip(clones.ours)
        == note_repositories.tip(clones.theirs)
        == note_repositories.tip(clones.remote)
    )
    assert note_repositories.runs(clones.theirs).get(ours) == (1,)
    assert note_repositories.runs(clones.theirs).get(shared) == (4, 5)
    assert all(
        isinstance(entry, Tree)
        for entry in note_repositories.notes_tree(clones.remote)
    )


def test_an_unreachable_remote_is_refused(clones: Clones) -> None:
    found = sync(
        clones.ours,
        kinds=RUN_NOTES,
        remote="nowhere",
        environment=LOCAL_ENVIRONMENT,
    )
    assert isinstance(found, Refused)
    assert found.kind == RUNS
    assert "git exit" in found.reason


def test_sync_keeps_all_run_lines_in_one_parentless_commit(
    clones: Clones,
) -> None:
    log = note_repositories.runs(clones.ours)
    for value in range(THREE):
        log.add(
            FrozenOrderedDict((
                (note_repositories.about(clones.ours, "a"), value),
            ))
        )
    _ = sync(
        clones.ours,
        kinds=RUN_NOTES,
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
    )
    assert note_repositories.history(clones.remote) == 1
    for later in range(THREE):
        log.add(
            FrozenOrderedDict((
                (note_repositories.about(clones.ours, "b"), later),
            ))
        )
    _ = sync(
        clones.ours,
        kinds=RUN_NOTES,
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
    )
    assert note_repositories.history(clones.remote) == 1
    assert log.get(note_repositories.about(clones.ours, "b")) == FrozenList(
        range(THREE)
    )
    assert note_repositories.runs(clones.remote).get(
        note_repositories.about(clones.ours, "a")
    ) == FrozenList(range(THREE))


def test_sync_reuses_the_published_snapshot_for_identical_run_lines(
    clones: Clones,
) -> None:
    log = note_repositories.runs(clones.ours)
    log.add(
        FrozenOrderedDict(((note_repositories.about(clones.ours, "a"), 1),))
    )
    assert sync(
        clones.ours,
        kinds=RUN_NOTES,
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
    ) == Synced(kinds=RUN_NOTES)
    published = note_repositories.tip(clones.remote)
    assert published is not None
    original = clones.ours.get(published)
    assert isinstance(original, Commit)
    detached = note_repositories.detached(
        clones.ours,
        original.tree_id,
        message="Same run lines, different snapshot",
    )
    clones.ours.lookup_reference("refs/notes/librarian-runs").set_target(
        detached
    )
    assert sync(
        clones.ours,
        kinds=RUN_NOTES,
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
    ) == Synced(kinds=RUN_NOTES)
    assert (
        note_repositories.tip(clones.ours)
        == note_repositories.tip(clones.remote)
        == published
    )


def test_fetch_keeps_local_notes_without_sending_them(clones: Clones) -> None:
    theirs = note_repositories.about(clones.theirs, "theirs")
    ours = note_repositories.about(clones.ours, "ours")
    note_repositories.runs(clones.ours).add(FrozenOrderedDict(((ours, 1),)))

    def receive() -> None:
        assert fetched(
            clones.ours,
            kinds=RUN_NOTES,
            remote="origin",
            environment=LOCAL_ENVIRONMENT,
        ) == Synced(kinds=RUN_NOTES)

    receive()
    assert note_repositories.tip(clones.remote) is None
    note_repositories.runs(clones.theirs).add(
        FrozenOrderedDict(((theirs, TWO),))
    )
    assert sync(
        clones.theirs,
        kinds=RUN_NOTES,
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
    ) == Synced(kinds=RUN_NOTES)
    shared = note_repositories.tip(clones.remote)
    receive()
    assert note_repositories.tip(clones.remote) == shared
    assert note_repositories.runs(clones.remote).get(ours) == ()
    assert note_repositories.runs(clones.ours).get(ours) == (1,)
    assert note_repositories.runs(clones.ours).get(theirs) == (TWO,)


def test_an_outcome_is_written_once_per_key(clones: Clones) -> None:
    outcomes = Outcomes(repository=clones.ours)
    outcomes.put(FrozenOrderedDict(((UNIT, FAILED),)))
    later = Observed(outcome=FAILED.outcome, commit=holds.Commit("c3"))
    outcomes.put(FrozenOrderedDict(((UNIT, later),)))
    assert note_repositories.outcome(clones.ours) == FAILED


MANY_KEYS: Final = 50


UNWANTED: Final = 20


def _many(prefix: str, count: int) -> OrderedSequence[Key]:
    return FrozenList(Key(f"{prefix}{index:060}") for index in range(count))


def test_the_outcomes_of_many_keys_read_back_in_one_pass(
    clones: Clones,
) -> None:
    wanted = _many("a", MANY_KEYS)
    outcomes = Outcomes(repository=clones.ours)
    outcomes.put(
        FrozenOrderedDict(
            (key, PASSED) for key in (*wanted, *_many("b", UNWANTED))
        )
    )
    failed, flaky, unknown = Key("f" * 64), Key("e" * 64), Key("d" * 64)
    outcomes.put(FrozenOrderedDict(((failed, FAILED),)))
    outcomes.put(FrozenOrderedDict(((flaky, FAILED),)))
    outcomes.put(FrozenOrderedDict(((flaky, PASSED),)))
    asked = FrozenList((*wanted, failed, flaky, unknown))
    found = outcomes.noted(asked)
    assert FrozenList(found) == asked
    assert all(found.get(key) == PASSED for key in wanted)
    assert found.get(failed) == FAILED
    assert found.get(flaky) == NonDeterministic(
        observed=FrozenList((FAILED, PASSED))
    )
    assert found.get(unknown) is None
    notes = clones.ours.lookup_reference(LOCAL_OUTCOMES).peel(Tree)
    assert all(isinstance(entry, Tree) for entry in notes)


def test_a_reader_observes_changes_to_the_outcomes_ref(clones: Clones) -> None:
    outcomes = Outcomes(repository=clones.ours)
    assert outcomes.noted((UNIT,)).get(UNIT) is None
    outcomes.put(FrozenOrderedDict(((UNIT, PASSED),)))
    assert outcomes.noted((UNIT,)).get(UNIT) == PASSED
    outcomes.put(FrozenOrderedDict(((UNIT, FAILED),)))
    assert isinstance(outcomes.noted((UNIT,)).get(UNIT), NonDeterministic)
    clones.ours.references.delete(LOCAL_OUTCOMES)
    assert outcomes.noted((UNIT,)).get(UNIT) is None


def test_no_outcomes_noted_reads_every_key_as_none(clones: Clones) -> None:
    keys = FrozenList((UNIT,))
    assert Outcomes(repository=clones.ours).noted(keys) == FrozenOrderedDict((
        (UNIT, None),
    ))


OBSERVED_AT_ONCE: Final = 100


def test_many_outcomes_observed_at_once_write_one_notes_commit(
    clones: Clones,
) -> None:
    outcomes = Outcomes(repository=clones.ours)
    same, changed = Key("f" * 64), Key("e" * 64)
    outcomes.put(FrozenOrderedDict(((same, PASSED), (changed, FAILED))))
    before = clones.ours.lookup_reference(LOCAL_OUTCOMES).target
    again = Observed(outcome=Passed(), commit=holds.Commit("c9"))
    fresh = _many("a", OBSERVED_AT_ONCE - 2)
    observed = FrozenOrderedDict((
        *((key, PASSED) for key in fresh),
        (same, again),
        (changed, PASSED),
    ))
    outcomes.put(observed)
    after = clones.ours.lookup_reference(LOCAL_OUTCOMES).peel(Commit)
    assert after.id != before
    assert not after.parents
    found = outcomes.noted(observed)
    assert all(found.get(key) == PASSED for key in fresh)
    assert found.get(same) == PASSED
    assert found.get(changed) == NonDeterministic(
        observed=FrozenList((FAILED, PASSED))
    )


def test_outcomes_already_noted_write_no_notes_commit(clones: Clones) -> None:
    outcomes = Outcomes(repository=clones.ours)
    outcomes.put(FrozenOrderedDict(((UNIT, FAILED),)))
    before = clones.ours.lookup_reference(LOCAL_OUTCOMES).target
    later = Observed(outcome=FAILED.outcome, commit=holds.Commit("c3"))
    outcomes.put(FrozenOrderedDict(((UNIT, later),)))
    assert clones.ours.lookup_reference(LOCAL_OUTCOMES).target == before
    assert note_repositories.outcome(clones.ours) == FAILED


WRITERS: Final = 8


KEYS_PER_WRITER: Final = 10


def _written_alone(repository: str, prefix: str) -> None:
    outcomes = Outcomes(repository=Repository(repository))
    for key in _many(prefix, KEYS_PER_WRITER):
        outcomes.put(FrozenOrderedDict(((key, PASSED),)))


def test_processes_observing_at_once_keep_every_outcome(clones: Clones) -> None:
    prefixes = FrozenList(f"{writer:x}" for writer in range(WRITERS))
    with ProcessPoolExecutor(WRITERS) as pool:
        _ = FrozenList(
            pool.map(_written_alone, (clones.ours.path,) * WRITERS, prefixes)
        )
    keys = FrozenList(
        key for prefix in prefixes for key in _many(prefix, KEYS_PER_WRITER)
    )
    found = Outcomes(repository=Repository(clones.ours.path)).noted(keys)
    assert all(found.get(key) == PASSED for key in keys)


def test_private_outcomes_keep_rejections_inside_their_own_run(
    clones: Clones,
) -> None:
    local = Outcomes(repository=clones.ours)
    queue = Outcomes.private(clones.ours, name="queue/one")
    next_run = Outcomes.private(clones.ours, name="queue/two")
    queue.put(FrozenOrderedDict(((UNIT, PASSED),)))
    assert entry(queue.noted((UNIT,)), UNIT) == PASSED
    queue.reject_reads((UNIT,))
    assert queue.noted((UNIT,)).get(UNIT) is None
    assert queue.rejected_reads((UNIT,)) == FrozenOrderedSet((UNIT,))
    for other in (local, next_run):
        assert not other.rejected_reads((UNIT,))
        assert other.noted((UNIT,)).get(UNIT) is None
    next_run.put(FrozenOrderedDict(((UNIT, PASSED),)))
    assert entry(next_run.noted((UNIT,)), UNIT) == PASSED
