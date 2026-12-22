from typing import Final
lazy from collections.abc import Iterable
lazy from pathlib import Path

from pygit2 import Commit, Oid, Repository, Signature, init_repository
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.result import raised

from librarian.core import holds
from librarian.core.keys import Key
from librarian.core.observations import Refused, Synced
from librarian.core.outcomes import (
    Failed,
    Finding,
    NonDeterministic,
    Noted,
    Observed,
    Passed,
)
from librarian.core.tree import RepoPath
from librarian.shell.infrastructure.notes.snapshots import materialize
from librarian.shell.infrastructure.notes.store import (
    LOCAL_OUTCOMES,
    OUTCOMES,
    READ_REJECTIONS,
    RUNS,
    Outcomes,
    clear_published_staging,
    fetched,
    note_ref,
    outcomes_at,
    staged_tip,
    sync,
)
from librarian.shell.infrastructure.notes.transport import (
    MAIN_REF,
    pr_ref,
)
from librarian.shell.results import Results

FANOUT_PREFIX_LENGTH: Final = 2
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
            path=raised(RepoPath.from_text("check.py")),
            span=None,
            rule="check",
            message="failed",
        ),
        rest=FrozenList(),
    ),
    commit=holds.Commit("new"),
)


def test_snapshot_retains_applicable_observations(
    tmp_path: Path,
) -> None:
    repository = init_repository(tmp_path)
    outcomes = Outcomes(repository=repository)
    outcomes.put(
        FrozenOrderedDict(
            (key, PASSED) for key in (UNCHANGED, EDITED, REMOVED, CONFLICT)
        )
    )
    earlier = repository.lookup_reference(LOCAL_OUTCOMES).peel(Commit)
    outcomes.put(FrozenOrderedDict(((NEW, PASSED), (CONFLICT, FAILED))))
    observed = repository.lookup_reference(LOCAL_OUTCOMES).peel(Commit)
    same_tree = (UNCHANGED, CONFLICT, UNPROVEN)
    before = outcomes.noted(same_tree)

    tip = materialize(
        repository, keys=(*same_tree, NEW), sources=(earlier.id, observed.id)
    )
    snapshot = repository.revparse_single(str(tip)).peel(Commit)
    repository.lookup_reference(LOCAL_OUTCOMES).set_target(tip)

    assert not snapshot.parents
    assert all(
        len(entry.name or "") == FANOUT_PREFIX_LENGTH for entry in snapshot.tree
    )
    after = outcomes.noted((*same_tree, NEW, EDITED, REMOVED))
    assert after.get(UNCHANGED) == before.get(UNCHANGED) == PASSED
    assert after.get(NEW) == PASSED
    assert (
        after.get(EDITED) is after.get(REMOVED) is after.get(UNPROVEN) is None
    )
    _assert_same_conflict(before.get(CONFLICT), after.get(CONFLICT))


def _assert_same_conflict(before: Noted | None, after: Noted | None) -> None:
    assert isinstance(before, NonDeterministic)
    assert isinstance(after, NonDeterministic)
    assert FrozenOrderedSet(after.observed) == FrozenOrderedSet(before.observed)


def _revision(repository: Repository, *, parents: Iterable[Oid]) -> Oid:
    author = Signature("test", "test@example.com")
    return repository.create_commit(
        "HEAD",
        author,
        author,
        "tree",
        repository.TreeBuilder().write(),
        list[Oid](parents),
    )


def test_a_scope_cannot_stage_outcomes_before_the_first_commit(
    tmp_path: Path,
) -> None:
    repository = init_repository(tmp_path)
    outcomes = outcomes_at(
        repository,
        environment=FrozenOrderedDict[str, str]((
            ("LIBRARIAN_OUTCOME_SCOPE", "pr/27"),
        )),
    )

    outcomes.put(FrozenOrderedDict(((NEW, PASSED),)))

    assert outcomes.noted((NEW,)).get(NEW) is None
    assert LOCAL_OUTCOMES not in repository.references


def _published(remote: Repository, ref: str, *keys: Key) -> Oid:
    Outcomes(repository=remote).put(
        FrozenOrderedDict((key, PASSED) for key in keys)
    )
    tip = remote.lookup_reference(LOCAL_OUTCOMES).peel(Commit).id
    _ = remote.references.create(ref, tip)
    return tip


