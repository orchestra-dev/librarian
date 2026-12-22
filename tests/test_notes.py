from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from typing import Final, final
lazy from pathlib import Path

import pytest
from pygit2 import (
    Blob,
    Commit,
    Oid,
    Repository,
    Signature,
    Tree,
    init_repository,
)
from pygit2.enums import FileMode
from std.codec import Json
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.result import raised
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core import holds
from librarian.core.digests import Digest
from librarian.core.keys import Key
from librarian.core.observations import (
    Refused,
    Synced,
)
from librarian.core.outcomes import (
    Failed,
    Finding,
    NonDeterministic,
    Noted,
    Observed,
    Passed,
)
from librarian.core.recordings import (
    CaseRecording,
    Recording,
    case_names,
    module_name,
)
from librarian.core.symbols import Position, Span, body_of, extract
from librarian.shell.infrastructure.notes import (
    LOCAL_OUTCOMES,
    OUTCOMES,
    RUNS,
    Log,
    Outcomes,
    RecordingNotes,
    fetched,
    prune_runs,
    sync,
)
from librarian.shell.infrastructure.outcome_notes.data import (
    about_key,
    notes_tree,
)
from librarian.shell.infrastructure.outcome_notes.snapshots import materialize
from librarian.shell.infrastructure.outcome_notes.transport import (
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
from tests.fakes import FakeOpener
from tests.support import (
    FakeClock,
    entry,
    module_ran,
    repo_path,
    symbol,
    symbols,
)

WRITER: Final = Signature("t", "t@example.com")
RUNS_REF: Final = "refs/notes/librarian-runs"
NUMBERS: Final = Json(int, preserve_type=False)
RUN_NOTES: Final = FrozenList((RUNS,))
TWO: Final = 2
THREE: Final = 3
LOCAL_ENVIRONMENT: Final = FrozenOrderedDict[str, str]((
    ("GH_TOKEN", ""),
    ("GITHUB_TOKEN", ""),
    ("GIT_CONFIG_COUNT", "0"),
))
UNIT: Final = Key("9f" * 32)
FOUND: Final = Finding(
    path=repo_path("billing.py"),
    span=Span(start=Position(line=3, column=4), end=Position(line=3, column=9)),
    rule="no-print",
    message="print is a side effect",
)
FAILED: Final = Observed(
    outcome=Failed(
        first=FOUND,
        rest=FrozenList((
            Finding(
                path=repo_path("rates.json"),
                span=None,
                rule="schema",
                message="rates is not an object",
            ),
        )),
    ),
    commit=holds.Commit("c1"),
)
PASSED: Final = Observed(outcome=Passed(), commit=holds.Commit("c2"))


@final
class Clones:
    def __init__(
        self,
        *,
        remote: Repository,
        ours: Repository,
        theirs: Repository,
    ) -> None:
        self.remote = remote
        self.ours = ours
        self.theirs = theirs


@pytest.fixture
def clones(tmp_path: Path) -> Clones:
    remote = tmp_path / "remote.git"
    _ = init_repository(remote, bare=True)

    def cloned(name: str) -> Repository:
        found = init_repository(tmp_path / name)
        _ = found.remotes.create("origin", str(remote))
        return found

    return Clones(
        remote=Repository(remote), ours=cloned("ours"), theirs=cloned("theirs")
    )


def _about(repository: Repository, text: str) -> Digest:
    return Digest(str(repository.create_blob(text.encode())))


def _runs(repository: Repository) -> Log[int]:
    return Log(repository=repository, ref=RUNS_REF, wire=NUMBERS)


def _tip(repository: Repository) -> Oid | None:
    found = repository.references.get(RUNS_REF)
    return found.peel(Commit).id if found is not None else None


TEST_FILE: Final = "tests/test_billing.py"


def _case(test: str, *, case: str | None, body: str) -> CaseRecording:
    return CaseRecording(
        test=symbol(f"{TEST_FILE}::{test}"),
        case=case,
        body=Digest(body),
        symbols=FrozenOrderedSet(symbols("billing.py::total")),
        opened=FrozenOrderedSet((repo_path("rates.json"),)),
    )


CENTS: Final = _case("test_total", case="cents", body="2b")
PLAIN: Final = _case("test_amount", case=None, body="3c")
NOTED_RECORDING: Final = Recording(
    test=repo_path(TEST_FILE),
    content=Digest("1a"),
    commit=holds.Commit("abc"),
    module=module_ran(
        TEST_FILE, ran=symbols("billing.py::<toplevel>"), body=Digest("4d")
    ),
    cases=FrozenList((CENTS, PLAIN)),
)


def _history(repository: Repository) -> int:
    tip = _tip(repository)
    return sum(1 for _ in repository.walk(tip)) if tip is not None else 0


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
    store.put(FrozenList((NOTED_RECORDING,)))
    store.put(FrozenList((other, NOTED_RECORDING)))
    assert _history(clones.ours) == 1
    modules = Log(repository=clones.ours, ref=RUNS_REF, wire=MODULE)
    assert modules.get(about_run(module_name(NOTED_RECORDING.module)))
    assert modules.get(about_run(module_name(other.module)))


def test_writing_the_same_recording_twice_adds_nothing(clones: Clones) -> None:
    store = RecordingNotes(repository=clones.ours, clock=FakeClock(now=1))
    store.put(FrozenList((NOTED_RECORDING,)))
    tip = _tip(clones.ours)
    later = RecordingNotes(repository=clones.ours, clock=FakeClock(now=10))
    later.put((NOTED_RECORDING,))
    assert _tip(clones.ours) == tip


def test_sibling_cases_share_one_closure_and_one_set_of_paths(
    clones: Clones,
) -> None:
    RecordingNotes(repository=clones.ours).put((NOTED_RECORDING,))
    cases = Log(repository=clones.ours, ref=RUNS_REF, wire=CASE)
    (first,), (second,) = (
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
    (part,) = raised(CLOSURE.parse(closure.message)).files
    files = Log(repository=clones.ours, ref=RUNS_REF, wire=RUN_FILE)
    (file,) = files.get(part)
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
    (first,) = cases.get(about_run(next(iter(case_names(NOTED_RECORDING)))))
    modules = Log(repository=clones.ours, ref=RUNS_REF, wire=MODULE)
    (module,) = modules.get(about_run(module_name(NOTED_RECORDING.module)))
    assert module.path == NOTED_RECORDING.test
    assert module.closure != first.closure
    assert module.opened != first.opened


SHOP: Final = symbols("shop.py::price", "shop.py::fee", "b.py::rate")
DATA: Final = (repo_path("z.csv"), repo_path("a.csv"))
SHOP_CASE: Final = replace(
    CENTS, symbols=FrozenOrderedSet(SHOP), opened=FrozenOrderedSet(DATA)
)
SHOP_RECORDING: Final = replace(NOTED_RECORDING, cases=FrozenList((SHOP_CASE,)))


def test_run_notes_ignore_traversal_order(
    clones: Clones,
) -> None:
    reordered = replace(
        SHOP_CASE,
        symbols=FrozenOrderedSet(reversed(SHOP)),
        opened=FrozenOrderedSet(reversed(DATA)),
    )
    second = replace(SHOP_RECORDING, cases=FrozenList((reordered,)))
    store = RecordingNotes(repository=clones.ours)
    store.put((SHOP_RECORDING,))
    tip = _tip(clones.ours)
    store.put((second,))
    assert _tip(clones.ours) == tip


def test_sync_shares_the_closure_but_keeps_distinct_opened_paths(
    clones: Clones,
) -> None:
    RecordingNotes(repository=clones.ours).put((SHOP_RECORDING,))
    other = replace(SHOP_CASE, opened=CENTS.opened)
    RecordingNotes(repository=clones.theirs).put((
        replace(SHOP_RECORDING, cases=FrozenList((other,))),
    ))
    for repository in (clones.ours, clones.theirs):
        assert sync(
            repository,
            kinds=RUN_NOTES,
            remote="origin",
            environment=LOCAL_ENVIRONMENT,
        ) == Synced(kinds=RUN_NOTES)
    cases = Log(repository=clones.remote, ref=RUNS_REF, wire=CASE)
    (name,) = case_names(SHOP_RECORDING)
    old, new = cases.get(about_run(name))
    assert old.closure == new.closure
    assert old.opened != new.opened
    _shared_files(clones.remote, closure_id=old.closure)


def _shared_files(repository: Repository, *, closure_id: Digest) -> None:
    closures = Log(repository=repository, ref=RUNS_REF, wire=CLOSURE)
    (closure,) = closures.get(closure_id)
    files = Log(repository=repository, ref=RUNS_REF, wire=RUN_FILE)
    (before,), (after,) = (files.get(part) for part in closure.files)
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
    module = replace(NOTED_RECORDING.module, body=body_of(toplevel))
    ran = replace(CENTS, body=body_of(entry(defined, CENTS.test)))
    return replace(NOTED_RECORDING, module=module, cases=FrozenList((ran,)))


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
    return prune_runs(remote, before=CUTOFF)


def _case_id(recording: Recording) -> Digest:
    (name,) = case_names(recording)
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
    (kept,) = cases.get(_case_id(live))
    closures = Log(repository=clones.remote, ref=RUNS_REF, wire=CLOSURE)
    (closure,) = closures.get(kept.closure)
    (part,) = closure.files
    assert Log(repository=clones.remote, ref=RUNS_REF, wire=RUN_FILE).get(part)
    assert _history(clones.remote) == 1


def test_pruning_drops_unreachable_runs_and_their_unshared_data(
    clones: Clones,
) -> None:
    _revision(clones.remote, ORIGINAL)
    _ = _old_run(clones.ours, ORIGINAL)
    _revision(clones.remote, b"start()\n")
    assert isinstance(_prune(clones.ours), Synced)
    assert not _notes_tree(clones.remote)
    assert _tip(clones.ours) == _tip(clones.remote)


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
    other = _about(clones.ours, "opaque")
    _runs(clones.ours).add(FrozenOrderedDict(((other, 7),)))
    assert isinstance(_prune(clones.ours), Synced)
    cases = Log(repository=clones.remote, ref=RUNS_REF, wire=CASE)
    assert cases.get(_case_id(recent))
    assert cases.get(_case_id(young))
    assert _runs(clones.remote).get(other) == (7,)


def test_pruning_refuses_missing_branches_and_nonpositive_windows(
    clones: Clones,
) -> None:
    _ = _old_run(clones.ours, ORIGINAL)
    tip = _tip(clones.ours)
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
    assert _tip(clones.ours) == tip
    assert _tip(clones.remote) is None


def test_pruning_rechecks_age_after_another_writer_publishes(
    clones: Clones,
) -> None:
    _revision(clones.remote, b"")
    expired = _old_run(clones.ours, MOVED)
    young = _from_source(CHANGED)
    RecordingNotes(repository=clones.theirs, clock=FakeClock(now=CUTOFF)).put((
        young,
    ))

    def concurrent(
        remote: SnapshotRemote,
        *,
        at: OrderedMapping[str, Oid],
        updates: OrderedMapping[str, Oid | None],
    ) -> bool:
        if _tip(clones.remote) is None:
            assert sync(
                clones.theirs,
                kinds=RUN_NOTES,
                remote="origin",
                environment=LOCAL_ENVIRONMENT,
            ) == Synced(kinds=RUN_NOTES)
        return remote.apply_ref_updates(at=at, updates=updates)

    remote = SnapshotRemote(
        repository=clones.ours,
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
        replacing=concurrent,
    )
    assert prune_runs(remote, before=CUTOFF) == Synced(kinds=RUN_NOTES)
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
    (retained,) = cases.get(_case_id(original))
    assert retained.noted_at == CUTOFF


def test_a_log_keeps_every_value_added(clones: Clones) -> None:
    about = _about(clones.ours, "a")
    log = _runs(clones.ours)
    assert log.get(about) == FrozenList[int]()
    log.add(FrozenOrderedDict(((about, 1),)))
    log.add(FrozenOrderedDict(((about, 2),)))
    assert log.get(about) == FrozenList((1, 2))


def _notes_tree(repository: Repository) -> Tree:
    reference = repository.references.get(RUNS_REF)
    assert reference is not None
    return reference.peel(Tree)


def test_two_clones_that_sync_end_with_the_same_notes(clones: Clones) -> None:
    shared = _about(clones.ours, "shared")
    ours = _about(clones.ours, "ours")
    _runs(clones.ours).add(FrozenOrderedDict(((shared, 4), (ours, 1))))
    _runs(clones.theirs).add(FrozenOrderedDict(((shared, 5),)))
    for repository in (clones.ours, clones.theirs, clones.ours):
        assert sync(
            repository,
            kinds=RUN_NOTES,
            remote="origin",
            environment=LOCAL_ENVIRONMENT,
        ) == Synced(kinds=RUN_NOTES)
    assert _tip(clones.ours) == _tip(clones.theirs) == _tip(clones.remote)
    assert _runs(clones.theirs).get(ours) == (1,)
    assert _runs(clones.theirs).get(shared) == (4, 5)
    assert all(isinstance(entry, Tree) for entry in _notes_tree(clones.remote))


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


def test_the_notes_sync_command_shares_the_recordings(clones: Clones) -> None:
    RecordingNotes(repository=clones.ours).put(FrozenList((NOTED_RECORDING,)))
    assert (
        main(
            ("--repo", clones.ours.workdir, "notes", "sync"),
            environment=LOCAL_ENVIRONMENT,
            open_application=FakeOpener(application=None),
        )
        == OK
    )
    assert _tip(clones.remote) == _tip(clones.ours)
    assert (
        main(
            ("--repo", clones.ours.workdir, "notes", "sync", "nowhere"),
            environment=LOCAL_ENVIRONMENT,
            open_application=FakeOpener(application=None),
        )
        == REFUSED
    )


def test_sync_keeps_all_run_lines_in_one_parentless_commit(
    clones: Clones,
) -> None:
    log = _runs(clones.ours)
    for value in range(THREE):
        log.add(FrozenOrderedDict(((_about(clones.ours, "a"), value),)))
    _ = sync(
        clones.ours,
        kinds=RUN_NOTES,
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
    )
    assert _history(clones.remote) == 1
    for later in range(THREE):
        log.add(FrozenOrderedDict(((_about(clones.ours, "b"), later),)))
    _ = sync(
        clones.ours,
        kinds=RUN_NOTES,
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
    )
    assert _history(clones.remote) == 1
    assert log.get(_about(clones.ours, "b")) == FrozenList(range(THREE))
    assert _runs(clones.remote).get(_about(clones.ours, "a")) == FrozenList(
        range(THREE)
    )


def test_sync_reuses_the_published_snapshot_for_identical_run_lines(
    clones: Clones,
) -> None:
    log = _runs(clones.ours)
    log.add(FrozenOrderedDict(((_about(clones.ours, "a"), 1),)))
    assert sync(
        clones.ours,
        kinds=RUN_NOTES,
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
    ) == Synced(kinds=RUN_NOTES)
    published = _tip(clones.remote)
    assert published is not None
    original = clones.ours.get(published)
    assert isinstance(original, Commit)
    detached = clones.ours.create_commit(
        None,
        WRITER,
        WRITER,
        "Same run lines, different snapshot",
        original.tree_id,
        [],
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
    assert _tip(clones.ours) == _tip(clones.remote) == published


def test_runs_snapshot_retries_after_a_concurrent_publication(
    clones: Clones,
) -> None:
    shared = _about(clones.ours, "test")
    _runs(clones.ours).add(FrozenOrderedDict(((shared, 1),)))
    _runs(clones.theirs).add(FrozenOrderedDict(((shared, TWO),)))

    def publish_concurrent_runs(
        remote: SnapshotRemote,
        *,
        at: OrderedMapping[str, Oid],
        updates: OrderedMapping[str, Oid | None],
    ) -> bool:
        if remote.repository.path == clones.ours.path and not at:
            assert sync(
                clones.theirs,
                kinds=RUN_NOTES,
                remote="origin",
                environment=LOCAL_ENVIRONMENT,
            ) == Synced(kinds=RUN_NOTES)
        return remote.apply_ref_updates(at=at, updates=updates)

    assert sync(
        clones.ours,
        kinds=RUN_NOTES,
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
        replacing=publish_concurrent_runs,
    ) == Synced(kinds=RUN_NOTES)
    assert _runs(clones.remote).get(shared) == (1, TWO)
    assert _history(clones.remote) == 1


def test_fetch_keeps_local_notes_without_sending_them(clones: Clones) -> None:
    theirs = _about(clones.theirs, "theirs")
    ours = _about(clones.ours, "ours")
    _runs(clones.ours).add(FrozenOrderedDict(((ours, 1),)))

    def receive() -> None:
        assert fetched(
            clones.ours,
            kinds=RUN_NOTES,
            remote="origin",
            environment=LOCAL_ENVIRONMENT,
        ) == Synced(kinds=RUN_NOTES)

    receive()
    assert _tip(clones.remote) is None
    _runs(clones.theirs).add(FrozenOrderedDict(((theirs, TWO),)))
    assert sync(
        clones.theirs,
        kinds=RUN_NOTES,
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
    ) == Synced(kinds=RUN_NOTES)
    shared = _tip(clones.remote)
    receive()
    assert _tip(clones.remote) == shared
    assert _runs(clones.remote).get(ours) == ()
    assert _runs(clones.ours).get(ours) == (1,)
    assert _runs(clones.ours).get(theirs) == (TWO,)


def _outcome(repository: Repository) -> Noted | None:
    return Outcomes(repository=repository).noted((UNIT,)).get(UNIT)


@pytest.mark.parametrize("invalid", FrozenList((b"1\n", b"\xff\n")))
def test_unreadable_evidence_prevents_reuse_until_a_new_run(
    clones: Clones,
    invalid: bytes,
) -> None:
    repository = clones.ours
    outcomes = Outcomes(repository=repository)
    outcomes.put(FrozenOrderedDict(((UNIT, PASSED),)))
    current = repository.lookup_reference(LOCAL_OUTCOMES).peel(Commit)
    key = about_key(UNIT)
    (bucket,) = current.tree
    (note,) = bucket.peel(Tree)
    unreadable = repository.create_blob(note.peel(Blob).data + invalid)
    tree = notes_tree(repository, blobs=FrozenOrderedDict(((key, unreadable),)))
    damaged = repository.create_commit(
        None, WRITER, WRITER, "unreadable", tree, []
    )
    repository.lookup_reference(LOCAL_OUTCOMES).set_target(damaged)
    assert _outcome(repository) is None
    snapshot = materialize(repository, keys=(UNIT,), sources=(damaged,))
    assert not repository.revparse_single(str(snapshot)).peel(Tree)
    outcomes.put(FrozenOrderedDict(((UNIT, FAILED),)))
    assert _outcome(repository) == FAILED


def test_an_outcome_is_written_once_per_key(clones: Clones) -> None:
    outcomes = Outcomes(repository=clones.ours)
    outcomes.put(FrozenOrderedDict(((UNIT, FAILED),)))
    later = Observed(outcome=FAILED.outcome, commit=holds.Commit("c3"))
    outcomes.put(FrozenOrderedDict(((UNIT, later),)))
    assert _outcome(clones.ours) == FAILED


@pytest.mark.parametrize("other", FrozenList((FAILED, PASSED)))
def test_local_and_published_evidence_must_agree(
    clones: Clones,
    other: Observed,
) -> None:
    Outcomes(repository=clones.remote).put(FrozenOrderedDict(((UNIT, FAILED),)))
    tip = clones.remote.lookup_reference(LOCAL_OUTCOMES).peel(Commit).id
    _ = clones.remote.references.create(MAIN_REF, tip)
    later = replace(other, commit=holds.Commit("c9"))
    Outcomes(repository=clones.ours).put(FrozenOrderedDict(((UNIT, later),)))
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
        else NonDeterministic(observed=FrozenList((FAILED, later)))
    )
    assert _outcome(clones.ours) == expected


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
    assert _outcome(clones.ours) == FAILED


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
