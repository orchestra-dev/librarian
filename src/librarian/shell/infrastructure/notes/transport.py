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

from pygit2 import Commit, Oid, Repository
from std.collections import FrozenList
from std.record import record

from librarian.shell.infrastructure.notes.data import ATTEMPTS, RECORDER, TOKENS
from librarian.shell.infrastructure.notes.snapshots import materialize
lazy from librarian.core.keys import Key

MAIN_REF: Final = "refs/notes/librarian-outcomes-main"
# While main is awaiting its post-push authority check, this ref keeps the
# preceding stable snapshot readable and reachable even if the writer exits.
MAIN_BACKUP: Final = "refs/notes/librarian-outcomes-main-pending"
NO_PREVIOUS_MAIN: Final = "No previous main outcomes"
LEGACY_REF: Final = "refs/notes/librarian-outcomes"
LEASE_SLOTS: Final = 64


def pr_ref(number: int) -> str:
    return f"refs/notes/librarian-outcomes-pr/{number}"


def _pr_state(number: int) -> str:
    # A lease must change even when retiring an absent PR. Sharing slots keeps
    # the number of markers bounded without reusing a lease after retirement.
    return f"refs/librarian/outcome-leases/{number % LEASE_SLOTS}"


def _environment(environment: Mapping[str, str]) -> dict[str, str]:
    variables = dict(environ) | dict(environment)
    variables["GIT_TERMINAL_PROMPT"] = "0"
    token = next(
        (variables[name] for name in TOKENS if variables.get(name)), None
    )
    if token is None:
        return variables
    credential = b64encode(f"x-access-token:{token}".encode()).decode()
    start = int(variables.get("GIT_CONFIG_COUNT", "0"))
    for index, value in enumerate(
        ("", f"Authorization: Basic {credential}"), start
    ):
        variables[f"GIT_CONFIG_KEY_{index}"] = (
            "http.https://github.com/.extraHeader"
        )
        variables[f"GIT_CONFIG_VALUE_{index}"] = value
    variables["GIT_CONFIG_COUNT"] = str(start + 2)
    return variables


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

    def refs(self, *refs: str) -> dict[str, Oid]:
        listed = self._git("ls-remote", "--refs", "--", self.remote, *refs)
        _require(listed, "read outcome refs")
        return {
            ref: Oid(hex=oid)
            for line in listed.stdout.splitlines()
            for oid, ref in (line.split("\t"),)
        }

    def fetch_tips(
        self,
        tips: Iterable[Oid | None],
        *,
        at: Mapping[str, Oid],
        watching: Sequence[str],
    ) -> FrozenList[Oid] | None:
        present = FrozenList(tip for tip in tips if tip is not None)
        missing = FrozenList(
            str(tip) for tip in present if self.repository.get(tip) is None
        )
        if missing:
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
                    return None
                _require(fetched, "fetch outcome snapshots")
        return present

    def sources(
        self, number: int | None = None, *, included: Iterable[int] = ()
    ) -> FrozenList[Oid]:
        scoped = FrozenList(pr_ref(pr) for pr in dict.fromkeys(included))
        if number is not None and pr_ref(number) not in scoped:
            scoped = FrozenList((pr_ref(number), *scoped))
        watching = (MAIN_REF, MAIN_BACKUP, *scoped)
        for _ in range(ATTEMPTS):
            at = self.refs(*watching)
            main = _main_baseline(at)
            sources = self.fetch_tips(
                (main, *(at.get(ref) for ref in scoped)),
                at=at,
                watching=watching,
            )
            if sources is None:
                continue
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
        if pushed.returncode == 0:
            return True
        after = self.refs(*updates)
        if all(after.get(ref) == tip for ref, tip in updates.items()):
            return True
        if any(after.get(ref) != at.get(ref) for ref in updates):
            return False
        _require(pushed, "publish outcome snapshots")
        return False


def _require(result: CompletedProcess[str], action: str) -> None:
    if result.returncode != 0:
        # Git diagnostics may include a remote URL or authentication headers.
        raise SnapshotTransportError(action, exit_code=result.returncode)


def _snapshot(
    remote: SnapshotRemote,
    *,
    keys: Iterable[Key],
    sources: Iterable[Oid],
    revision: Oid,
) -> Oid:
    # Distinct publications have distinct leases even if their trees match.
    return materialize(
        remote.repository,
        keys=keys,
        sources=sources,
        message=f"Outcomes for {revision}\n\n{token_hex(16)}",
    )


def _marker(remote: SnapshotRemote, *, status: str) -> Oid:
    repository = remote.repository
    return repository.create_commit(
        None,
        RECORDER,
        RECORDER,
        f"Pull request {status}\n\n{token_hex(16)}",
        repository.TreeBuilder().write(),
        [],
    )


def _promotion_updates(
    remote: SnapshotRemote,
    *,
    promotion: Promotion | None,
    at: Mapping[str, Oid],
) -> dict[str, Oid | None]:
    if promotion is None:
        return {}
    ref = pr_ref(promotion.number)
    updates: dict[str, Oid | None] = {
        _pr_state(promotion.number): _marker(remote, status="closed")
    }
    if ref in at:
        updates[ref] = None
    return updates


def _main_baseline(at: Mapping[str, Oid]) -> Oid | None:
    return at.get(MAIN_BACKUP) or at.get(MAIN_REF)


def _without_baseline(remote: SnapshotRemote, *, main: Oid | None) -> bool:
    if main is None:
        return True
    commit = remote.repository[main].peel(Commit)
    return commit.message.partition("\n")[0] == NO_PREVIOUS_MAIN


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
) -> dict[str, Oid | None]:
    updates = _promotion_updates(remote, promotion=promotion, at=at)
    if migration is Migration.RETIRE_LEGACY and LEGACY_REF in at:
        updates[LEGACY_REF] = None
    return updates


