from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from enum import Enum, auto
from functools import partial
from hashlib import sha1
from typing import Final, final
lazy from collections.abc import Iterable
lazy from pathlib import Path

import pytest
from pydantic import TypeAdapter
from pygit2 import (
    Commit,
    KeypairFromAgent,
    Oid,
    RemoteCallbacks,
    Repository,
    Signature,
    Tree,
    TreeBuilder,
    UserPass,
    init_repository,
)
from pygit2.enums import FileMode
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core import holds
from librarian.core.digests import Digest
from librarian.core.keys import Key
from librarian.core.observations import (
    Accumulate,
    Kind,
    Refused,
    Replace,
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
    ACCESS_USER,
    OBSERVED_WIRE,
    OUTCOMES,
    UNSIGNED_HTTPS,
    Connection,
    Log,
    Outcomes,
    RecordingNotes,
    Rejected,
    Single,
    credentials,
    fetched,
    prune_runs,
    pushed,
    sync,
    synced_through,
)
from librarian.shell.infrastructure.outcome_notes.snapshots import noted
from librarian.shell.infrastructure.outcome_notes.transport import (
    LEGACY_REF,
    MAIN_BACKUP,
    MAIN_REF,
    SnapshotPlan,
    SnapshotRemote,
    publish_main,
)
from librarian.shell.interfaces.cli import OK, REFUSED, main
from librarian.shell.outcome_request import Migration
from librarian.shell.run_notes import (
    CASE,
    CLOSURE,
    MODULE,
    OPENED,
    RUN_FILE,
    about_run,
)
from librarian.shell.wire import wire_observed
from tests.fakes import CallLog, FakeOpener, call
from tests.support import (
    FakeClock,
    entry,
    module_ran,
    repo_path,
    symbol,
    symbols,
)

WRITER: Final = Signature("t", "t@example.com")
LATEST: Final = Kind(name="latest", merge=Replace())
RUNS: Final = Kind(name="runs", merge=Accumulate())
NUMBERS: Final = TypeAdapter(int)
BOTH: Final = FrozenList((LATEST, RUNS))
TWO: Final = 2
THREE: Final = 3
LOCAL_ENVIRONMENT: Final = FrozenOrderedDict[str, str]((
    ("GH_TOKEN", ""),
    ("GITHUB_TOKEN", ""),
    ("GIT_CONFIG_COUNT", "0"),
))
FAKE_ACCESS: Final = "fake-access-for-tests"
HTTPS: Final = "https://github.com/example/notes.git"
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
        self, *, remote: Repository, ours: Repository, theirs: Repository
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


def _latest(repository: Repository) -> Single[int]:
    return Single(repository=repository, kind=LATEST, wire=NUMBERS)


def _runs(repository: Repository) -> Log[int]:
    return Log(repository=repository, kind=RUNS, wire=NUMBERS)


def _tip(repository: Repository, kind: Kind) -> Oid | None:
    found = repository.references.get(f"refs/notes/librarian-{kind.name}")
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
    tip = _tip(repository, RUNS)
    return sum(1 for _ in repository.walk(tip)) if tip is not None else 0