def test_worktree_outcome_scope_tracks_remote_evidence(
    tmp_path: Path,
) -> None:
    remote = init_repository(tmp_path / "remote", bare=True)
    repository = init_repository(tmp_path / "checkout")
    _ = _revision(repository, parents=FrozenList(()))
    _ = repository.remotes.create("origin", remote.path)
    _ = _published(remote, MAIN_REF, UNCHANGED)
    earlier = _published(remote, pr_ref(12), NEW)
    environment = FrozenOrderedDict[str, str]((
        ("LIBRARIAN_OUTCOME_SCOPE", "pr/12"),
    ))

    assert isinstance(
        fetched(
            repository,
            kinds=(OUTCOMES,),
            remote="origin",
            environment=environment,
        ),
        Synced,
    )
    assert outcomes_at(repository, environment=environment).noted((
        UNCHANGED,
        NEW,
    )) == FrozenOrderedDict((
        (UNCHANGED, PASSED),
        (NEW, PASSED),
    ))
    assert (
        outcomes_at(
            repository,
            environment=FrozenOrderedDict[str, str]((
                ("LIBRARIAN_OUTCOME_SCOPE", "pr/13"),
            )),
        )
        .noted((NEW,))
        .get(NEW)
        is None
    )

    remote.references.delete(pr_ref(12))
    assert isinstance(
        sync(
            repository,
            kinds=(OUTCOMES,),
            remote="origin",
            environment=environment,
        ),
        Synced,
    )
    assert outcomes_at(repository, environment=environment).noted((
        UNCHANGED,
        NEW,
    )) == FrozenOrderedDict((
        (UNCHANGED, PASSED),
        (NEW, None),
    ))
    assert not repository.references.get(LOCAL_OUTCOMES)
    assert remote.lookup_reference(LOCAL_OUTCOMES).target == earlier
    remote.references.delete(MAIN_REF)
    assert isinstance(
        fetched(
            repository,
            kinds=(OUTCOMES,),
            remote="origin",
            environment=environment,
        ),
        Refused,
    )
    assert (
        outcomes_at(repository, environment=environment)
        .noted((UNCHANGED,))
        .get(UNCHANGED)
        is None
    )


def test_a_read_rejection_hides_a_published_pass(tmp_path: Path) -> None:
    remote = init_repository(tmp_path / "remote", bare=True)
    repository = init_repository(tmp_path / "checkout")
    _ = repository.remotes.create("origin", remote.path)
    _ = _published(remote, MAIN_REF, UNCHANGED, NEW)
    Outcomes(repository=remote).reject_reads((UNCHANGED,))
    environment = FrozenOrderedDict[str, str]((
        ("LIBRARIAN_OUTCOME_SCOPE", "main"),
    ))
    assert isinstance(
        fetched(
            repository,
            kinds=(READ_REJECTIONS, OUTCOMES),
            remote="origin",
            environment=environment,
        ),
        Synced,
    )
    assert outcomes_at(repository, environment=environment).noted((
        UNCHANGED,
        NEW,
    )) == FrozenOrderedDict(((UNCHANGED, None), (NEW, PASSED)))


def test_staged_outcomes_stay_in_their_scope_and_revision(
    tmp_path: Path,
) -> None:
    repository = init_repository(tmp_path)
    revision = _revision(repository, parents=FrozenList())
    environment = FrozenOrderedDict[str, str]((
        ("LIBRARIAN_OUTCOME_SCOPE", "pr/12"),
    ))
    scoped = outcomes_at(repository, environment=environment)
    scoped.put(FrozenOrderedDict(((CONFLICT, FAILED),)))
    assert not repository.references.get(LOCAL_OUTCOMES)
    assert (
        staged_tip(repository, revision=revision, environment=environment)
        is not None
    )
    assert (
        staged_tip(
            repository,
            revision=revision,
            environment=FrozenOrderedDict[str, str]((
                ("LIBRARIAN_OUTCOME_SCOPE", "pr/13"),
            )),
        )
        is None
    )
    assert (
        outcomes_at(repository, environment=FrozenOrderedDict[str, str]())
        .noted((CONFLICT,))
        .get(CONFLICT)
        is None
    )
    assert (
        outcomes_at(
            repository,
            environment=FrozenOrderedDict[str, str]((
                ("LIBRARIAN_OUTCOME_SCOPE", "pr/13"),
            )),
        )
        .noted((CONFLICT,))
        .get(CONFLICT)
        is None
    )
    _ = _revision(repository, parents=FrozenList((revision,)))
    assert (
        outcomes_at(repository, environment=environment)
        .noted((CONFLICT,))
        .get(CONFLICT)
        is None
    )

    pinned = outcomes_at(
        repository,
        environment=environment
        | FrozenOrderedDict[str, str]((
            ("LIBRARIAN_OUTCOME_REVISION", str(revision)),
        )),
    )
    assert pinned.noted((CONFLICT,)).get(CONFLICT) == FAILED


