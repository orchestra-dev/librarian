from enum import Enum, auto
from functools import partial
from itertools import chain, repeat
from typing import Final, final
lazy from collections.abc import Callable, Iterator
lazy from pathlib import Path

import pytest
from pygit2 import Commit, Oid, Repository, init_repository
from std import blocking
from std.collections import FrozenList, FrozenOrderedDict
from std.effect import do
from std.record import stateful
from std.result import raised
from std.runtime import run
lazy from std.collections import OrderedSequence
lazy from std.effect import Effect, Environment, Steps

from librarian.core import holds
from librarian.core.keys import Key
from librarian.core.outcomes import Observed, Passed
from librarian.shell.infrastructure.notes.data import RECORDER
from librarian.shell.infrastructure.notes.snapshots import noted
from librarian.shell.infrastructure.notes.store import LOCAL_OUTCOMES, Outcomes
from librarian.shell.infrastructure.notes.transport import (
    MAIN_BACKUP,
    MAIN_REF,
    Promotion,
    SnapshotPlan,
    SnapshotRemote,
    SnapshotTransportError,
    pr_ref,
    publish_main,
    publish_pr,
    retire_pr,
)
from librarian.shell.infrastructure.shared.processes import (
    Process,
    ProcessOutput,
    start_process,
)

ONLY_PR: Final = Key("only in PR")
DROPPED: Final = Key("dropped in merge")
MERGED: Final = Key("in merge result")
OLD: Final = Key("only in old main")
OBSERVATION: Final = Observed(outcome=Passed(), commit=holds.Commit("seen"))


@stateful
class Repositories:
    server: Repository
    transport: SnapshotRemote
    main: Oid
    pr_head: Oid
    updated_pr: Oid
    merged: Oid
    observations: Oid

    def current_main(self) -> Oid:
        return self.main

    def current_pr(self) -> Oid:
        return self.pr_head

    def current_updated_pr(self) -> Oid:
        return self.updated_pr

    def current_merged(self) -> Oid:
        return self.merged


def _closed() -> bool:
    return True


def _open() -> bool:
    return False


def _missing() -> None:
    return None


def _main_published(
    remote: SnapshotRemote,
    *,
    plan: SnapshotPlan,
    current: Callable[[], Oid | None],
    promotion: Promotion | None = None,
) -> bool:
    head = blocking.call(current)
    publishing = publish_main(
        remote, plan=plan, current=head, promotion=promotion
    )
    return raised(publishing > run)


def _pr_published(
    remote: SnapshotRemote,
    *,
    number: int,
    plan: SnapshotPlan,
    current: Callable[[], Oid | None],
    merged: Callable[[], bool] = _open,
) -> bool:
    publishing = publish_pr(
        remote,
        number=number,
        plan=plan,
        current=blocking.call(current),
        merged=blocking.call(merged),
    )
    return raised(publishing > run)


def _retired(
    remote: SnapshotRemote,
    *,
    number: int,
    closed: Callable[[], bool],
) -> bool:
    retiring = retire_pr(remote, number=number, closed=blocking.call(closed))
    return raised(retiring > run)


def _sources(
    remote: SnapshotRemote,
    number: int | None = None,
) -> OrderedSequence[Oid]:
    return raised(remote.sources(number) > run)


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
        repository=local,
        remote="origin",
        environment=FrozenOrderedDict[str, str](),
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
        FrozenOrderedDict.of_pairs(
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
        observations=local.lookup_reference(LOCAL_OUTCOMES).peel(Commit).id,
    )