def test_a_session_notes_all_its_recordings_in_one_notes_commit(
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
    assert _history(clones.ours) == TWO


def test_writing_the_same_recording_twice_adds_nothing(clones: Clones) -> None:
    store = RecordingNotes(repository=clones.ours, clock=FakeClock(now=1))
    store.put(FrozenList((NOTED_RECORDING,)))
    tip = _tip(clones.ours, RUNS)
    later = RecordingNotes(repository=clones.ours, clock=FakeClock(now=10))
    later.put((NOTED_RECORDING,))
    assert _tip(clones.ours, RUNS) == tip


def test_sibling_cases_share_one_closure_and_one_set_of_paths(
    clones: Clones,
) -> None:
    RecordingNotes(repository=clones.ours).put((NOTED_RECORDING,))
    cases = Log(repository=clones.ours, kind=RUNS, wire=CASE)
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
    (part,) = CLOSURE.validate_json(closure.message).files
    files = Log(repository=clones.ours, kind=RUNS, wire=RUN_FILE)
    (file,) = files.get(part)
    assert file.path == repo_path("billing.py")
    assert file.names == ("total",)
    opened = clones.ours.lookup_note(first.opened, "refs/notes/librarian-runs")
    assert str(opened.id) == first.opened
    assert OPENED.validate_json(opened.message).paths == (
        repo_path("rates.json"),
    )


def test_module_run_names_its_own_closure_and_opened_paths(
    clones: Clones,
) -> None:
    RecordingNotes(repository=clones.ours).put((NOTED_RECORDING,))
    cases = Log(repository=clones.ours, kind=RUNS, wire=CASE)
    (first,) = cases.get(about_run(next(iter(case_names(NOTED_RECORDING)))))
    modules = Log(repository=clones.ours, kind=RUNS, wire=MODULE)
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
    tip = _tip(clones.ours, RUNS)
    store.put((second,))
    assert _tip(clones.ours, RUNS) == tip


def test_sync_shares_the_closure_but_keeps_distinct_opened_paths(
    clones: Clones,
) -> None:
    RecordingNotes(repository=clones.ours).put((SHOP_RECORDING,))
    other = replace(SHOP_CASE, opened=CENTS.opened)
    RecordingNotes(repository=clones.theirs).put((
        replace(SHOP_RECORDING, cases=FrozenList((other,))),
    ))
    kinds = FrozenList((RUNS,))
    for repository in (clones.ours, clones.theirs):
        assert sync(
            repository,
            kinds=kinds,
            remote="origin",
            environment=LOCAL_ENVIRONMENT,
        ) == Synced(kinds=kinds)
    cases = Log(repository=clones.remote, kind=RUNS, wire=CASE)
    (name,) = case_names(SHOP_RECORDING)
    old, new = cases.get(about_run(name))
    assert old.closure == new.closure
    assert old.opened != new.opened
    _shared_files(clones.remote, closure_id=old.closure)


def _shared_files(repository: Repository, *, closure_id: Digest) -> None:
    closures = Log(repository=repository, kind=RUNS, wire=CLOSURE)
    (closure,) = closures.get(closure_id)
    files = Log(repository=repository, kind=RUNS, wire=RUN_FILE)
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
    cases = Log(repository=clones.remote, kind=RUNS, wire=CASE)
    assert cases.get(_case_id(expired)) == ()
    assert cases.get(_case_id(local))
    (kept,) = cases.get(_case_id(live))
    closures = Log(repository=clones.remote, kind=RUNS, wire=CLOSURE)
    (closure,) = closures.get(kept.closure)
    (part,) = closure.files
    assert Log(repository=clones.remote, kind=RUNS, wire=RUN_FILE).get(part)
    assert _history(clones.remote) == 1


def test_pruning_drops_unreachable_runs_and_their_unshared_data(
    clones: Clones,
) -> None:
    _revision(clones.remote, ORIGINAL)
    _ = _old_run(clones.ours, ORIGINAL)
    _revision(clones.remote, b"start()\n")
    assert isinstance(_prune(clones.ours), Synced)
    assert not _notes_tree(clones.remote, kind=RUNS)
    assert _tip(clones.ours, RUNS) == _tip(clones.remote, RUNS)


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
    cases = Log(repository=clones.remote, kind=RUNS, wire=CASE)
    assert cases.get(_case_id(recent))
    assert cases.get(_case_id(young))
    assert _runs(clones.remote).get(other) == (7,)


def test_pruning_refuses_missing_branches_and_nonpositive_windows(
    clones: Clones,
) -> None:
    _ = _old_run(clones.ours, ORIGINAL)
    tip = _tip(clones.ours, RUNS)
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
    assert _tip(clones.ours, RUNS) == tip
    assert _tip(clones.remote, RUNS) is None


def test_pruning_rechecks_age_after_another_writer_publishes(
    clones: Clones,
) -> None:
    _revision(clones.remote, b"")
    expired = _old_run(clones.ours, MOVED)
    young = _from_source(CHANGED)
    RecordingNotes(repository=clones.theirs, clock=FakeClock(now=CUTOFF)).put((
        young,
    ))
    kinds = FrozenList((RUNS,))

    def concurrent(
        remote: SnapshotRemote,
        *,
        at: OrderedMapping[str, Oid],
        updates: OrderedMapping[str, Oid | None],
    ) -> bool:
        if _tip(clones.remote, RUNS) is None:
            assert sync(
                clones.theirs,
                kinds=kinds,
                remote="origin",
                environment=LOCAL_ENVIRONMENT,
            ) == Synced(kinds=kinds)
        return remote.apply_ref_updates(at=at, updates=updates)

    remote = SnapshotRemote(
        repository=clones.ours,
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
        replacing=concurrent,
    )
    assert prune_runs(remote, before=CUTOFF) == Synced(kinds=kinds)
    cases = Log(repository=clones.remote, kind=RUNS, wire=CASE)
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
    cases = Log(repository=clones.remote, kind=RUNS, wire=CASE)
    (retained,) = cases.get(_case_id(original))
    assert retained.noted_at == CUTOFF


def test_a_single_keeps_the_last_value_put(clones: Clones) -> None:
    about = _about(clones.ours, "a")
    store = _latest(clones.ours)
    assert store.get(about) is None
    store.put(about, value=1)
    store.put(about, value=2)
    assert store.get(about) == TWO


def test_a_log_keeps_every_value_added(clones: Clones) -> None:
    about = _about(clones.ours, "a")
    log = _runs(clones.ours)
    assert log.get(about) == FrozenList[int]()
    log.add(FrozenOrderedDict(((about, 1),)))
    log.add(FrozenOrderedDict(((about, 2),)))
    assert log.get(about) == FrozenList((1, 2))


def _notes_tree(repository: Repository, *, kind: Kind) -> Tree:
    reference = repository.references.get(f"refs/notes/librarian-{kind.name}")
    assert reference is not None
    return reference.peel(Tree)


def test_new_notes_live_under_digest_prefixes(clones: Clones) -> None:
    about = _about(clones.ours, "first")
    _latest(clones.ours).put(about, value=1)
    tree = _notes_tree(clones.ours, kind=LATEST)
    assert FrozenList(entry.name for entry in tree) == (about[:2],)
    assert _latest(clones.ours).get(about) == 1


def test_two_clones_that_sync_end_with_the_same_notes(clones: Clones) -> None:
    shared = _about(clones.ours, "shared")
    ours = _about(clones.ours, "ours")
    _latest(clones.ours).put(shared, value=1)
    _latest(clones.theirs).put(shared, value=2)
    _latest(clones.ours).put(ours, value=3)
    _runs(clones.ours).add(FrozenOrderedDict(((shared, 4),)))
    _runs(clones.theirs).add(FrozenOrderedDict(((shared, 5),)))
    for repository in (clones.ours, clones.theirs, clones.ours):
        assert sync(
            repository,
            kinds=BOTH,
            remote="origin",
            environment=LOCAL_ENVIRONMENT,
        ) == Synced(kinds=BOTH)
    for kind in BOTH:
        assert _tip(clones.ours, kind) == _tip(clones.theirs, kind)
        assert _tip(clones.ours, kind) == _tip(clones.remote, kind)
    assert _latest(clones.ours).get(shared) == _latest(clones.theirs).get(
        shared
    )
    assert _latest(clones.theirs).get(ours) == THREE
    assert _runs(clones.theirs).get(shared) == FrozenList((4, 5))
    notes = _notes_tree(clones.remote, kind=RUNS)
    assert all(isinstance(entry, Tree) for entry in notes)


def test_a_push_the_moved_remote_rejects_is_retried(clones: Clones) -> None:
    kinds = FrozenList((LATEST,))
    ours = _about(clones.ours, "ours")
    theirs = _about(clones.theirs, "theirs")
    _latest(clones.ours).put(ours, value=1)
    _latest(clones.theirs).put(theirs, value=2)
    log = CallLog()

    def moving(
        connection: Connection, *, ref: str, tip: Oid
    ) -> Rejected | None:
        if _tip(clones.remote, LATEST) is None:
            assert sync(
                clones.theirs,
                kinds=kinds,
                remote="origin",
                environment=LOCAL_ENVIRONMENT,
            ) == Synced(kinds=kinds)
        found = pushed(connection, ref=ref, tip=tip)
        log.add("pushed", "rejected" if found is not None else "accepted")
        return found

    assert synced_through(
        clones.ours,
        kinds=kinds,
        connection=Connection(
            repository=clones.ours, remote="origin", callbacks=RemoteCallbacks()
        ),
        push=moving,
    ) == Synced(kinds=kinds)
    assert log.calls == FrozenList((
        call("pushed", "rejected"),
        call("pushed", "accepted"),
    ))
    assert _latest(clones.remote).get(ours) == 1
    assert _latest(clones.remote).get(theirs) == TWO


def test_an_unreachable_remote_is_refused(
    clones: Clones, tmp_path: Path
) -> None:
    _latest(clones.ours).put(_about(clones.ours, "a"), value=1)
    found = sync(
        clones.ours,
        kinds=BOTH,
        remote=str(tmp_path / "missing"),
        environment=LOCAL_ENVIRONMENT,
    )
    assert isinstance(found, Refused)
    assert found.kind == LATEST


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
    assert _tip(clones.remote, RUNS) == _tip(clones.ours, RUNS)
    assert (
        main(
            ("--repo", clones.ours.workdir, "notes", "sync", "nowhere"),
            environment=LOCAL_ENVIRONMENT,
            open_application=FakeOpener(application=None),
        )
        == REFUSED
    )


def test_a_first_sync_pushes_to_a_remote_without_notes(clones: Clones) -> None:
    _latest(clones.ours).put(_about(clones.ours, "first"), value=1)
    assert _tip(clones.remote, LATEST) is None
    kinds = FrozenList((LATEST,))
    assert sync(
        clones.ours, kinds=kinds, remote="origin", environment=LOCAL_ENVIRONMENT
    ) == Synced(kinds=kinds)
    assert _tip(clones.remote, LATEST) == _tip(clones.ours, LATEST)


def _pushed_commits(repository: Repository) -> int:
    return sum(1 for _ in repository.walk(_tip(repository, RUNS)))


def test_sync_keeps_all_run_lines_in_one_parentless_commit(
    clones: Clones,
) -> None:
    log = _runs(clones.ours)
    kinds = FrozenList((RUNS,))
    for value in range(THREE):
        log.add(FrozenOrderedDict(((_about(clones.ours, "a"), value),)))
    _ = sync(
        clones.ours, kinds=kinds, remote="origin", environment=LOCAL_ENVIRONMENT
    )
    assert _pushed_commits(clones.remote) == 1
    for later in range(THREE):
        log.add(FrozenOrderedDict(((_about(clones.ours, "b"), later),)))
    _ = sync(
        clones.ours, kinds=kinds, remote="origin", environment=LOCAL_ENVIRONMENT
    )
    assert _pushed_commits(clones.remote) == 1
    assert log.get(_about(clones.ours, "b")) == FrozenList(range(THREE))
    assert _runs(clones.remote).get(_about(clones.ours, "a")) == FrozenList(
        range(THREE)
    )


def test_sync_reuses_the_published_snapshot_for_identical_run_lines(
    clones: Clones,
) -> None:
    kinds = FrozenList((RUNS,))
    log = _runs(clones.ours)
    log.add(FrozenOrderedDict(((_about(clones.ours, "a"), 1),)))
    assert sync(
        clones.ours, kinds=kinds, remote="origin", environment=LOCAL_ENVIRONMENT
    ) == Synced(kinds=kinds)
    published = _tip(clones.remote, RUNS)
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
        clones.ours, kinds=kinds, remote="origin", environment=LOCAL_ENVIRONMENT
    ) == Synced(kinds=kinds)
    assert _tip(clones.ours, RUNS) == _tip(clones.remote, RUNS) == published


