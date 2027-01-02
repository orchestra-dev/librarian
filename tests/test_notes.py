from typing import Final

import pytest
from pygit2 import Blob, Commit, Oid, Repository, Signature, Tree
from pygit2.enums import FileMode
from std.collections import FrozenList, FrozenOrderedDict
from std.effect import do
from std.record import amend, to
from std.result import raised
from std.runtime import run
lazy from std.collections import OrderedMapping
lazy from std.effect import Environment, Steps

from librarian.core import holds
from librarian.core.digests import Digest
from librarian.core.observations import Refused, Synced
from librarian.core.outcomes import NonDeterministic, Observed
from librarian.core.recordings import (
    CaseRecording,
    ModuleRecording,
    Recording,
    case_names,
    module_name,
)
from librarian.core.symbols import body_of, extract
from librarian.shell.infrastructure.notes import store
from librarian.shell.infrastructure.notes.data import about_key, notes_tree
from librarian.shell.infrastructure.notes.snapshots import materialize
from librarian.shell.infrastructure.notes.store import (
    LOCAL_OUTCOMES,
    OUTCOMES,
    Log,
    Outcomes,
    RecordingNotes,
)
from librarian.shell.infrastructure.notes.transport import (
    MAIN_REF,
    SnapshotRemote,
)
from librarian.shell.interfaces.cli import OK, REFUSED, main
from librarian.shell.run_notes import (
    CASE,
    CLOSURE,
    MODULE,
    OPENED,
    RUN_FILE,
    about_run,
)
from tests import note_repositories
from tests.fakes import FakeOpener
from tests.note_exchanges import fetched, sync
from tests.note_repositories import (
    CENTS,
    FAILED,
    LOCAL_ENVIRONMENT,
    NOTED_RECORDING,
    PASSED,
    PLAIN,
    RUN_NOTES,
    RUNS_REF,
    SHOP_CASE,
    SHOP_RECORDING,
    TEST_FILE,
    TWO,
    UNIT,
    Clones,
)
from tests.support import FakeClock, entry, module_ran, repo_path, symbol


def test_a_session_keeps_all_its_recordings_in_one_snapshot(
    clones: Clones,
) -> None:
    store = RecordingNotes(repository=clones.ours)
    other = Recording(
        test=repo_path("tests/test_rates.py"),
        content=Digest("5e"),
        commit=holds.Commit("abc"),
        module=module_ran("tests/test_rates.py", body=Digest("6f")),
        cases=FrozenList(),
    )
    store.put(FrozenList(NOTED_RECORDING))
    store.put(FrozenList(other, NOTED_RECORDING))
    assert note_repositories.history(clones.ours) == 1
    modules = Log(repository=clones.ours, ref=RUNS_REF, wire=MODULE)
    first_module = about_run(module_name(NOTED_RECORDING.module))
    assert modules.get(first_module)
    other_module = about_run(module_name(other.module))
    assert modules.get(other_module)


def test_sibling_cases_share_one_closure_and_one_set_of_paths(
    clones: Clones,
) -> None:
    RecordingNotes(repository=clones.ours).put((NOTED_RECORDING,))
    cases = Log(repository=clones.ours, ref=RUNS_REF, wire=CASE)
    [first], [second] = (
        cases.get(about_run(name)) for name in case_names(NOTED_RECORDING)
    )
    assert first.test == CENTS.test
    assert second.test == PLAIN.test
    assert first.closure == second.closure
    assert first.opened == second.opened
    closure = clones.ours.lookup_note(
        first.closure, "refs/notes/librarian-runs"
    )
    assert str(closure.id) == first.closure
    [part] = raised(CLOSURE.parse(closure.message)).files
    files = Log(repository=clones.ours, ref=RUNS_REF, wire=RUN_FILE)
    [file] = files.get(part)
    assert file.path == repo_path("billing.py")
    assert file.names == ("total",)
    opened = clones.ours.lookup_note(first.opened, "refs/notes/librarian-runs")
    assert str(opened.id) == first.opened
    assert raised(OPENED.parse(opened.message)).paths == (
        repo_path("rates.json"),
    )


def test_module_run_names_its_own_closure_and_opened_paths(
    clones: Clones,
) -> None:
    RecordingNotes(repository=clones.ours).put((NOTED_RECORDING,))
    cases = Log(repository=clones.ours, ref=RUNS_REF, wire=CASE)
    iterator_case_names = iter(case_names(NOTED_RECORDING))
    case_key = about_run(next(iterator_case_names))
    [first] = cases.get(case_key)
    modules = Log(repository=clones.ours, ref=RUNS_REF, wire=MODULE)
    module_key = about_run(module_name(NOTED_RECORDING.module))
    [module] = modules.get(module_key)
    assert module.path == NOTED_RECORDING.test
    assert module.closure != first.closure
    assert module.opened != first.opened


