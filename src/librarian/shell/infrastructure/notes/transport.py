from base64 import b64encode
from enum import Enum, auto
from functools import partial
from os import environ
from pathlib import Path
from re import fullmatch
from secrets import token_hex
from shutil import which
from typing import Final, Protocol, final
lazy from collections.abc import Iterable, Iterator

from pygit2 import Commit, GitError, Oid, Repository
from std import effect
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
)
from std.command import Argv, Exited, executed
from std.effect import do
from std.record import stateful
from std.result import Err, catching
lazy from std.effect import Effect, Environment, Steps

from librarian.shell.infrastructure.notes.data import (
    ATTEMPTS,
    TOKENS,
    note_commit,
)
from librarian.shell.infrastructure.notes.snapshots import materialize
lazy from librarian.core.keys import Key
lazy from librarian.shell.process_environment import ProcessEnvironment

MAIN_BRANCH: Final = "refs/heads/main"
PULLS: Final = "refs/notes/librarian-outcomes-pr/"
LEASES: Final = "refs/librarian/outcome-leases/"
MAIN_REF: Final = "refs/notes/librarian-outcomes-main"
MAIN_BACKUP: Final = "refs/notes/librarian-outcomes-main-pending"
NO_PREVIOUS_MAIN: Final = "No previous main outcomes"
LEASE_SLOTS: Final = 64


def pr_ref(number: int) -> str:
    return f"{PULLS}{number}"


def _pull_number(ref: str) -> int:
    if found := fullmatch(rf"{PULLS}([1-9][0-9]*)", ref):
        return int(found.group(1))
    raise SnapshotTransportError(action="parse pull request outcome ref")


def _pr_state(number: int) -> str:
    return f"{LEASES}{number % LEASE_SLOTS}"


def _environment(
    environment: ProcessEnvironment,
) -> FrozenOrderedDict[str, str]:
    variables = (
        FrozenOrderedDict.of(environ)
        | FrozenOrderedDict.of_pairs(environment.items())
        | FrozenOrderedDict(("GIT_TERMINAL_PROMPT", "0"))
    )
    token = next(
        (value for name in TOKENS if (value := variables.get(name))), None
    )
    if token is None:
        return variables
    credential = b64encode(f"x-access-token:{token}".encode()).decode()
    start = int(variables.get("GIT_CONFIG_COUNT", "0"))
    headers = FrozenOrderedDict.of_pairs(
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
        | FrozenOrderedDict(("GIT_CONFIG_COUNT", str(start + 2)))
    )


@final
class SnapshotTransportError(OSError):
    def __init__(self, action: str, *, exit_code: int | None = None) -> None:
        status = f" (git exit {exit_code})" if exit_code is not None else ""
        super().__init__(f"Could not {action}{status}")


@final
@stateful
class SnapshotPlan:
    revision: Oid
    keys: Iterable[Key]
    observations: Iterable[Oid]


@final
class Promotion:
    def __init__(
        self,
        *,
        number: int,
        keys: Iterable[Key],
        merged: Effect[bool, Exception, Environment],
    ) -> None:
        self.number = number
        self.keys = FrozenList.of(keys)
        self.merged = merged


class _Fetch(Enum):
    REFS_MOVED = auto()


class ReplaceRefs(Protocol):
    def __call__(
        self,
        remote: SnapshotRemote,
        *,
        at: OrderedMapping[str, Oid],
        updates: OrderedMapping[str, Oid | None],
    ) -> Effect[bool, OSError, Environment]: ...