def test_runs_snapshot_retries_after_a_concurrent_publication(
    clones: Clones,
) -> None:
    kinds = FrozenList((RUNS,))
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
                kinds=kinds,
                remote="origin",
                environment=LOCAL_ENVIRONMENT,
            ) == Synced(kinds=kinds)
        return remote.apply_ref_updates(at=at, updates=updates)

    assert sync(
        clones.ours,
        kinds=kinds,
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
        snapshot_remote_factory=partial(
            SnapshotRemote, replacing=publish_concurrent_runs
        ),
    ) == Synced(kinds=kinds)
    assert _runs(clones.remote).get(shared) == (1, TWO)
    assert _pushed_commits(clones.remote) == 1


def test_https_without_a_token_is_refused(clones: Clones) -> None:
    _latest(clones.ours).put(_about(clones.ours, "a"), value=1)
    assert sync(
        clones.ours, kinds=BOTH, remote=HTTPS, environment=LOCAL_ENVIRONMENT
    ) == Refused(kind=LATEST, reason=UNSIGNED_HTTPS)


@pytest.mark.parametrize("name", FrozenList(("GH_TOKEN", "GITHUB_TOKEN")))
def test_https_with_a_token_signs_in_as_an_access_token(
    clones: Clones, name: str
) -> None:
    found = credentials(
        clones.ours.remotes.create_anonymous(HTTPS),
        environment=FrozenOrderedDict[str, str](((name, FAKE_ACCESS),)),
    )
    assert isinstance(found, RemoteCallbacks)
    assert isinstance(found.credentials, UserPass)
    assert found.credentials.credential_tuple == (ACCESS_USER, FAKE_ACCESS)


