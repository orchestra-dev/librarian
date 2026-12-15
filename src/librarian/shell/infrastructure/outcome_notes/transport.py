from base64 import b64encode
from dataclasses import replace
from enum import Enum, auto
from functools import partial
from os import environ
from secrets import token_hex
from shutil import which
from subprocess import CompletedProcess, run
from typing import Final, final
lazy from collections.abc import Callable, Iterable, Mapping, Sequence

from pygit2 import Commit, GitError, Oid, Repository
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.shell.infrastructure.outcome_notes.data import (
    ATTEMPTS,
    RECORDER,
    TOKENS,
)
from librarian.shell.infrastructure.outcome_notes.snapshots import materialize
lazy from librarian.core.keys import Key

MAIN_REF: Final = "refs/notes/librarian-outcomes-main"
MAIN_BACKUP: Final = "refs/notes/librarian-outcomes-main-pending"
NO_PREVIOUS_MAIN: Final = "No previous main outcomes"
LEGACY_REF: Final = "refs/notes/librarian-outcomes"
LEGACY_LEASE: Final = "refs/librarian/legacy-outcomes-lease"
LEASE_SLOTS: Final = 64


def pr_ref(number: int) -> str:
    return f"refs/notes/librarian-outcomes-pr/{number}"


def _pr_state(number: int) -> str:
    return f"refs/librarian/outcome-leases/{number % LEASE_SLOTS}"


def _environment(environment: Mapping[str, str]) -> FrozenOrderedDict[str, str]:
    variables = (
        FrozenOrderedDict.of(environ)
        | environment
        | FrozenOrderedDict((("GIT_TERMINAL_PROMPT", "0"),))
    )
    token = next(
        (value for name in TOKENS if (value := variables.get(name))), None
    )
    if token is None:
        return variables
    credential = b64encode(f"x-access-token:{token}".encode()).decode()
    start = int(variables.get("GIT_CONFIG_COUNT", "0"))
    headers = FrozenOrderedDict(
        (key, field)
        for index, value in enumerate(
            ("", f"Authorization: Basic {credential}"), start
        )
        for key, field in (
            (f"GIT_CONFIG_KEY_{index}", "http.https://github.com/.extraHeader"),
            (f"GIT_CONFIG_VALUE_{index}", value),
        )
    )
    return (
        variables
        | headers
        | FrozenOrderedDict((("GIT_CONFIG_COUNT", str(start + 2)),))
    )


@final
class SnapshotTransportError(OSError):
    def __init__(self, action: str, *, exit_code: int | None = None) -> None:
        status = f" (git exit {exit_code})" if exit_code is not None else ""
        super().__init__(f"Could not {action}{status}")


@final
@record
class SnapshotPlan:
    revision: Oid
    keys: Iterable[Key]
    observations: Iterable[Oid]


@final
@record
class Promotion:
    number: int
    keys: Sequence[Key]
    merged: Callable[[], bool]


class Migration(Enum):
    RETAIN_LEGACY = auto()
    RETIRE_LEGACY = auto()


class _Fetch(Enum):
    REFS_MOVED = auto()