@final
@stateful
class SnapshotRemote:
    repository: Repository
    remote: str
    environment: ProcessEnvironment
    replacing: ReplaceRefs | None = None

    def _git(self, *arguments: str) -> Effect[Exited, OSError, Environment]:
        git = which("git")
        if git is None:
            raise SnapshotTransportError(action="find Git")
        return Argv(
            git, f"--git-dir={self.repository.path}", *arguments
        ) >> executed(
            cwd=Path(self.repository.workdir or self.repository.path),
            env=_environment(self.environment),
        )

    @do
    def refs(
        self,
        *refs: str,
    ) -> Steps[OrderedMapping[str, Oid], OSError, Environment]:
        listed = yield from self._git(
            "ls-remote", "--refs", "--", self.remote, *refs
        )
        _require(listed, "read note refs")
        advertised = _parsed_refs(listed.stdout.decode())
        match advertised:
            case Err():
                raise SnapshotTransportError(
                    action="parse advertised note refs"
                ) from advertised.error
            case _:
                pass
        return advertised.value

    @do
    def publication_state(
        self,
    ) -> Steps[tuple[bool, Oid | None], OSError, Environment]:
        refs = yield from self.refs(
            MAIN_BRANCH, MAIN_REF, MAIN_BACKUP, f"{PULLS}*", f"{LEASES}*"
        )
        return any(ref != MAIN_BRANCH for ref in refs), refs.get(MAIN_BRANCH)

    @do
    def pull_requests(self) -> Steps[Iterator[int], OSError, Environment]:
        refs = yield from self.refs(f"{PULLS}*")
        return (_pull_number(ref) for ref in refs)

    @do
    def fetch_tips(
        self,
        tips: Iterable[Oid | None],
        *,
        at: OrderedMapping[str, Oid],
        watching: Iterable[str],
    ) -> Steps[FrozenList[Oid] | _Fetch, OSError, Environment]:
        present = FrozenList.of(tip for tip in tips if tip is not None)
        if missing := FrozenList.of(
            str(tip) for tip in present if self.repository.get(tip) is None
        ):
            fetched = yield from self._git(
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                "--",
                self.remote,
                *missing,
            )
            if fetched.status != 0:
                watched = FrozenList.of(watching)
                after = yield from self.refs(*watched)
                if any(after.get(ref) != at.get(ref) for ref in watched):
                    return _Fetch.REFS_MOVED
                _require(fetched, "fetch notes")
        return present

    @do
    def sources(
        self,
        number: int | None = None,
        *,
        included: Iterable[int] = (),
    ) -> Steps[FrozenList[Oid], OSError, Environment]:
        selected = (number, *included) if number is not None else included
        scoped = FrozenList.of(
            pr_ref(pr) for pr in FrozenOrderedSet.of(selected)
        )
        watching = (MAIN_REF, MAIN_BACKUP, *scoped)
        for _ in range(ATTEMPTS):
            at = yield from self.refs(*watching)
            main = _main_baseline(at)
            sources = yield from self.fetch_tips(
                (main, *(at.get(ref) for ref in scoped)),
                at=at,
                watching=watching,
            )
            match sources:
                case FrozenList():
                    return (
                        FrozenList()
                        if _without_baseline(self, main=main)
                        else sources
                    )
                case _:
                    pass
        raise SnapshotTransportError(
            action="fetch while outcome refs keep changing"
        )

    def replace_refs(
        self,
        *,
        at: OrderedMapping[str, Oid],
        updates: OrderedMapping[str, Oid | None],
    ) -> Effect[bool, OSError, Environment]:
        if self.replacing is not None:
            return self.replacing(self, at=at, updates=updates)
        return self.apply_ref_updates(at=at, updates=updates)

    @do
    def apply_ref_updates(
        self,
        *,
        at: OrderedMapping[str, Oid],
        updates: OrderedMapping[str, Oid | None],
    ) -> Steps[bool, OSError, Environment]:
        leases = FrozenList.of(
            f"--force-with-lease={ref}:{at.get(ref, '')}" for ref in updates
        )
        refspecs = FrozenList.of(
            f"{tip or ''}:{ref}" for ref, tip in updates.items()
        )
        pushed = yield from self._git(
            "push",
            "--atomic",
            "--porcelain",
            *leases,
            "--",
            self.remote,
            *refspecs,
        )
        return pushed.status == 0 or (
            yield from self._confirm_push(pushed, at=at, updates=updates)
        )

    @do
    def _confirm_push(
        self,
        pushed: Exited,
        *,
        at: OrderedMapping[str, Oid],
        updates: OrderedMapping[str, Oid | None],
    ) -> Steps[bool, OSError, Environment]:
        after = yield from self.refs(*updates)
        published = all(after.get(ref) == tip for ref, tip in updates.items())
        if not published and all(
            after.get(ref) == at.get(ref) for ref in updates
        ):
            _require(pushed, "publish notes")
        return published


@catching(GitError, ValueError)
def _parsed_refs(text: str) -> OrderedMapping[str, Oid]:
    return FrozenOrderedDict.of_pairs(
        (ref, Oid(hex=oid))
        for line in text.splitlines()
        for oid, ref in (line.split("\t"),)
    )


def _require(result: Exited, action: str) -> None:
    if result.status != 0:
        raise SnapshotTransportError(action, exit_code=result.status)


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


