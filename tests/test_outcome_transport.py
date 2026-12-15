from typing import Final
lazy from pathlib import Path

import pytest
from pygit2 import Commit, Oid, init_repository
from std.collections import FrozenOrderedDict
from std.record import record
lazy from pygit2 import Repository

from librarian.core import holds
from librarian.core.keys import Key
from librarian.core.outcomes import Observed, Passed
from librarian.shell.infrastructure.notes import Outcomes
from librarian.shell.infrastructure.notes.data import RECORDER
from librarian.shell.infrastructure.notes.snapshots import noted
from librarian.shell.infrastructure.notes.transport import (
    LEGACY_REF,
    MAIN_REF,
    Migration,
    Promotion,
    SnapshotPlan,
    SnapshotRemote,
    SnapshotTransportError,
    pr_ref,
    publish_main,
    publish_pr,
    retire_pr,
)

ONLY_PR: Final = Key("only in PR")
DROPPED: Final = Key("dropped in merge")
MERGED: Final = Key("in merge result")
OLD: Final = Key("only in old main")
OBSERVATION: Final = Observed(outcome=Passed(), commit=holds.Commit("seen"))


@record
class Repositories:
    server: Repository
    transport: SnapshotRemote
    main: Oid
    pr_head: Oid
    updated_pr: Oid
    merged: Oid
    observations: Oid


@pytest.fixture
def repos(tmp_path: Path) -> Repositories:
    server = init_repository(
        tmp_path / "remote", bare=True, initial_head="main"
    )
    main_tree = server.TreeBuilder().write()
    main = server.create_commit(
        "refs/heads/main", RECORDER, RECORDER, "main", main_tree, []
    )
    local = init_repository(tmp_path / "local")
    _ = local.remotes.create("origin", server.path)
    transport = SnapshotRemote(
        repository=local, remote="origin", environment={}
    )
    pr_tree = local.TreeBuilder().write()
    local_main = local.create_commit(
        None, RECORDER, RECORDER, "main", pr_tree, []
    )
    pr_head = local.create_commit(
        None, RECORDER, RECORDER, "PR", pr_tree, [local_main]
    )
    updated_pr = local.create_commit(
        None, RECORDER, RECORDER, "updated PR", pr_tree, [pr_head]
    )
    merged = local.create_commit(
        None,
        RECORDER,
        RECORDER,
        "merge result",
        pr_tree,
        [local_main, updated_pr],
    )
    Outcomes(repository=local).put(
        FrozenOrderedDict(
            (key, OBSERVATION) for key in (OLD, ONLY_PR, DROPPED, MERGED)
        )
    )
    return Repositories(
        server=server,
        transport=transport,
        main=main,
        pr_head=pr_head,
        updated_pr=updated_pr,
        merged=merged,
        observations=local.lookup_reference(LEGACY_REF).peel(Commit).id,
    )


def test_remote_snapshots_isolate_prs_and_filter_promotion(
    repos: Repositories,
    tmp_path: Path,
) -> None:
    transport = repos.transport
    assert publish_main(
        transport,
        current=lambda: repos.main,
        plan=SnapshotPlan(
            revision=repos.main, keys=(OLD,), observations=(repos.observations,)
        ),
    )
    for number, keys in ((1, (ONLY_PR, DROPPED, MERGED)), (2, (OLD,))):
        assert publish_pr(
            transport,
            number=number,
            current=lambda: repos.pr_head,
            plan=SnapshotPlan(
                revision=repos.pr_head,
                keys=keys,
                observations=(repos.observations,),
            ),
        )
    assert (
        noted(
            transport.repository, keys=(ONLY_PR,), sources=transport.sources(2)
        )[ONLY_PR]
        is None
    )
    assert publish_pr(
        transport,
        number=1,
        current=lambda: repos.updated_pr,
        plan=SnapshotPlan(
            revision=repos.updated_pr, keys=(DROPPED, MERGED), observations=()
        ),
    )
    assert (
        noted(
            transport.repository, keys=(ONLY_PR,), sources=transport.sources(1)
        )[ONLY_PR]
        is None
    )
    plan = SnapshotPlan(revision=repos.merged, keys=(MERGED,), observations=())
    assert not publish_main(
        transport,
        plan=plan,
        current=lambda: repos.merged,
        promotion=Promotion(number=1, merged=lambda: False),
    )
    assert repos.server.references.get(pr_ref(1)) is not None
    assert publish_main(
        transport,
        plan=plan,
        current=lambda: repos.merged,
        promotion=Promotion(number=1, merged=lambda: True),
    )
    assert repos.server.references.get(pr_ref(1)) is None
    assert repos.server.references.get(pr_ref(2)) is not None

    clone = init_repository(tmp_path / "reader")
    fresh = SnapshotRemote(
        repository=clone, remote=repos.server.path, environment={}
    )
    evidence = noted(
        clone, keys=(OLD, ONLY_PR, DROPPED, MERGED), sources=fresh.sources()
    )
    assert evidence[MERGED] == OBSERVATION
    assert evidence[OLD] is evidence[ONLY_PR] is evidence[DROPPED] is None
    assert not repos.server.lookup_reference(MAIN_REF).peel(Commit).parents