def test_staged_outcomes_stay_in_the_linked_worktree(tmp_path: Path) -> None:
    repository = init_repository(tmp_path / "checkout")
    revision = _revision(repository, parents=FrozenList(()))
    path = tmp_path / "other"
    _ = repository.add_worktree("other", str(path))
    other = Repository(path)
    scope = FrozenOrderedDict[str, str]((("LIBRARIAN_OUTCOME_SCOPE", "main"),))
    outcomes_at(other, environment=scope).put(
        FrozenOrderedDict(((NEW, PASSED),))
    )

    assert staged_tip(other, revision=revision, environment=scope) is not None
    assert staged_tip(repository, revision=revision, environment=scope) is None
    assert (
        outcomes_at(other, environment=scope).noted((NEW,)).get(NEW) == PASSED
    )
    assert (
        outcomes_at(repository, environment=scope).noted((NEW,)).get(NEW)
        is None
    )


def test_merge_scope_reads_only_included_remote_outcomes(
    tmp_path: Path,
) -> None:
    remote = init_repository(tmp_path / "remote", bare=True)
    repository = init_repository(tmp_path / "checkout")
    revision = _revision(repository, parents=FrozenList(()))
    _ = repository.remotes.create("origin", remote.path)
    outcomes = Outcomes(repository=remote)
    outcomes.put(
        FrozenOrderedDict((
            (UNCHANGED, PASSED),
            (NEW, PASSED),
            (EDITED, PASSED),
            (REMOVED, PASSED),
        ))
    )
    earlier = remote.lookup_reference(LOCAL_OUTCOMES).peel(Commit).id
    environment = FrozenOrderedDict[str, str]((
        ("LIBRARIAN_OUTCOME_SCOPE", "merge/12,13"),
    ))
    without_main = fetched(
        repository, kinds=(OUTCOMES,), remote="origin", environment=environment
    )
    assert isinstance(without_main, Refused)
    assert (
        outcomes_at(repository, environment=environment)
        .noted((UNCHANGED,))
        .get(UNCHANGED)
        is None
    )

    for ref, key in (
        (MAIN_REF, UNCHANGED),
        (pr_ref(12), NEW),
        (pr_ref(13), EDITED),
        (pr_ref(14), REMOVED),
    ):
        tip = materialize(remote, keys=(key,), sources=(earlier,))
        _ = remote.references.create(ref, tip)
    assert isinstance(
        fetched(
            repository,
            kinds=(OUTCOMES,),
            remote="origin",
            environment=environment,
        ),
        Synced,
    )
    merged = outcomes_at(repository, environment=environment)
    merged.put(FrozenOrderedDict(((CONFLICT, FAILED),)))
    assert merged.noted((
        UNCHANGED,
        NEW,
        EDITED,
        REMOVED,
        CONFLICT,
    )) == FrozenOrderedDict((
        (UNCHANGED, PASSED),
        (NEW, PASSED),
        (EDITED, PASSED),
        (REMOVED, None),
        (CONFLICT, None),
    ))
    assert (
        staged_tip(repository, revision=revision, environment=environment)
        is None
    )
    assert not repository.references.get(LOCAL_OUTCOMES)


def test_published_staging_keeps_unpublished_and_newer_observations(
    tmp_path: Path,
) -> None:
    repository = init_repository(tmp_path)
    revision = _revision(repository, parents=FrozenList(()))
    scope = FrozenOrderedDict[str, str]((("LIBRARIAN_OUTCOME_SCOPE", "main"),))
    scoped = outcomes_at(repository, environment=scope)
    scoped.put(FrozenOrderedDict(((NEW, PASSED),)))
    prior = staged_tip(repository, revision=revision, environment=scope)
    assert prior is not None

    scoped.put(FrozenOrderedDict(((CONFLICT, FAILED),)))
    current = staged_tip(repository, revision=revision, environment=scope)
    assert current is not None
    assert current != prior
    assert not repository.revparse_single(str(current)).peel(Commit).parents
    assert not clear_published_staging(
        repository,
        revision=revision,
        environment=scope,
        staged=prior,
        keys=(NEW, CONFLICT),
    )
    assert not clear_published_staging(
        repository,
        revision=revision,
        environment=scope,
        staged=current,
        keys=(NEW,),
    )
    assert scoped.noted((NEW, CONFLICT)) == FrozenOrderedDict((
        (NEW, PASSED),
        (CONFLICT, FAILED),
    ))
    assert clear_published_staging(
        repository,
        revision=revision,
        environment=scope,
        staged=current,
        keys=(NEW, CONFLICT),
    )
    assert staged_tip(repository, revision=revision, environment=scope) is None