@pytest.mark.parametrize(
    ("url", "user"),
    FrozenList((
        ("git@github.com:example/notes.git", "git"),
        ("ssh://deploy@example.com/notes.git", "deploy"),
        ("ssh://example.com/notes.git", "git"),
    )),
)
def test_ssh_uses_the_agent(clones: Clones, url: str, user: str) -> None:
    found = credentials(
        clones.ours.remotes.create_anonymous(url),
        environment=FrozenOrderedDict[str, str]((("GH_TOKEN", FAKE_ACCESS),)),
    )
    assert isinstance(found, RemoteCallbacks)
    assert isinstance(found.credentials, KeypairFromAgent)
    named, _, _, _ = found.credentials.credential_tuple
    assert named == user


def test_a_fetch_takes_synced_notes_and_leaves_the_remote(
    clones: Clones,
) -> None:
    theirs = _about(clones.theirs, "theirs")
    ours = _about(clones.ours, "ours")
    _latest(clones.theirs).put(theirs, value=1)
    _latest(clones.ours).put(ours, value=2)
    _runs(clones.theirs).add(FrozenOrderedDict(((theirs, 3),)))
    assert sync(
        clones.theirs,
        kinds=BOTH,
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
    ) == Synced(kinds=BOTH)
    shared = FrozenList(_tip(clones.remote, kind) for kind in BOTH)
    assert fetched(
        clones.ours, kinds=BOTH, remote="origin", environment=LOCAL_ENVIRONMENT
    ) == Synced(kinds=BOTH)
    assert FrozenList(_tip(clones.remote, kind) for kind in BOTH) == shared
    assert _latest(clones.ours).get(theirs) == 1
    assert _latest(clones.ours).get(ours) == TWO
    assert _runs(clones.ours).get(theirs) == FrozenList((3,))
    assert (
        clones.ours.references.get("refs/notes/librarian-latest-incoming")
        is None
    )