def test_sync_shares_the_closure_but_keeps_distinct_opened_paths(
    clones: Clones,
) -> None:
    RecordingNotes(repository=clones.ours).put((SHOP_RECORDING,))
    other = amend(SHOP_CASE, to(CaseRecording, opened=CENTS.opened))
    RecordingNotes(repository=clones.theirs).put((
        amend(SHOP_RECORDING, to(Recording, cases=FrozenList(other))),
    ))
    for repository in (clones.ours, clones.theirs):
        assert sync(
            repository,
            kinds=RUN_NOTES,
            remote="origin",
            environment=LOCAL_ENVIRONMENT,
        ) == Synced(kinds=RUN_NOTES)
    cases = Log(repository=clones.remote, ref=RUNS_REF, wire=CASE)
    [name] = case_names(SHOP_RECORDING)
    old, new = cases.get(about_run(name))
    assert old.closure == new.closure
    assert old.opened != new.opened
    _shared_files(clones.remote, closure_id=old.closure)


def _shared_files(repository: Repository, *, closure_id: Digest) -> None:
    closures = Log(repository=repository, ref=RUNS_REF, wire=CLOSURE)
    [closure] = closures.get(closure_id)
    files = Log(repository=repository, ref=RUNS_REF, wire=RUN_FILE)
    [before], [after] = (files.get(part) for part in closure.files)
    assert before.path == repo_path("b.py")
    assert before.names == ("rate",)
    assert after.path == repo_path("shop.py")
    assert after.names == ("fee", "price")


ORIGINAL: Final = b"DEFAULT = 1\n\ndef test_total():\n    assert DEFAULT\n"


MOVED: Final = b"start()\n" + ORIGINAL


CHANGED: Final = ORIGINAL.replace(b"assert DEFAULT", b"assert DEFAULT > 0")


OLD: Final = Signature("t", "t@example.com", 1, 0)


RECENT: Final = Signature("t", "t@example.com", 100, 0)


CUTOFF: Final = 50


def _revision(
    repository: Repository,
    data: bytes,
    *,
    branch: str = "main",
    when: Signature = OLD,
) -> None:
    tests = repository.TreeBuilder()
    tests.insert("test_billing.py", repository.create_blob(data), FileMode.BLOB)
    tree = repository.TreeBuilder()
    tree.insert("tests", tests.write(), FileMode.TREE)
    ref = f"refs/heads/{branch}"
    parent = repository.references.get(ref)
    _ = repository.create_commit(
        ref,
        when,
        when,
        branch,
        tree.write(),
        [parent.peel(Commit).id] if parent is not None else [],
    )


def _from_source(data: bytes) -> Recording:
    defined = extract(NOTED_RECORDING.test, source=data)
    toplevel = entry(defined, symbol(f"{TEST_FILE}::<toplevel>"))
    module = amend(
        NOTED_RECORDING.module, to(ModuleRecording, body=body_of(toplevel))
    )
    body = body_of(entry(defined, CENTS.test))
    ran = amend(CENTS, to(CaseRecording, body=body))
    return amend(
        NOTED_RECORDING, to(Recording, module=module, cases=FrozenList(ran))
    )


def _old_run(repository: Repository, data: bytes) -> Recording:
    recording = _from_source(data)
    RecordingNotes(repository=repository, clock=FakeClock(now=1)).put((
        recording,
    ))
    return recording


def _prune(repository: Repository) -> Synced | Refused:
    remote = SnapshotRemote(
        repository=repository, remote="origin", environment=LOCAL_ENVIRONMENT
    )
    return raised(store.prune_runs(remote, before=CUTOFF) > run)


def _case_id(recording: Recording) -> Digest:
    [name] = case_names(recording)
    return about_run(name)