@final
@record
class SnapshotRemote:
    repository: Repository
    remote: str
    environment: Mapping[str, str]

    def _git(self, *arguments: str) -> CompletedProcess[str]:
        git = which("git")
        if git is None:
            raise SnapshotTransportError(action="find Git")
        return run(
            (git, f"--git-dir={self.repository.path}", *arguments),
            cwd=self.repository.workdir or self.repository.path,
            env=_environment(self.environment),
            capture_output=True,
            text=True,
            check=False,
        )

    def refs(self, *refs: str) -> FrozenOrderedDict[str, Oid]:
        listed = self._git("ls-remote", "--refs", "--", self.remote, *refs)
        _require(listed, "read outcome refs")
        try:
            return FrozenOrderedDict(
                (ref, Oid(hex=oid))
                for line in listed.stdout.splitlines()
                for oid, ref in (line.split("\t"),)
            )
        except (GitError, ValueError) as error:
            raise SnapshotTransportError(
                action="parse advertised outcome refs"
            ) from error

    def fetch_tips(
        self,
        tips: Iterable[Oid | None],
        *,
        at: Mapping[str, Oid],
        watching: Sequence[str],
    ) -> FrozenList[Oid] | _Fetch:
        present = FrozenList(tip for tip in tips if tip is not None)
        if missing := FrozenList(
            str(tip) for tip in present if self.repository.get(tip) is None
        ):
            fetched = self._git(
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                "--",
                self.remote,
                *missing,
            )
            if fetched.returncode != 0:
                after = self.refs(*watching)
                if any(after.get(ref) != at.get(ref) for ref in watching):
                    return _Fetch.REFS_MOVED
                _require(fetched, "fetch outcome snapshots")
        return present

    def sources(
        self, number: int | None = None, *, included: Iterable[int] = ()
    ) -> FrozenList[Oid]:
        selected = (number, *included) if number is not None else included
        scoped = FrozenList(pr_ref(pr) for pr in FrozenOrderedSet(selected))
        watching = (MAIN_REF, MAIN_BACKUP, *scoped)
        for _ in range(ATTEMPTS):
            at = self.refs(*watching)
            main = _main_baseline(at)
            sources = self.fetch_tips(
                (main, *(at.get(ref) for ref in scoped)),
                at=at,
                watching=watching,
            )
            if isinstance(sources, FrozenList):
                if _without_baseline(self, main=main):
                    raise SnapshotTransportError(
                        action="read a main outcome snapshot before migration"
                    )
                return sources
        raise SnapshotTransportError(
            action="fetch while outcome refs keep changing"
        )

    def replace_refs(
        self,
        *,
        at: Mapping[str, Oid],
        updates: Mapping[str, Oid | None],
    ) -> bool:
        leases = FrozenList(
            f"--force-with-lease={ref}:{at.get(ref, '')}" for ref in updates
        )
        refspecs = FrozenList(
            f"{tip or ''}:{ref}" for ref, tip in updates.items()
        )
        pushed = self._git(
            "push",
            "--atomic",
            "--porcelain",
            *leases,
            "--",
            self.remote,
            *refspecs,
        )
        return pushed.returncode == 0 or self._confirm_push(
            pushed, at=at, updates=updates
        )

    def _confirm_push(
        self,
        pushed: CompletedProcess[str],
        *,
        at: Mapping[str, Oid],
        updates: Mapping[str, Oid | None],
    ) -> bool:
        after = self.refs(*updates)
        published = all(after.get(ref) == tip for ref, tip in updates.items())
        if not published and all(
            after.get(ref) == at.get(ref) for ref in updates
        ):
            _require(pushed, "publish outcome snapshots")
        return published


def _require(result: CompletedProcess[str], action: str) -> None:
    if result.returncode != 0:
        raise SnapshotTransportError(action, exit_code=result.returncode)


def _snapshot(
    remote: SnapshotRemote,
    *,
    keys: Iterable[Key],
    sources: Iterable[Oid],
    revision: Oid,
) -> Oid:
    return materialize(
        remote.repository,
        keys=keys,
        sources=sources,
        message=f"Outcomes for {revision}\n\n{token_hex(16)}",
    )


def _empty_marker(remote: SnapshotRemote, *, description: str) -> Oid:
    repository = remote.repository
    return repository.create_commit(
        None,
        RECORDER,
        RECORDER,
        f"{description}\n\n{token_hex(16)}",
        repository.TreeBuilder().write(),
        [],
    )


def _marker(remote: SnapshotRemote, *, status: str) -> Oid:
    return _empty_marker(remote, description=f"Pull request {status}")


def legacy_lease(remote: SnapshotRemote) -> Oid:
    return _empty_marker(remote, description="Legacy outcomes lease")


def _retirement_updates(
    *, number: int, marker: Oid, at: Mapping[str, Oid]
) -> FrozenOrderedDict[str, Oid | None]:
    ref = pr_ref(number)
    deletion = ((ref, None),) if ref in at else ()
    return FrozenOrderedDict(((_pr_state(number), marker), *deletion))