def test_remote_snapshots_isolate_prs_and_filter_promotion(
    repos: Repositories,
    tmp_path: Path,
) -> None:
    transport = repos.transport
    assert _main_published(
        transport,
        current=repos.current_main,
        plan=SnapshotPlan(
            revision=repos.main, keys=(OLD,), observations=(repos.observations,)
        ),
    )
    for number, keys in ((1, (ONLY_PR, DROPPED, MERGED)), (2, (OLD,))):
        assert _pr_published(
            transport,
            number=number,
            current=repos.current_pr,
            plan=SnapshotPlan(
                revision=repos.pr_head,
                keys=keys,
                observations=(repos.observations,),
            ),
        )
    assert (
        noted(
            transport.repository,
            keys=(ONLY_PR,),
            sources=_sources(transport, 2),
        ).get(ONLY_PR)
        is None
    )
    assert _pr_published(
        transport,
        number=1,
        current=repos.current_updated_pr,
        plan=SnapshotPlan(
            revision=repos.updated_pr, keys=(DROPPED, MERGED), observations=()
        ),
    )
    assert (
        noted(
            transport.repository,
            keys=(ONLY_PR,),
            sources=_sources(transport, 1),
        ).get(ONLY_PR)
        is None
    )
    plan = SnapshotPlan(
        revision=repos.merged, keys=(DROPPED, MERGED), observations=()
    )
    still_open, closed = blocking.call(_open), blocking.call(_closed)
    assert not _main_published(
        transport,
        plan=plan,
        current=repos.current_merged,
        promotion=Promotion(number=1, keys=(MERGED,), merged=still_open),
    )
    assert repos.server.references.get(pr_ref(1)) is not None
    assert _main_published(
        transport,
        plan=plan,
        current=repos.current_merged,
        promotion=Promotion(number=1, keys=(MERGED,), merged=closed),
    )
    assert repos.server.references.get(pr_ref(1)) is None
    assert repos.server.references.get(pr_ref(2)) is not None

    clone = init_repository(tmp_path / "reader")
    fresh = SnapshotRemote(
        repository=clone,
        remote=repos.server.path,
        environment=FrozenOrderedDict[str, str](),
    )
    evidence = noted(
        clone, keys=(OLD, ONLY_PR, DROPPED, MERGED), sources=_sources(fresh)
    )
    assert evidence.get(MERGED) == OBSERVATION
    assert (
        evidence.get(OLD)
        is evidence.get(ONLY_PR)
        is evidence.get(DROPPED)
        is None
    )
    assert not repos.server.lookup_reference(MAIN_REF).peel(Commit).parents


@final
class NotesBackup:
    def __init__(
        self,
        *,
        repository: Repository,
        commits: int,
        packed_bytes: int,
    ) -> None:
        self.repository = repository
        self.commits = commits
        self.packed_bytes = packed_bytes


def _git_at(path: Path, *arguments: str) -> str:
    running = start_process(
        Process(
            arguments=FrozenList("git", f"--git-dir={path}", *arguments),
            cwd=path,
            environment=FrozenOrderedDict[str, str](),
            output=ProcessOutput.CAPTURE,
        )
    )
    return raised(running > run)


def _backup(server: Repository, path: Path) -> NotesBackup:
    mirror = init_repository(path, bare=True)
    _ = _git_at(
        path,
        "fetch",
        "--no-tags",
        server.path,
        "refs/notes/*:refs/notes/*",
    )
    _ = _git_at(path, "repack", "-ad")
    [pack] = (path / "objects" / "pack").glob("*.pack")
    commits = int(_git_at(path, "rev-list", "--count", "--all"))
    return NotesBackup(
        repository=mirror,
        commits=commits,
        packed_bytes=pack.stat().st_size,
    )


def _observe_current_main(server: Repository, backup: NotesBackup) -> None:
    reader = SnapshotRemote(
        repository=backup.repository,
        remote=server.path,
        environment=FrozenOrderedDict[str, str](),
    )
    assert noted(
        reader.repository, keys=(OLD, ONLY_PR, MERGED), sources=_sources(reader)
    ) == FrozenOrderedDict((OLD, OBSERVATION), (ONLY_PR, None), (MERGED, None))


def _open_pr(repos: Repositories, *, revision: Oid, key: Key) -> None:
    def current_revision() -> Oid:
        return revision

    assert _pr_published(
        repos.transport,
        number=1,
        current=current_revision,
        plan=SnapshotPlan(
            revision=revision, keys=(key,), observations=(repos.observations,)
        ),
    )


def test_fresh_backups_keep_only_current_outcomes(
    repos: Repositories,
    tmp_path: Path,
) -> None:
    assert _main_published(
        repos.transport,
        current=repos.current_main,
        plan=SnapshotPlan(
            revision=repos.main, keys=(OLD,), observations=(repos.observations,)
        ),
    )
    baseline = _backup(repos.server, tmp_path / "baseline")
    assert baseline.commits == 1

    _observe_current_main(repos.server, baseline)
    _observe_current_main(repos.server, baseline)
    repeated = _backup(repos.server, tmp_path / "repeated")
    assert _backup_size(repeated) == _backup_size(baseline)
    assert repeated.repository.lookup_reference(MAIN_REF).target == (
        baseline.repository.lookup_reference(MAIN_REF).target
    )

    prior, current = _refresh_pr_backup(repos, tmp_path, baseline=baseline)

    assert _retired(repos.transport, number=1, closed=_closed)
    closed = _backup(repos.server, tmp_path / "closed")
    assert _backup_size(closed) == _backup_size(baseline)
    for gone in (prior, current):
        assert closed.repository.get(gone.id) is None
        assert closed.repository.get(gone.tree_id) is None
    _observe_current_main(repos.server, closed)


def _backup_size(backup: NotesBackup) -> tuple[int, int]:
    return backup.commits, backup.packed_bytes