def test_pruning_keeps_live_remote_and_local_branches_and_shared_content(
    clones: Clones,
) -> None:
    _revision(clones.remote, b"")
    _revision(clones.remote, ORIGINAL, branch="maintenance")
    _revision(clones.ours, CHANGED, branch="unpublished")
    live = _old_run(clones.ours, ORIGINAL)
    local = _old_run(clones.ours, CHANGED)
    expired = _old_run(clones.ours, MOVED)
    assert isinstance(_prune(clones.ours), Synced)
    cases = Log(repository=clones.remote, ref=RUNS_REF, wire=CASE)
    assert cases.get(_case_id(expired)) == ()
    assert cases.get(_case_id(local))
    [kept] = cases.get(_case_id(live))
    closures = Log(repository=clones.remote, ref=RUNS_REF, wire=CLOSURE)
    [closure] = closures.get(kept.closure)
    [part] = closure.files
    assert Log(repository=clones.remote, ref=RUNS_REF, wire=RUN_FILE).get(part)
    assert note_repositories.history(clones.remote) == 1


def test_pruning_drops_unreachable_runs_and_their_unshared_data(
    clones: Clones,
) -> None:
    _revision(clones.remote, ORIGINAL)
    _ = _old_run(clones.ours, ORIGINAL)
    _revision(clones.remote, b"start()\n")
    assert isinstance(_prune(clones.ours), Synced)
    assert not note_repositories.notes_tree(clones.remote)
    assert note_repositories.tip(clones.ours) == note_repositories.tip(
        clones.remote
    )


def test_pruning_keeps_recent_bodies_young_runs_and_opaque_entries(
    clones: Clones,
) -> None:
    _revision(clones.remote, ORIGINAL, when=RECENT)
    _revision(clones.remote, MOVED, when=RECENT)
    recent = _old_run(clones.ours, ORIGINAL)
    young = _from_source(CHANGED)
    RecordingNotes(repository=clones.ours, clock=FakeClock(now=CUTOFF)).put((
        young,
    ))
    other = note_repositories.about(clones.ours, "opaque")
    note_repositories.runs(clones.ours).add(FrozenOrderedDict((other, 7)))
    assert isinstance(_prune(clones.ours), Synced)
    cases = Log(repository=clones.remote, ref=RUNS_REF, wire=CASE)
    assert cases.get(_case_id(recent))
    assert cases.get(_case_id(young))
    assert note_repositories.runs(clones.remote).get(other) == (7,)


def test_pruning_refuses_missing_branches_and_nonpositive_windows(
    clones: Clones,
) -> None:
    _ = _old_run(clones.ours, ORIGINAL)
    tip = note_repositories.tip(clones.ours)
    assert isinstance(_prune(clones.ours), Refused)
    assert (
        main(
            (
                "--repo",
                clones.ours.workdir,
                "notes",
                "prune-runs",
                "--keep-days",
                "0",
            ),
            environment=LOCAL_ENVIRONMENT,
        )
        == REFUSED
    )
    assert note_repositories.tip(clones.ours) == tip
    assert note_repositories.tip(clones.remote) is None


def test_pruning_rechecks_age_after_another_writer_publishes(
    clones: Clones,
) -> None:
    _revision(clones.remote, b"")
    expired = _old_run(clones.ours, MOVED)
    young = _from_source(CHANGED)
    RecordingNotes(repository=clones.theirs, clock=FakeClock(now=CUTOFF)).put((
        young,
    ))

    @do
    def concurrent(
        remote: SnapshotRemote,
        *,
        at: OrderedMapping[str, Oid],
        updates: OrderedMapping[str, Oid | None],
    ) -> Steps[bool, OSError, Environment]:
        if note_repositories.tip(clones.remote) is None:
            syncing = store.sync(
                clones.theirs,
                kinds=RUN_NOTES,
                remote="origin",
                environment=LOCAL_ENVIRONMENT,
            )
            assert (yield from syncing) == Synced(kinds=RUN_NOTES)
        applied = yield from remote.apply_ref_updates(at=at, updates=updates)
        return applied

    remote = SnapshotRemote(
        repository=clones.ours,
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
        replacing=concurrent,
    )
    pruning = store.prune_runs(remote, before=CUTOFF)
    assert raised(pruning > run) == Synced(kinds=RUN_NOTES)
    cases = Log(repository=clones.remote, ref=RUNS_REF, wire=CASE)
    assert not cases.get(_case_id(expired))
    assert cases.get(_case_id(young))


def test_duplicate_runs_from_another_clone_keep_the_newer_date(
    clones: Clones,
) -> None:
    _revision(clones.remote, b"")
    original = _old_run(clones.ours, ORIGINAL)
    RecordingNotes(repository=clones.theirs, clock=FakeClock(now=CUTOFF)).put((
        original,
    ))
    assert isinstance(_prune(clones.theirs), Synced)
    assert isinstance(_prune(clones.ours), Synced)
    cases = Log(repository=clones.remote, ref=RUNS_REF, wire=CASE)
    [retained] = cases.get(_case_id(original))
    assert retained.noted_at == CUTOFF