def test_a_fetch_from_a_remote_without_notes_changes_nothing(
    clones: Clones,
) -> None:
    _latest(clones.ours).put(_about(clones.ours, "a"), value=1)
    before = _tip(clones.ours, LATEST)
    assert fetched(
        clones.ours, kinds=BOTH, remote="origin", environment=LOCAL_ENVIRONMENT
    ) == Synced(kinds=BOTH)
    assert _tip(clones.ours, LATEST) == before
    assert _tip(clones.ours, RUNS) is None
    assert _tip(clones.remote, LATEST) is None


def test_a_fetch_over_https_without_a_token_is_refused(clones: Clones) -> None:
    assert fetched(
        clones.ours, kinds=BOTH, remote=HTTPS, environment=LOCAL_ENVIRONMENT
    ) == Refused(kind=LATEST, reason=UNSIGNED_HTTPS)


def _synced(repository: Repository) -> None:
    kinds = FrozenList((OUTCOMES,))
    assert sync(
        repository, kinds=kinds, remote="origin", environment=LOCAL_ENVIRONMENT
    ) == Synced(kinds=kinds)


def _outcome(repository: Repository) -> Noted | None:
    return Outcomes(repository=repository).noted((UNIT,)).get(UNIT)


def test_an_outcome_put_on_one_clone_reads_back_on_a_fresh_clone(
    clones: Clones,
) -> None:
    assert _outcome(clones.theirs) is None
    Outcomes(repository=clones.ours).put(FrozenOrderedDict(((UNIT, FAILED),)))
    _synced(clones.ours)
    _synced(clones.theirs)
    assert _outcome(clones.theirs) == FAILED