def _marker(remote: SnapshotRemote, *, status: str) -> Oid:
    repository = remote.repository
    tree = repository.TreeBuilder().write()
    return note_commit(
        repository,
        message=f"Pull request {status}\n\n{token_hex(16)}",
        tree=tree,
    )


def _retirement_updates(
    *,
    number: int,
    marker: Oid,
    at: OrderedMapping[str, Oid],
) -> FrozenOrderedDict[str, Oid | None]:
    ref = pr_ref(number)
    deletion = ((ref, None),) if ref in at else ()
    return FrozenOrderedDict((_pr_state(number), marker), *deletion)


def _main_baseline(at: OrderedMapping[str, Oid]) -> Oid | None:
    return at.get(MAIN_BACKUP) or at.get(MAIN_REF)


@catching(GitError, TypeError, ValueError)
def _find_snapshot(repository: Repository, oid: Oid) -> Commit | None:
    obj = repository.get(oid)
    return obj.peel(Commit) if obj is not None else None


def _snapshot_commit(repository: Repository, oid: Oid) -> Commit:
    found = _find_snapshot(repository, oid)
    match found:
        case Err():
            raise SnapshotTransportError(
                action=f"read outcome snapshot {oid}"
            ) from found.error
        case _:
            pass
    match found.value:
        case None:
            raise SnapshotTransportError(action=f"find outcome snapshot {oid}")
        case commit:
            return commit


def _without_baseline(remote: SnapshotRemote, *, main: Oid | None) -> bool:
    return main is None or _snapshot_commit(
        remote.repository, main
    ).message.startswith(f"{NO_PREVIOUS_MAIN}\n")


def _fresh_copy(remote: SnapshotRemote, *, source: Oid | None) -> Oid:
    repo = remote.repository
    if source is None:
        description = NO_PREVIOUS_MAIN
        tree = repo.TreeBuilder().write()
    else:
        commit = _snapshot_commit(repo, source)
        description, _, _ = commit.message.partition("\n")
        tree = commit.tree_id
    return note_commit(
        repo, message=f"{description}\n\n{token_hex(16)}", tree=tree
    )


@final
@stateful
class _MainAttempt:
    at: OrderedMapping[str, Oid]
    candidate: Oid
    backup: Oid

    def provisional(self) -> FrozenOrderedDict[str, Oid]:
        return FrozenOrderedDict(
            (MAIN_REF, self.candidate), (MAIN_BACKUP, self.backup)
        )

    def published(self) -> FrozenOrderedDict[str, Oid]:
        return FrozenOrderedDict.of(self.at) | self.provisional()