def test_sync_reads_main_and_never_publishes_unscoped_results(
    tmp_path: Path,
) -> None:
    remote = init_repository(tmp_path / "remote", bare=True)
    repository = init_repository(tmp_path / "checkout")
    _ = repository.remotes.create("origin", remote.path)
    outcomes = Outcomes(repository=repository)
    outcomes.put(FrozenOrderedDict(((NEW, PASSED),)))
    environment = FrozenOrderedDict[str, str]()

    def refresh() -> None:
        assert isinstance(
            sync(
                repository,
                kinds=(OUTCOMES,),
                remote="origin",
                environment=environment,
            ),
            Synced,
        )

    refresh()
    assert not FrozenList(remote.references)
    assert outcomes.noted((NEW,)).get(NEW) == PASSED
    published = _published(remote, MAIN_REF, UNCHANGED)
    refresh()
    assert remote.lookup_reference(MAIN_REF).target == published
    assert outcomes.noted((NEW, UNCHANGED)) == FrozenOrderedDict((
        (NEW, PASSED),
        (UNCHANGED, PASSED),
    ))

    remote.references.delete(MAIN_REF)
    refresh()
    assert outcomes.noted((NEW, UNCHANGED)) == FrozenOrderedDict((
        (NEW, PASSED),
        (UNCHANGED, None),
    ))
    assert not remote.references.get(MAIN_REF)


def _results(tmp_path: Path) -> tuple[Repository, Results]:
    remote = init_repository(tmp_path / "remote", bare=True)
    repository = init_repository(tmp_path / "checkout")
    _ = repository.remotes.create("origin", remote.path)
    results = Results(
        repository=repository,
        environment=FrozenOrderedDict.of({
            "LIBRARIAN_OUTCOME_SCOPE": "merge/12"
        }),
    )
    return remote, results


def test_publication_state_distinguishes_an_unscoped_origin(
    tmp_path: Path,
) -> None:
    remote, results = _results(tmp_path)
    assert results.publication_state() is None
    _ = _published(remote, MAIN_REF, UNCHANGED)
    assert results.snapshot(number=12, channel="checks", slot=1) is None
    _ = _published(remote, pr_ref(12), NEW)
    assert results.publication_state() is not None
    assert results.pull_requests() == FrozenOrderedSet((12,))


def test_proof_requires_matching_sources_and_an_unchanged_slot(
    tmp_path: Path,
) -> None:
    remote, results = _results(tmp_path)
    _ = _published(remote, MAIN_REF, UNCHANGED)
    _ = _published(remote, pr_ref(12), NEW)
    before = results.snapshot(number=12, channel="checks", slot=1)
    assert before is not None
    assert before.proof() is None
    assert not before.publish("unfetched")
    assert isinstance(results.fetch(), Synced)
    assert before.publish("verified")
    assert not before.publish("stale")
    after = results.snapshot(number=12, channel="checks", slot=1)
    assert after is not None
    assert after.versions == before.versions
    assert after.proof() == "verified"
    Outcomes(repository=results.repository).reject_reads((UNCHANGED,))
    assert not after.publish("unshared rejection")


def test_proof_compares_run_contents_across_different_commits(
    tmp_path: Path,
) -> None:
    remote, results = _results(tmp_path)
    original = _published(remote, MAIN_REF, UNCHANGED)
    changed = _published(remote, pr_ref(12), NEW)
    runs = note_ref(RUNS)
    _ = remote.references.create(runs, original)
    assert isinstance(results.fetch(), Synced)
    repo = results.repository
    tree = repo.lookup_reference(runs).peel(Commit).tree_id
    author = Signature("test", "test@example.com")
    merged = repo.create_commit(
        None, author, author, "Merge notes", tree, list[Oid]((original,))
    )
    assert merged != original
    _ = repo.references.create(runs, merged, force=True)
    before = results.snapshot(number=12, channel="checks", slot=1)
    assert before is not None
    assert before.publish("same contents")
    after = results.snapshot(number=12, channel="checks", slot=1)
    assert after is not None
    _ = repo.references.create(runs, changed, force=True)
    assert not after.publish("different contents")