def test_old_style_outcome_sync_fetches_after_legacy_history_is_compacted(
    clones: Clones,
) -> None:
    Outcomes(repository=clones.ours).put(FrozenOrderedDict(((UNIT, FAILED),)))
    _old_outcome_sync(clones.ours)
    _old_outcome_sync(clones.theirs)
    before = clones.theirs.lookup_reference(LEGACY_REF).target
    Outcomes(repository=clones.ours).put(FrozenOrderedDict(((UNIT, PASSED),)))
    _old_outcome_sync(clones.ours)
    assert (
        len(clones.remote.lookup_reference(LEGACY_REF).peel(Commit).parent_ids)
        == 1
    )

    _synced(clones.ours)
    assert (
        not clones.remote.lookup_reference(LEGACY_REF).peel(Commit).parent_ids
    )
    _ = clones.theirs.references.create(f"{LEGACY_REF}-incoming", before)
    _old_outcome_sync(clones.theirs)
    assert _outcome(clones.theirs) == NonDeterministic(
        observed=FrozenList((FAILED, PASSED))
    )


def _old_outcome_sync(repository: Repository) -> None:
    kinds = FrozenList((OUTCOMES,))
    assert synced_through(
        repository,
        kinds=kinds,
        connection=Connection(
            repository=repository, remote="origin", callbacks=RemoteCallbacks()
        ),
        push=pushed,
    ) == Synced(kinds=kinds)


class LegacyRef(Enum):
    PRESENT = auto()
    MISSING = auto()


@pytest.mark.parametrize("legacy", [LegacyRef.PRESENT, LegacyRef.MISSING])
def test_legacy_writer_cannot_recreate_the_ref_during_retirement(
    clones: Clones, *, legacy: LegacyRef
) -> None:
    if legacy is LegacyRef.PRESENT:
        Outcomes(repository=clones.ours).put(
            FrozenOrderedDict(((UNIT, FAILED),))
        )
        _synced(clones.ours)
    Outcomes(repository=clones.ours).put(FrozenOrderedDict(((UNIT, PASSED),)))
    target = clones.theirs.create_commit(
        None, WRITER, WRITER, "main", clones.theirs.TreeBuilder().write(), []
    )

    def current_target() -> Oid:
        return target

    def retire_before_write(
        remote: SnapshotRemote,
        *,
        at: OrderedMapping[str, Oid],
        updates: OrderedMapping[str, Oid | None],
    ) -> bool:
        if remote.repository.path == clones.ours.path and LEGACY_REF in updates:
            assert publish_main(
                SnapshotRemote(
                    repository=clones.theirs,
                    remote="origin",
                    environment=LOCAL_ENVIRONMENT,
                ),
                plan=SnapshotPlan(
                    revision=target, keys=(UNIT,), observations=()
                ),
                migration=Migration.RETIRE_LEGACY,
                current=current_target,
            )
        return remote.apply_ref_updates(at=at, updates=updates)

    result = sync(
        clones.ours,
        kinds=(OUTCOMES,),
        remote="origin",
        environment=LOCAL_ENVIRONMENT,
        snapshot_remote_factory=partial(
            SnapshotRemote, replacing=retire_before_write
        ),
    )
    assert isinstance(result, Refused)
    assert "Legacy outcomes were retired" in result.reason
    assert clones.remote.references.get(LEGACY_REF) is None
    assert clones.remote.references.get(MAIN_REF) is not None