def _candidate(
    remote: SnapshotRemote,
    *,
    plan: SnapshotPlan,
    at: OrderedMapping[str, Oid],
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


@do
def _restore_main(
    remote: SnapshotRemote,
    *,
    attempt: _MainAttempt,
) -> Steps[None, OSError, Environment]:
    restored = (
        _fresh_copy(remote, source=attempt.backup)
        if not _without_baseline(remote, main=attempt.backup)
        else None
    )
    _ = yield from remote.replace_refs(
        at=attempt.provisional(),
        updates=FrozenOrderedDict((MAIN_REF, restored), (MAIN_BACKUP, None)),
    )


def _stable_plan(plan: SnapshotPlan) -> SnapshotPlan:
    return SnapshotPlan(
        revision=plan.revision,
        keys=FrozenList.of(plan.keys),
        observations=FrozenList.of(plan.observations),
    )


@do
def _still_current(
    plan: SnapshotPlan,
    *,
    current: Effect[Oid | None, Exception, Environment],
    promotion: Promotion | None,
) -> Steps[bool, Exception, Environment]:
    if promotion is not None and not (yield from promotion.merged):
        return False
    return (yield from current) == plan.revision


@do
def _finish_main(
    remote: SnapshotRemote,
    *,
    attempt: _MainAttempt,
    accepted: Effect[bool, Exception, Environment],
    updates: OrderedMapping[str, Oid | None],
) -> Steps[bool | None, Exception, Environment]:
    new_updates: FrozenOrderedDict[str, Oid | None] = (
        FrozenOrderedDict.of_pairs(attempt.provisional().items())
    )
    provisional = remote.replace_refs(at=attempt.at, updates=new_updates)
    if not (yield from provisional):
        return None
    finalizing = _finalize_main(
        remote, attempt=attempt, accepted=accepted, updates=updates
    )
    match (yield from finalizing.merged()):
        case Exception() as error:
            yield from _restore_main(remote, attempt=attempt)
            failed = yield from Err(error)
            return failed
        case True:
            return True
        case unfinished:
            yield from _restore_main(remote, attempt=attempt)
            return unfinished


@effect.catching(Exception)
@do
def _finalize_main(
    remote: SnapshotRemote,
    *,
    attempt: _MainAttempt,
    accepted: Effect[bool, Exception, Environment],
    updates: OrderedMapping[str, Oid | None],
) -> Steps[bool | None, Exception, Environment]:
    replacing = remote.replace_refs(
        at=attempt.published(),
        updates=FrozenOrderedDict.of(updates)
        | FrozenOrderedDict(
            (MAIN_REF, _fresh_copy(remote, source=attempt.candidate)),
            (MAIN_BACKUP, None),
        ),
    )
    return (yield from accepted) and ((yield from replacing) or None)


@do
def _publish_main_once(
    remote: SnapshotRemote,
    *,
    plan: SnapshotPlan,
    promotion: Promotion | None,
    accepted: Effect[bool, Exception, Environment],
) -> Steps[bool | None, Exception, Environment]:
    scope = (
        (pr_ref(promotion.number), _pr_state(promotion.number))
        if promotion is not None
        else ()
    )
    watching = (MAIN_REF, MAIN_BACKUP, *scope)
    at = yield from remote.refs(*watching)
    baseline = _main_baseline(at)
    pr = at.get(pr_ref(promotion.number)) if promotion is not None else None
    fetched = yield from remote.fetch_tips(
        (baseline, pr), at=at, watching=watching
    )
    if fetched is _Fetch.REFS_MOVED:
        return None
    candidate = _candidate(
        remote,
        plan=plan,
        at=at,
        sources=(baseline,) if baseline is not None else (),
        promotion=promotion,
    )
    attempt = _MainAttempt(
        at=at,
        candidate=candidate,
        backup=_fresh_copy(remote, source=baseline),
    )
    updates = (
        _retirement_updates(
            number=promotion.number,
            marker=_marker(remote, status="closed"),
            at=at,
        )
        if promotion is not None
        else FrozenOrderedDict[str, Oid | None]()
    )
    finishing = _finish_main(
        remote, attempt=attempt, accepted=accepted, updates=updates
    )
    return (yield from accepted) and (yield from finishing)


@do
def publish_main(
    remote: SnapshotRemote,
    *,
    plan: SnapshotPlan,
    current: Effect[Oid | None, Exception, Environment],
    promotion: Promotion | None = None,
) -> Steps[bool, Exception, Environment]:
    stable_plan = _stable_plan(plan)
    accepted = _still_current(stable_plan, current=current, promotion=promotion)
    for _ in range(ATTEMPTS):
        finished = yield from _publish_main_once(
            remote,
            plan=stable_plan,
            promotion=promotion,
            accepted=accepted,
        )
        if finished is not None:
            return finished
    raise SnapshotTransportError(
        action="publish main outcomes while refs keep changing"
    )


@do
def _reconcile_pr(
    remote: SnapshotRemote,
    *,
    number: int,
    published: Oid,
    restore: Oid | None,
) -> Steps[None, OSError, Environment]:
    ref, state = pr_ref(number), _pr_state(number)
    for _ in range(ATTEMPTS):
        at = yield from remote.refs(ref, state)
        if at.get(ref) != published:
            return
        marker = _marker(
            remote, status="restored" if restore is not None else "closed"
        )
        updates = FrozenOrderedDict((ref, restore), (state, marker))
        if (yield from remote.replace_refs(at=at, updates=updates)):
            return
    raise SnapshotTransportError(
        action=f"reconcile pull request {number} outcomes while refs keep changing"
    )


@final
@stateful
class _PublishedPR:
    number: int
    candidate: Oid
    prior: Oid | None
    revision: Oid


@do
def _confirm_pr(
    remote: SnapshotRemote,
    *,
    publication: _PublishedPR,
    current: Effect[Oid | None, Exception, Environment],
    merged: Effect[bool, Exception, Environment] | None,
) -> Steps[bool, Exception, Environment]:
    restore = partial(
        _reconcile_pr,
        remote,
        number=publication.number,
        published=publication.candidate,
    )
    checking = _pr_state_after_push(current=current, merged=merged)
    match (yield from checking.merged()):
        case Exception() as error:
            yield from restore(restore=publication.prior)
            failed = yield from Err(error)
            return failed
        case after, closed:
            pass
    if after != publication.revision:
        yield from restore(restore=None if closed else publication.prior)
    return after == publication.revision


@effect.catching(Exception)
@do
def _pr_state_after_push(
    *,
    current: Effect[Oid | None, Exception, Environment],
    merged: Effect[bool, Exception, Environment] | None,
) -> Steps[tuple[Oid | None, bool], Exception, Environment]:
    after = yield from current
    if after is not None:
        return after, False
    was_merged = merged is not None and (yield from merged)
    return None, not was_merged


@do
def _checked_pr(
    remote: SnapshotRemote,
    *,
    number: int,
    plan: SnapshotPlan,
    current: Effect[Oid | None, Exception, Environment],
    merged: Effect[bool, Exception, Environment] | None,
) -> Steps[bool, Exception, Environment]:
    ref, state = pr_ref(number), _pr_state(number)
    for _ in range(ATTEMPTS):
        at = yield from remote.refs(ref, state)
        prior = at.get(ref)
        sources = yield from remote.fetch_tips(
            (prior,), at=at, watching=(ref, state)
        )
        if sources is _Fetch.REFS_MOVED:
            continue
        candidate = _snapshot(
            remote,
            keys=plan.keys,
            sources=(*sources, *plan.observations),
            revision=plan.revision,
        )
        updates = FrozenOrderedDict[str, Oid | None](
            (ref, candidate), (state, _marker(remote, status="open"))
        )
        if (yield from current) != plan.revision:
            return False
        if not (yield from remote.replace_refs(at=at, updates=updates)):
            continue
        confirmed = yield from _confirm_pr(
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
        return confirmed
    raise SnapshotTransportError(
        action=f"publish pull request {number} outcomes while refs keep changing"
    )


def publish_pr(
    remote: SnapshotRemote,
    *,
    number: int,
    plan: SnapshotPlan,
    current: Effect[Oid | None, Exception, Environment],
    merged: Effect[bool, Exception, Environment] | None = None,
) -> Effect[bool, Exception, Environment]:
    return _checked_pr(
        remote,
        number=number,
        plan=_stable_plan(plan),
        current=current,
        merged=merged,
    )


@do
def _restore_retired_pr(
    remote: SnapshotRemote,
    *,
    number: int,
    prior: Oid | None,
    marker: Oid,
) -> Steps[None, OSError, Environment]:
    if prior is None:
        return
    state = _pr_state(number)
    _ = yield from remote.replace_refs(
        at=FrozenOrderedDict((state, marker)),
        updates=FrozenOrderedDict(
            (pr_ref(number), prior), (state, _marker(remote, status="restored"))
        ),
    )


@effect.catching(Exception)
def _answered(
    asked: Effect[bool, Exception, Environment],
) -> Effect[bool, Exception, Environment]:
    return asked


@do
def _confirm_retirement(
    remote: SnapshotRemote,
    *,
    number: int,
    prior: Oid | None,
    marker: Oid,
    closed: Effect[bool, Exception, Environment],
) -> Steps[bool, Exception, Environment]:
    checked = yield from _answered(closed).merged()
    if checked is not True:
        yield from _restore_retired_pr(
            remote, number=number, prior=prior, marker=marker
        )
    match checked:
        case Exception():
            failed = yield from Err(checked)
            return failed
        case _:
            return checked


@do
def retire_pr(
    remote: SnapshotRemote,
    *,
    number: int,
    closed: Effect[bool, Exception, Environment],
) -> Steps[bool, Exception, Environment]:
    ref, state = pr_ref(number), _pr_state(number)
    for _ in range(ATTEMPTS):
        at = yield from remote.refs(ref, state)
        prior = at.get(ref)
        fetched = yield from remote.fetch_tips(
            (prior,), at=at, watching=(ref, state)
        )
        if fetched is _Fetch.REFS_MOVED:
            continue
        marker = _marker(remote, status="closed")
        updates = _retirement_updates(number=number, marker=marker, at=at)
        closed_before = yield from closed
        replacing = remote.replace_refs(at=at, updates=updates)
        if closed_before and not (yield from replacing):
            continue
        confirming = _confirm_retirement(
            remote,
            number=number,
            prior=prior,
            marker=marker,
            closed=closed,
        )
        return closed_before and (yield from confirming)
    raise SnapshotTransportError(
        action=f"retire pull request {number} outcomes while refs keep changing"
    )