def _refresh_pr_backup(
    repos: Repositories,
    path: Path,
    *,
    baseline: NotesBackup,
) -> tuple[Commit, Commit]:
    _open_pr(repos, revision=repos.pr_head, key=ONLY_PR)
    opened = _backup(repos.server, path / "opened")
    prior = opened.repository.lookup_reference(pr_ref(1)).peel(Commit)
    assert opened.commits == baseline.commits + 1
    assert opened.packed_bytes > baseline.packed_bytes
    _open_pr(repos, revision=repos.updated_pr, key=MERGED)
    refreshed = _backup(repos.server, path / "refreshed")
    assert refreshed.commits == opened.commits
    assert refreshed.repository.get(prior.id) is None
    assert refreshed.repository.get(prior.tree_id) is None
    current = refreshed.repository.lookup_reference(pr_ref(1)).peel(Commit)
    assert noted(
        refreshed.repository,
        keys=(ONLY_PR, MERGED),
        sources=(current.id,),
    ) == FrozenOrderedDict((ONLY_PR, None), (MERGED, OBSERVATION))

    return prior, current


@do
def _reply[T](
    replies: Iterator[Effect[T, Exception, Environment]],
) -> Steps[T, Exception, Environment]:
    reply = yield from next(replies)
    return reply


def test_close_wins_against_first_publication(repos: Repositories) -> None:
    @do
    def close_then_report_stale_head() -> Steps[Oid, Exception, Environment]:
        closed = blocking.call(_closed)
        assert (yield from retire_pr(repos.transport, number=1, closed=closed))
        return repos.pr_head

    missing = blocking.call(_missing)
    replies = chain((close_then_report_stale_head(),), repeat(missing))
    publishing = publish_pr(
        repos.transport,
        number=1,
        current=_reply(replies),
        plan=SnapshotPlan(revision=repos.pr_head, keys=(), observations=()),
    )
    assert not raised(publishing > run)
    assert repos.server.references.get(pr_ref(1)) is None


def test_close_without_merge_removes_only_its_pr(repos: Repositories) -> None:
    for number in (1, 2):
        assert _pr_published(
            repos.transport,
            number=number,
            current=repos.current_pr,
            plan=SnapshotPlan(revision=repos.pr_head, keys=(), observations=()),
        )
    assert _retired(repos.transport, number=2, closed=_closed)
    assert repos.server.references.get(pr_ref(1)) is not None
    assert repos.server.references.get(pr_ref(2)) is None


def test_newer_main_publication_wins_against_stale_writer(
    repos: Repositories,
) -> None:
    merged = blocking.call(repos.current_merged)

    @do
    def publish_newer_then_report_stale_head() -> Steps[
        Oid, Exception, Environment
    ]:
        newer = publish_main(
            repos.transport,
            current=merged,
            plan=SnapshotPlan(revision=repos.merged, keys=(), observations=()),
        )
        assert (yield from newer)
        return repos.main

    replies = chain((publish_newer_then_report_stale_head(),), repeat(merged))
    publishing = publish_main(
        repos.transport,
        current=_reply(replies),
        plan=SnapshotPlan(
            revision=repos.main, keys=(OLD,), observations=(repos.observations,)
        ),
    )
    assert not raised(publishing > run)
    snapshot = repos.server.lookup_reference(MAIN_REF).peel(Commit)
    assert str(repos.merged) in snapshot.message
    assert not FrozenList.of(snapshot.tree)


def _initial_main(repos: Repositories) -> None:
    assert _main_published(
        repos.transport,
        current=repos.current_main,
        plan=SnapshotPlan(
            revision=repos.main, keys=(OLD,), observations=(repos.observations,)
        ),
    )


def test_main_advance_inside_the_push_window_restores_evidence(
    repos: Repositories,
) -> None:
    _initial_main(repos)
    server = repos.server
    before = server.lookup_reference(MAIN_REF).peel(Commit)

    def live_head() -> Oid:
        return server.lookup_reference("refs/heads/main").peel(Commit).id

    def advance_then_report_stale_head(repo: Repository = server) -> Oid:
        live = repo.lookup_reference("refs/heads/main").peel(Commit)
        _ = repo.create_commit(
            "refs/heads/main",
            RECORDER,
            RECORDER,
            "advance",
            live.tree_id,
            [live.id],
        )
        return live.id

    stale = blocking.call(advance_then_report_stale_head)
    live = blocking.call(live_head)
    replies = chain((stale,), repeat(live))
    publishing = publish_main(
        repos.transport,
        current=_reply(replies),
        plan=SnapshotPlan(
            revision=repos.main,
            keys=(ONLY_PR,),
            observations=(repos.observations,),
        ),
    )
    assert not raised(publishing > run)
    after = server.lookup_reference(MAIN_REF).peel(Commit)
    assert after.tree_id == before.tree_id
    assert after.id != before.id
    assert server.references.get(MAIN_BACKUP) is None