def test_retaining_migration_includes_a_concurrent_legacy_write(
    clones: Clones,
) -> None:
    Outcomes(repository=clones.ours).put(FrozenOrderedDict(((UNIT, FAILED),)))
    _synced(clones.ours)
    Outcomes(repository=clones.ours).put(FrozenOrderedDict(((UNIT, PASSED),)))

    def write_concurrent_legacy(
        remote: SnapshotRemote,
        *,
        at: OrderedMapping[str, Oid],
        updates: OrderedMapping[str, Oid | None],
    ) -> bool:
        if (
            remote.repository.path == clones.theirs.path
            and updates.get(MAIN_BACKUP) is not None
            and _outcome(clones.remote) == FAILED
        ):
            _synced(clones.ours)
        return remote.apply_ref_updates(at=at, updates=updates)

    target = clones.theirs.create_commit(
        None, WRITER, WRITER, "main", clones.theirs.TreeBuilder().write(), []
    )

    def current_target() -> Oid:
        return target

    assert publish_main(
        SnapshotRemote(
            repository=clones.theirs,
            replacing=write_concurrent_legacy,
            remote="origin",
            environment=LOCAL_ENVIRONMENT,
        ),
        plan=SnapshotPlan(revision=target, keys=(UNIT,), observations=()),
        migration=Migration.RETAIN_LEGACY,
        current=current_target,
    )
    main_tip = clones.remote.lookup_reference(MAIN_REF).peel(Commit).id
    assert noted(clones.remote, keys=(UNIT,), sources=(main_tip,)).get(
        UNIT
    ) == (NonDeterministic(observed=FrozenList((FAILED, PASSED))))


def test_an_outcome_is_written_once_per_key(clones: Clones) -> None:
    outcomes = Outcomes(repository=clones.ours)
    outcomes.put(FrozenOrderedDict(((UNIT, FAILED),)))
    later = Observed(outcome=FAILED.outcome, commit=holds.Commit("c3"))
    outcomes.put(FrozenOrderedDict(((UNIT, later),)))
    assert _outcome(clones.ours) == FAILED


def test_two_clones_with_different_outcomes_read_as_non_deterministic(
    clones: Clones,
) -> None:
    Outcomes(repository=clones.ours).put(FrozenOrderedDict(((UNIT, FAILED),)))
    Outcomes(repository=clones.theirs).put(FrozenOrderedDict(((UNIT, PASSED),)))
    for repository in (clones.ours, clones.theirs, clones.ours):
        _synced(repository)
    expected = NonDeterministic(observed=FrozenList((FAILED, PASSED)))
    assert _outcome(clones.ours) == expected
    assert _outcome(clones.theirs) == expected


def test_two_clones_with_the_same_outcome_agree_on_one_observation(
    clones: Clones,
) -> None:
    again = Observed(outcome=FAILED.outcome, commit=holds.Commit("c9"))
    Outcomes(repository=clones.ours).put(FrozenOrderedDict(((UNIT, FAILED),)))
    Outcomes(repository=clones.theirs).put(FrozenOrderedDict(((UNIT, again),)))
    for repository in (clones.ours, clones.theirs, clones.ours):
        _synced(repository)
    assert _outcome(clones.ours) == FAILED
    assert _outcome(clones.theirs) == FAILED


MANY_KEYS: Final = 50
UNWANTED: Final = 20
FANNED: Final = 2
SPLIT: Final = 2
OUTCOMES_REF: Final = "refs/notes/librarian-outcomes"


def _many(prefix: str, count: int) -> OrderedSequence[Key]:
    return FrozenList(Key(f"{prefix}{index:060}") for index in range(count))


def _note_name(key: Key) -> str:
    return sha1(key.encode(), usedforsecurity=False).hexdigest()


def _fanned_out(
    repository: Repository,
    *,
    root: TreeBuilder,
    names: OrderedSequence[str],
    blob: Oid,
) -> None:
    for head in FrozenOrderedSet(name[:SPLIT] for name in names):
        sub = repository.TreeBuilder()
        for name in names:
            if name[:SPLIT] == head:
                sub.insert(name[SPLIT:], blob, FileMode.BLOB)
        root.insert(head, sub.write(), FileMode.TREE)