def _fresh_copy(remote: SnapshotRemote, *, source: Oid | None) -> Oid:
    repo = remote.repository
    if source is None:
        description = NO_PREVIOUS_MAIN
        tree = repo.TreeBuilder().write()
    else:
        commit = repo[source].peel(Commit)
        description = commit.message.partition("\n")[0]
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

    def published(self) -> dict[str, Oid]:
        return dict(self.at) | {
            MAIN_REF: self.candidate,
            MAIN_BACKUP: self.backup,
        }


def _candidate(
    remote: SnapshotRemote,
    *,
    plan: SnapshotPlan,
    at: Mapping[str, Oid],
    sources: Iterable[Oid],
    promotion: Promotion | None,
) -> Oid:
    pr = at.get(pr_ref(promotion.number)) if promotion is not None else None
    if pr is not None and promotion is not None:
        matching_merge = materialize(
            remote.repository, keys=promotion.keys, sources=(pr,)
        )
        sources = (*sources, matching_merge)
    return _snapshot(
        remote,
        keys=plan.keys,
        sources=(*sources, *plan.observations),
        revision=plan.revision,
    )


def _restore_main(remote: SnapshotRemote, *, attempt: _MainAttempt) -> None:
    at = {MAIN_REF: attempt.candidate, MAIN_BACKUP: attempt.backup}
    restored = None
    if not _without_baseline(remote, main=attempt.backup):
        restored = _fresh_copy(remote, source=attempt.backup)
    _ = remote.replace_refs(
        at=at, updates={MAIN_REF: restored, MAIN_BACKUP: None}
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
    # Keep the PR/legacy source reachable until main has passed its authority
    # check. Finalization leases the scoped refs as well as the provisional tips.
    if not remote.replace_refs(
        at=attempt.at,
        updates={MAIN_REF: attempt.candidate, MAIN_BACKUP: attempt.backup},
    ):
        return None
    try:
        valid = accepted()
        if valid:
            finalized = dict(updates) | {
                MAIN_REF: _fresh_copy(remote, source=attempt.candidate),
                MAIN_BACKUP: None,
            }
            if remote.replace_refs(at=attempt.published(), updates=finalized):
                return True
    except Exception:
        _restore_main(remote, attempt=attempt)
        raise
    _restore_main(remote, attempt=attempt)
    return None if valid else False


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
    scope = (
        ()
        if promotion is None
        else (pr_ref(promotion.number), _pr_state(promotion.number))
    )
    watching = (MAIN_REF, MAIN_BACKUP, LEGACY_REF, *scope)
    accepted = partial(
        _still_current, stable_plan, current=current, promotion=promotion
    )
    for _ in range(ATTEMPTS):
        at = remote.refs(*watching)
        baseline = _main_baseline(at)
        legacy = at.get(LEGACY_REF) if migration is not None else None
        pr = at.get(scope[0]) if scope else None
        if (
            remote.fetch_tips((baseline, legacy, pr), at=at, watching=watching)
            is None
        ):
            continue
        _check_migrated(remote, at=at, migration=migration)
        candidate = _candidate(
            remote,
            plan=stable_plan,
            at=at,
            sources=(tip for tip in (baseline, legacy) if tip is not None),
            promotion=promotion,
        )
        if not accepted():
            return False
        attempt = _MainAttempt(
            at=at,
            candidate=candidate,
            backup=_fresh_copy(remote, source=baseline),
        )
        updates = _main_updates(
            remote, promotion=promotion, migration=migration, at=at
        )
        finished = _finish_main(
            remote, attempt=attempt, accepted=accepted, updates=updates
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
        updates = {
            ref: restore,
            state: _marker(
                remote, status="restored" if restore is not None else "closed"
            ),
        }
        if remote.replace_refs(at=at, updates=updates):
            return
    raise SnapshotTransportError(
        action=f"reconcile pull request {number} outcomes while refs keep changing"
    )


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
        if sources is None:
            continue
        candidate = _snapshot(
            remote,
            keys=plan.keys,
            sources=(*sources, *plan.observations),
            revision=plan.revision,
        )
        updates = {ref: candidate, state: _marker(remote, status="open")}
        if current() != plan.revision:
            return False
        if not remote.replace_refs(at=at, updates=updates):
            continue
        try:
            after = current()
            closed = after is None and not (merged is not None and merged())
        except Exception:
            _reconcile_pr(
                remote, number=number, published=candidate, restore=prior
            )
            raise
        if after == plan.revision:
            return True
        _reconcile_pr(
            remote,
            number=number,
            published=candidate,
            restore=None if closed else prior,
        )
        return False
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
        at={state: marker},
        updates={
            pr_ref(number): prior,
            state: _marker(remote, status="restored"),
        },
    )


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
        if remote.fetch_tips((prior,), at=at, watching=(ref, state)) is None:
            continue
        marker = _marker(remote, status="closed")
        updates: dict[str, Oid | None] = {state: marker}
        if prior is not None:
            updates[ref] = None
        if not closed():
            return False
        if not remote.replace_refs(at=at, updates=updates):
            continue
        try:
            if closed():
                return True
        except Exception:
            _restore_retired_pr(
                remote, number=number, prior=prior, marker=marker
            )
            raise
        _restore_retired_pr(remote, number=number, prior=prior, marker=marker)
        return False
    raise SnapshotTransportError(
        action=f"retire pull request {number} outcomes while refs keep changing"
    )