def test_close_wins_against_first_publication(repos: Repositories) -> None:
    checks = 0

    def current() -> Oid | None:
        nonlocal checks
        checks += 1
        if checks != 1:
            return None
        assert retire_pr(repos.transport, number=1, closed=lambda: True)
        return repos.pr_head

    assert not publish_pr(
        repos.transport,
        number=1,
        current=current,
        plan=SnapshotPlan(revision=repos.pr_head, keys=(), observations=()),
    )
    assert repos.server.references.get(pr_ref(1)) is None


def test_close_without_merge_removes_only_its_pr(repos: Repositories) -> None:
    for number in (1, 2):
        assert publish_pr(
            repos.transport,
            number=number,
            current=lambda: repos.pr_head,
            plan=SnapshotPlan(revision=repos.pr_head, keys=(), observations=()),
        )
    assert retire_pr(repos.transport, number=2, closed=lambda: True)
    assert repos.server.references.get(pr_ref(1)) is not None
    assert repos.server.references.get(pr_ref(2)) is None


def test_newer_main_publication_wins_against_stale_writer(
    repos: Repositories,
) -> None:
    checks = 0

    def current() -> Oid:
        nonlocal checks
        checks += 1
        if checks != 1:
            return repos.merged
        assert publish_main(
            repos.transport,
            current=lambda: repos.merged,
            plan=SnapshotPlan(revision=repos.merged, keys=(), observations=()),
        )
        return repos.main

    assert not publish_main(
        repos.transport,
        current=current,
        plan=SnapshotPlan(
            revision=repos.main, keys=(OLD,), observations=(repos.observations,)
        ),
    )
    snapshot = repos.server.lookup_reference(MAIN_REF).peel(Commit)
    assert str(repos.merged) in snapshot.message
    assert not list(snapshot.tree)


def test_migration_is_explicit_and_makes_legacy_evidence_available(
    repos: Repositories,
) -> None:
    Outcomes(repository=repos.server).put(
        FrozenOrderedDict(((OLD, OBSERVATION), (MERGED, OBSERVATION)))
    )
    legacy = repos.server.lookup_reference(LEGACY_REF).peel(Commit)
    with pytest.raises(SnapshotTransportError, match="before migration"):
        _ = repos.transport.sources()
    plan = SnapshotPlan(revision=repos.main, keys=(MERGED,), observations=())
    with pytest.raises(SnapshotTransportError, match="before migrating"):
        _ = publish_main(repos.transport, current=lambda: repos.main, plan=plan)
    assert publish_main(
        repos.transport,
        current=lambda: repos.main,
        plan=plan,
        migration=Migration.RETAIN_LEGACY,
    )
    evidence = noted(
        repos.transport.repository,
        keys=(OLD, MERGED),
        sources=repos.transport.sources(),
    )
    assert evidence[OLD] is None
    assert evidence[MERGED] == OBSERVATION
    assert (
        legacy.id == repos.server.lookup_reference(LEGACY_REF).peel(Commit).id
    )


def test_cutover_includes_late_legacy_evidence_and_retires_its_ref(
    repos: Repositories,
    tmp_path: Path,
) -> None:
    legacy = Outcomes(repository=repos.server)
    legacy.put(FrozenOrderedDict(((MERGED, OBSERVATION),)))
    plan = SnapshotPlan(
        revision=repos.main, keys=(MERGED, OLD), observations=()
    )
    assert publish_main(
        repos.transport,
        current=lambda: repos.main,
        plan=plan,
        migration=Migration.RETAIN_LEGACY,
    )
    legacy.put(FrozenOrderedDict(((OLD, OBSERVATION),)))
    latest = repos.server.lookup_reference(LEGACY_REF).peel(Commit).id
    assert publish_main(
        repos.transport,
        current=lambda: repos.main,
        plan=plan,
        migration=Migration.RETIRE_LEGACY,
    )
    assert repos.server.references.get(LEGACY_REF) is None
    clone = init_repository(tmp_path / "reader")
    fresh = SnapshotRemote(
        repository=clone, remote=(tmp_path / "remote").as_uri(), environment={}
    )
    evidence = noted(clone, keys=(MERGED, OLD), sources=fresh.sources())
    assert evidence[MERGED] == evidence[OLD] == OBSERVATION
    assert clone.get(latest) is None