def _main_baseline(at: Mapping[str, Oid]) -> Oid | None:
    return at.get(MAIN_BACKUP) or at.get(MAIN_REF)


def _snapshot_commit(repository: Repository, oid: Oid) -> Commit:
    try:
        obj = repository.get(oid)
        if obj is not None:
            return obj.peel(Commit)
    except (GitError, TypeError, ValueError) as error:
        raise SnapshotTransportError(
            action=f"read outcome snapshot {oid}"
        ) from error
    raise SnapshotTransportError(action=f"find outcome snapshot {oid}")


def _without_baseline(remote: SnapshotRemote, *, main: Oid | None) -> bool:
    return main is None or _snapshot_commit(
        remote.repository, main
    ).message.startswith(f"{NO_PREVIOUS_MAIN}\n")


def _check_migrated(
    remote: SnapshotRemote,
    *,
    at: Mapping[str, Oid],
    migration: Migration | None,
) -> None:
    if (
        migration is None
        and LEGACY_REF in at
        and _without_baseline(remote, main=_main_baseline(at))
    ):
        raise SnapshotTransportError(
            action="publish main outcomes before migrating the legacy ref"
        )


def _main_updates(
    remote: SnapshotRemote,
    *,
    promotion: Promotion | None,
    migration: Migration | None,
    at: Mapping[str, Oid],
) -> FrozenOrderedDict[str, Oid | None]:
    retired = (
        _retirement_updates(
            number=promotion.number,
            marker=_marker(remote, status="closed"),
            at=at,
        )
        if promotion is not None
        else FrozenOrderedDict[str, Oid | None]()
    )
    legacy = (
        ((LEGACY_REF, None),)
        if migration is Migration.RETIRE_LEGACY and LEGACY_REF in at
        else ()
    )
    lease = (
        ((LEGACY_LEASE, legacy_lease(remote)),)
        if migration is not None
        or (
            LEGACY_REF not in at
            and _without_baseline(remote, main=_main_baseline(at))
        )
        else ()
    )
    return retired | FrozenOrderedDict((*legacy, *lease))


def _fresh_copy(remote: SnapshotRemote, *, source: Oid | None) -> Oid:
    repo = remote.repository
    if source is None:
        description = NO_PREVIOUS_MAIN
        tree = repo.TreeBuilder().write()
    else:
        commit = _snapshot_commit(repo, source)
        description, _, _ = commit.message.partition("\n")
        tree = commit.tree_id
    return repo.create_commit(
        None, RECORDER, RECORDER, f"{description}\n\n{token_hex(16)}", tree, []
    )


@final
@record
class _MainAttempt:
    at: Mapping[str, Oid]
    candidate: Oid
    backup: Oid

    def provisional(self) -> FrozenOrderedDict[str, Oid]:
        return FrozenOrderedDict((
            (MAIN_REF, self.candidate),
            (MAIN_BACKUP, self.backup),
        ))

    def published(self) -> FrozenOrderedDict[str, Oid]:
        return FrozenOrderedDict.of(self.at) | self.provisional()


def _candidate(
    remote: SnapshotRemote,
    *,
    plan: SnapshotPlan,
    at: Mapping[str, Oid],
    sources: Iterable[Oid],
    promotion: Promotion | None,
) -> Oid:
    pr = at.get(pr_ref(promotion.number)) if promotion is not None else None
    merge_evidence = (
        (materialize(remote.repository, keys=promotion.keys, sources=(pr,)),)
        if pr is not None and promotion is not None
        else ()
    )
    return _snapshot(
        remote,
        keys=plan.keys,
        sources=(*sources, *merge_evidence, *plan.observations),
        revision=plan.revision,
    )


def _restore_main(remote: SnapshotRemote, *, attempt: _MainAttempt) -> None:
    restored = (
        _fresh_copy(remote, source=attempt.backup)
        if not _without_baseline(remote, main=attempt.backup)
        else None
    )
    _ = remote.replace_refs(
        at=attempt.provisional(),
        updates=FrozenOrderedDict(((MAIN_REF, restored), (MAIN_BACKUP, None))),
    )