def test_successor_keeps_evidence_while_stale_main_is_reconciling(
    repos: Repositories,
) -> None:
    _initial_main(repos)

    @do
    def publish_successor() -> Steps[Oid, Exception, Environment]:
        sources = yield from repos.transport.sources()
        pending = noted(
            repos.transport.repository,
            keys=(OLD, ONLY_PR),
            sources=sources,
        )
        assert pending.get(OLD) == OBSERVATION
        assert pending.get(ONLY_PR) is None
        successor = publish_main(
            repos.transport,
            current=blocking.call(repos.current_merged),
            plan=SnapshotPlan(
                revision=repos.merged, keys=(OLD,), observations=()
            ),
        )
        assert (yield from successor)
        return repos.merged

    current = blocking.call(repos.current_main)
    replies = iter((current, publish_successor()))
    publishing = publish_main(
        repos.transport,
        current=_reply(replies),
        plan=SnapshotPlan(
            revision=repos.main,
            keys=(ONLY_PR,),
            observations=(repos.observations,),
        ),
    )
    assert not raised(publishing > run)
    main = repos.server.lookup_reference(MAIN_REF).peel(Commit)
    assert str(repos.merged) in main.message
    assert repos.server.references.get(MAIN_BACKUP) is None
    evidence = noted(
        repos.transport.repository,
        keys=(OLD, ONLY_PR),
        sources=_sources(repos.transport),
    )
    assert evidence.get(OLD) == OBSERVATION
    assert evidence.get(ONLY_PR) is None


def _initial_pr(repos: Repositories) -> Oid:
    assert _pr_published(
        repos.transport,
        number=1,
        current=repos.current_pr,
        plan=SnapshotPlan(
            revision=repos.pr_head,
            keys=(OLD,),
            observations=(repos.observations,),
        ),
    )
    return repos.server.lookup_reference(pr_ref(1)).peel(Commit).id


class CloseReason(Enum):
    ABANDONED = auto()
    MERGED = auto()


@pytest.mark.parametrize(
    "reason", FrozenList(CloseReason.ABANDONED, CloseReason.MERGED)
)
def test_pr_close_inside_push_window_respects_merge_evidence(
    repos: Repositories,
    *,
    reason: CloseReason,
) -> None:
    prior = _initial_pr(repos)
    replies = chain((repos.pr_head,), repeat(None))
    assert not _pr_published(
        repos.transport,
        number=1,
        current=partial(next, replies),
        merged=_closed if reason is CloseReason.MERGED else _open,
        plan=SnapshotPlan(
            revision=repos.pr_head,
            keys=(ONLY_PR,),
            observations=(repos.observations,),
        ),
    )
    ref = repos.server.references.get(pr_ref(1))
    assert (ref.peel(Commit).id if ref is not None else None) == (
        prior if reason is CloseReason.MERGED else None
    )


def test_pr_update_inside_push_window_restores_evidence(
    repos: Repositories,
) -> None:
    prior = _initial_pr(repos)
    replies = chain((repos.pr_head,), repeat(repos.updated_pr))
    assert not _pr_published(
        repos.transport,
        number=1,
        current=partial(next, replies),
        plan=SnapshotPlan(
            revision=repos.pr_head,
            keys=(ONLY_PR,),
            observations=(repos.observations,),
        ),
    )
    assert repos.server.lookup_reference(pr_ref(1)).peel(Commit).id == prior


def test_protected_pr_ref_leaves_prior_main_snapshot_intact(
    repos: Repositories,
) -> None:
    _initial_main(repos)
    previous = _initial_pr(repos)
    repos.server.config.set_multivar("receive.hideRefs", "^$", pr_ref(1))
    merged = blocking.call(_closed)
    with pytest.raises(SnapshotTransportError, match="publish notes"):
        _ = _main_published(
            repos.transport,
            plan=SnapshotPlan(revision=repos.merged, keys=(), observations=()),
            current=repos.current_merged,
            promotion=Promotion(number=1, keys=(OLD,), merged=merged),
        )
    evidence = noted(
        repos.transport.repository,
        keys=(OLD,),
        sources=_sources(repos.transport),
    )
    assert evidence.get(OLD) == OBSERVATION
    assert repos.server.lookup_reference(pr_ref(1)).target == previous
    assert repos.server.references.get(MAIN_BACKUP) is None


def test_pr_reopened_during_retirement_keeps_its_evidence(
    repos: Repositories,
) -> None:
    prior = _initial_pr(repos)
    replies = chain((True,), repeat(object=False))
    assert not _retired(
        repos.transport, number=1, closed=partial(next, replies)
    )
    assert repos.server.lookup_reference(pr_ref(1)).peel(Commit).id == prior