def test_the_notes_sync_command_shares_the_recordings(clones: Clones) -> None:
    RecordingNotes(repository=clones.ours).put(FrozenList(NOTED_RECORDING))
    assert (
        main(
            ("--repo", clones.ours.workdir, "notes", "sync"),
            environment=LOCAL_ENVIRONMENT,
            open_application=FakeOpener(application=None),
        )
        == OK
    )
    assert note_repositories.tip(clones.remote) == note_repositories.tip(
        clones.ours
    )
    assert (
        main(
            ("--repo", clones.ours.workdir, "notes", "sync", "nowhere"),
            environment=LOCAL_ENVIRONMENT,
            open_application=FakeOpener(application=None),
        )
        == REFUSED
    )


def test_runs_snapshot_retries_after_a_concurrent_publication(
    clones: Clones,
) -> None:
    shared = note_repositories.about(clones.ours, "test")
    note_repositories.runs(clones.ours).add(FrozenOrderedDict((shared, 1)))
    note_repositories.runs(clones.theirs).add(FrozenOrderedDict((shared, TWO)))

    @do
    def publish_concurrent_runs(
        remote: SnapshotRemote,
        *,
        at: OrderedMapping[str, Oid],
        updates: OrderedMapping[str, Oid | None],
    ) -> Steps[bool, OSError, Environment]:
        if remote.repository.path == clones.ours.path and not at:
            syncing = store.sync(
                clones.theirs,
                kinds=RUN_NOTES,
                remote="origin",
                environment=LOCAL_ENVIRONMENT,
            )
            assert (yield from syncing) == Synced(kinds=RUN_NOTES)
        applied = yield from remote.apply_ref_updates(at=at, updates=updates)
        return applied

    syncing = store.sync(
        clones.ours,
        kinds=RUN_NOTES,
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
        replacing=publish_concurrent_runs,
    )
    assert raised(syncing > run) == Synced(kinds=RUN_NOTES)
    assert note_repositories.runs(clones.remote).get(shared) == (1, TWO)
    assert note_repositories.history(clones.remote) == 1


@pytest.mark.parametrize("invalid", FrozenList(b"1\n", b"\xff\n"))
def test_unreadable_evidence_prevents_reuse_until_a_new_run(
    clones: Clones,
    invalid: bytes,
) -> None:
    repository = clones.ours
    outcomes = Outcomes(repository=repository)
    outcomes.put(FrozenOrderedDict((UNIT, PASSED)))
    current = repository.lookup_reference(LOCAL_OUTCOMES).peel(Commit)
    key = about_key(UNIT)
    [bucket] = current.tree
    [note] = bucket.peel(Tree)
    unreadable = repository.create_blob(note.peel(Blob).data + invalid)
    tree = notes_tree(repository, blobs=FrozenOrderedDict((key, unreadable)))
    damaged = note_repositories.detached(repository, tree, message="unreadable")
    repository.lookup_reference(LOCAL_OUTCOMES).set_target(damaged)
    assert note_repositories.outcome(repository) is None
    snapshot = materialize(repository, keys=(UNIT,), sources=(damaged,))
    assert not repository.revparse_single(str(snapshot)).peel(Tree)
    outcomes.put(FrozenOrderedDict((UNIT, FAILED)))
    assert note_repositories.outcome(repository) == FAILED


@pytest.mark.parametrize("other", FrozenList(FAILED, PASSED))
def test_local_and_published_evidence_must_agree(
    clones: Clones,
    other: Observed,
) -> None:
    Outcomes(repository=clones.remote).put(FrozenOrderedDict((UNIT, FAILED)))
    tip = clones.remote.lookup_reference(LOCAL_OUTCOMES).peel(Commit).id
    _ = clones.remote.references.create(MAIN_REF, tip)
    later = amend(other, to(Observed, commit=holds.Commit("c9")))
    Outcomes(repository=clones.ours).put(FrozenOrderedDict((UNIT, later)))
    assert isinstance(
        fetched(
            clones.ours,
            kinds=(OUTCOMES,),
            remote="origin",
            environment=LOCAL_ENVIRONMENT,
        ),
        Synced,
    )
    expected = (
        FAILED
        if other == FAILED
        else NonDeterministic(observed=FrozenList(FAILED, later))
    )
    assert note_repositories.outcome(clones.ours) == expected