def _noted_in_bulk(repository: Repository, keys: Iterable[Key]) -> None:
    blob = repository.create_blob(
        OBSERVED_WIRE.dump_json(wire_observed(PASSED)) + b"\n"
    )
    names = FrozenList(map(_note_name, keys))
    root = repository.TreeBuilder()
    for name in names[1::FANNED]:
        root.insert(name, blob, FileMode.BLOB)
    _fanned_out(
        repository, root=root, names=FrozenList(names[::FANNED]), blob=blob
    )
    _ = repository.create_commit(
        OUTCOMES_REF, WRITER, WRITER, "bulk", root.write(), list[Oid]()
    )


def test_sync_publishes_legacy_notes_under_prefixes(clones: Clones) -> None:
    keys = _many("a", MANY_KEYS)
    _noted_in_bulk(clones.ours, keys)
    kinds = FrozenList((OUTCOMES,))
    assert sync(
        clones.ours, kinds=kinds, remote="origin", environment=LOCAL_ENVIRONMENT
    ) == Synced(kinds=kinds)
    tree = _notes_tree(clones.remote, kind=OUTCOMES)
    assert all(isinstance(entry, Tree) for entry in tree)
    assert all(
        observed == PASSED
        for observed in Outcomes(repository=clones.remote).noted(keys).values()
    )


def test_the_outcomes_of_many_keys_read_back_in_one_pass(
    clones: Clones,
) -> None:
    wanted = _many("a", MANY_KEYS)
    _noted_in_bulk(clones.ours, FrozenList((*wanted, *_many("b", UNWANTED))))
    outcomes = Outcomes(repository=clones.ours)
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
    notes = _notes_tree(clones.ours, kind=OUTCOMES)
    assert all(isinstance(entry, Tree) for entry in notes)


def test_a_reader_observes_changes_to_the_outcomes_ref(clones: Clones) -> None:
    outcomes = Outcomes(repository=clones.ours)
    assert outcomes.noted((UNIT,)).get(UNIT) is None
    outcomes.put(FrozenOrderedDict(((UNIT, PASSED),)))
    assert outcomes.noted((UNIT,)).get(UNIT) == PASSED
    outcomes.put(FrozenOrderedDict(((UNIT, FAILED),)))
    assert isinstance(outcomes.noted((UNIT,)).get(UNIT), NonDeterministic)
    clones.ours.references.delete(OUTCOMES_REF)
    assert outcomes.noted((UNIT,)).get(UNIT) is None


def test_no_outcomes_noted_reads_every_key_as_none(clones: Clones) -> None:
    keys = FrozenList((UNIT,))
    assert Outcomes(repository=clones.ours).noted(keys) == FrozenOrderedDict((
        (UNIT, None),
    ))


OBSERVED_AT_ONCE: Final = 100


def _notes_commits(repository: Repository) -> int:
    match repository.references.get(OUTCOMES_REF):
        case None:
            return 0
        case found:
            return sum(1 for _ in repository.walk(found.peel(Commit).id))


def test_many_outcomes_observed_at_once_write_one_notes_commit(
    clones: Clones,
) -> None:
    outcomes = Outcomes(repository=clones.ours)
    same, changed = Key("f" * 64), Key("e" * 64)
    outcomes.put(FrozenOrderedDict(((same, PASSED), (changed, FAILED))))
    before = _notes_commits(clones.ours)
    again = Observed(outcome=Passed(), commit=holds.Commit("c9"))
    fresh = _many("a", OBSERVED_AT_ONCE - 2)
    observed = FrozenOrderedDict((
        *((key, PASSED) for key in fresh),
        (same, again),
        (changed, PASSED),
    ))
    outcomes.put(observed)
    assert _notes_commits(clones.ours) == before + 1
    found = outcomes.noted(observed)
    assert all(found.get(key) == PASSED for key in fresh)
    assert found.get(same) == PASSED
    assert found.get(changed) == NonDeterministic(
        observed=FrozenList((FAILED, PASSED))
    )


def test_outcomes_already_noted_write_no_notes_commit(clones: Clones) -> None:
    outcomes = Outcomes(repository=clones.ours)
    outcomes.put(FrozenOrderedDict(((UNIT, FAILED),)))
    before = _notes_commits(clones.ours)
    later = Observed(outcome=FAILED.outcome, commit=holds.Commit("c3"))
    outcomes.put(FrozenOrderedDict(((UNIT, later),)))
    assert _notes_commits(clones.ours) == before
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