def _stable_plan(plan: SnapshotPlan) -> SnapshotPlan:
    return replace(
        plan,
        keys=FrozenList(plan.keys),
        observations=FrozenList(plan.observations),
    )


def _still_current(
    plan: SnapshotPlan,
    *,
    current: Callable[[], Oid | None],
    promotion: Promotion | None,
) -> bool:
    return (
        promotion is None or promotion.merged()
    ) and current() == plan.revision


def _finish_main(
    remote: SnapshotRemote,
    *,
    attempt: _MainAttempt,
    accepted: Callable[[], bool],
    updates: Mapping[str, Oid | None],
) -> bool | None:
    if not remote.replace_refs(
        at=attempt.at,
        updates=attempt.provisional(),
    ):
        return None
    try:
        valid = accepted()
        finalized = valid and remote.replace_refs(
            at=attempt.published(),
            updates=FrozenOrderedDict.of(updates)
            | FrozenOrderedDict((
                (MAIN_REF, _fresh_copy(remote, source=attempt.candidate)),
                (MAIN_BACKUP, None),
            )),
        )
    except Exception:
        _restore_main(remote, attempt=attempt)
        raise
    if not finalized:
        _restore_main(remote, attempt=attempt)
        return None if valid else False
    return True


def _publish_main_once(
    remote: SnapshotRemote,
    *,
    plan: SnapshotPlan,
    promotion: Promotion | None,
    migration: Migration | None,
    accepted: Callable[[], bool],
) -> bool | None:
    scope = (
        (pr_ref(promotion.number), _pr_state(promotion.number))
        if promotion is not None
        else ()
    )
    watching = (MAIN_REF, MAIN_BACKUP, LEGACY_REF, LEGACY_LEASE, *scope)
    at = remote.refs(*watching)
    baseline = _main_baseline(at)
    legacy = at.get(LEGACY_REF) if migration is not None else None
    pr = at.get(pr_ref(promotion.number)) if promotion is not None else None
    if (
        remote.fetch_tips((baseline, legacy, pr), at=at, watching=watching)
        is _Fetch.REFS_MOVED
    ):
        return None
    _check_migrated(remote, at=at, migration=migration)
    candidate = _candidate(
        remote,
        plan=plan,
        at=at,
        sources=(tip for tip in (baseline, legacy) if tip is not None),
        promotion=promotion,
    )
    attempt = _MainAttempt(
        at=at,
        candidate=candidate,
        backup=_fresh_copy(remote, source=baseline),
    )
    updates = _main_updates(
        remote, promotion=promotion, migration=migration, at=at
    )
    return accepted() and _finish_main(
        remote, attempt=attempt, accepted=accepted, updates=updates
    )


def publish_main(
    remote: SnapshotRemote,
    *,
    plan: SnapshotPlan,
    current: Callable[[], Oid | None],
    promotion: Promotion | None = None,
    migration: Migration | None = None,
) -> bool:
    if migration is not None and promotion is not None:
        raise SnapshotTransportError(
            action="migrate outcomes and promote a pull request in one operation"
        )
    stable_plan = _stable_plan(plan)
    accepted = partial(
        _still_current, stable_plan, current=current, promotion=promotion
    )
    for _ in range(ATTEMPTS):
        finished = _publish_main_once(
            remote,
            plan=stable_plan,
            promotion=promotion,
            migration=migration,
            accepted=accepted,
        )
        if finished is not None:
            return finished
    raise SnapshotTransportError(
        action="publish main outcomes while refs keep changing"
    )


def _reconcile_pr(
    remote: SnapshotRemote,
    *,
    number: int,
    published: Oid,
    restore: Oid | None,
) -> None:
    ref, state = pr_ref(number), _pr_state(number)
    for _ in range(ATTEMPTS):
        at = remote.refs(ref, state)
        if at.get(ref) != published:
            return
        marker = _marker(
            remote, status="restored" if restore is not None else "closed"
        )
        updates = FrozenOrderedDict(((ref, restore), (state, marker)))
        if remote.replace_refs(at=at, updates=updates):
            return
    raise SnapshotTransportError(
        action=f"reconcile pull request {number} outcomes while refs keep changing"
    )


@final
@record
class _PublishedPR:
    number: int
    candidate: Oid
    prior: Oid | None
    revision: Oid


def _confirm_pr(
    remote: SnapshotRemote,
    *,
    publication: _PublishedPR,
    current: Callable[[], Oid | None],
    merged: Callable[[], bool] | None,
) -> bool:
    restore = partial(
        _reconcile_pr,
        remote,
        number=publication.number,
        published=publication.candidate,
    )
    try:
        after = current()
        closed = after is None and not (merged is not None and merged())
    except Exception:
        restore(restore=publication.prior)
        raise
    if after != publication.revision:
        restore(restore=None if closed else publication.prior)
    return after == publication.revision


def _checked_pr(
    remote: SnapshotRemote,
    *,
    number: int,
    plan: SnapshotPlan,
    current: Callable[[], Oid | None],
    merged: Callable[[], bool] | None,
) -> bool:
    ref, state = pr_ref(number), _pr_state(number)
    for _ in range(ATTEMPTS):
        at = remote.refs(ref, state)
        prior = at.get(ref)
        sources = remote.fetch_tips((prior,), at=at, watching=(ref, state))
        if sources is _Fetch.REFS_MOVED:
            continue
        candidate = _snapshot(
            remote,
            keys=plan.keys,
            sources=(*sources, *plan.observations),
            revision=plan.revision,
        )
        updates = FrozenOrderedDict((
            (ref, candidate),
            (state, _marker(remote, status="open")),
        ))
        if current() != plan.revision:
            return False
        if not remote.replace_refs(at=at, updates=updates):
            continue
        return _confirm_pr(
            remote,
            current=current,
            merged=merged,
            publication=_PublishedPR(
                number=number,
                candidate=candidate,
                prior=prior,
                revision=plan.revision,
            ),
        )
    raise SnapshotTransportError(
        action=f"publish pull request {number} outcomes while refs keep changing"
    )


def publish_pr(
    remote: SnapshotRemote,
    *,
    number: int,
    plan: SnapshotPlan,
    current: Callable[[], Oid | None],
    merged: Callable[[], bool] | None = None,
) -> bool:
    return _checked_pr(
        remote,
        number=number,
        plan=_stable_plan(plan),
        current=current,
        merged=merged,
    )


def _restore_retired_pr(
    remote: SnapshotRemote, *, number: int, prior: Oid | None, marker: Oid
) -> None:
    if prior is None:
        return
    state = _pr_state(number)
    _ = remote.replace_refs(
        at=FrozenOrderedDict(((state, marker),)),
        updates=FrozenOrderedDict((
            (pr_ref(number), prior),
            (state, _marker(remote, status="restored")),
        )),
    )


def _confirm_retirement(
    remote: SnapshotRemote,
    *,
    number: int,
    prior: Oid | None,
    marker: Oid,
    closed: Callable[[], bool],
) -> bool:
    try:
        still_closed = closed()
    except Exception:
        _restore_retired_pr(remote, number=number, prior=prior, marker=marker)
        raise
    if not still_closed:
        _restore_retired_pr(remote, number=number, prior=prior, marker=marker)
    return still_closed


def retire_pr(
    remote: SnapshotRemote,
    *,
    number: int,
    closed: Callable[[], bool],
) -> bool:
    ref, state = pr_ref(number), _pr_state(number)
    for _ in range(ATTEMPTS):
        at = remote.refs(ref, state)
        prior = at.get(ref)
        if (
            remote.fetch_tips((prior,), at=at, watching=(ref, state))
            is _Fetch.REFS_MOVED
        ):
            continue
        marker = _marker(remote, status="closed")
        updates = _retirement_updates(number=number, marker=marker, at=at)
        closed_before = closed()
        if closed_before and not remote.replace_refs(at=at, updates=updates):
            continue
        return closed_before and _confirm_retirement(
            remote,
            number=number,
            prior=prior,
            marker=marker,
            closed=closed,
        )
    raise SnapshotTransportError(
        action=f"retire pull request {number} outcomes while refs keep changing"
    )
