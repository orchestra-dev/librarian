from base64 import b64encode
from enum import Enum, auto
from functools import partial
from os import environ
from pathlib import Path
from re import fullmatch
from secrets import token_hex
from shutil import which
from typing import Final, Protocol, final
lazy from collections.abc import Callable, Iterable, Iterator

from pygit2 import Commit, GitError, Oid, Repository
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
)
from std.command import Argv, Exited, executed
from std.record import stateful
from std.result import Err, Ok, catching, raised

from librarian.shell.infrastructure.notes.data import (
    ATTEMPTS,
    TOKENS,
    note_commit,
)
from librarian.shell.infrastructure.notes.snapshots import materialize
from librarian.shell.runtime import run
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
        merged: Callable[[], bool],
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
    ) -> bool: ...


@final
@stateful
class SnapshotRemote:
    repository: Repository
    remote: str
    environment: ProcessEnvironment
    replacing: ReplaceRefs | None = None

    def _git(self, *arguments: str) -> Exited:
        git = which("git")
        if git is None:
            raise SnapshotTransportError(action="find Git")
        return raised(
            Argv.of(git, f"--git-dir={self.repository.path}", *arguments)
            >> executed(
                cwd=Path(self.repository.workdir or self.repository.path),
                env=_environment(self.environment),
            )
            > run
        )

    def refs(self, *refs: str) -> OrderedMapping[str, Oid]:
        listed = self._git("ls-remote", "--refs", "--", self.remote, *refs)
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

    def publication_state(self) -> tuple[bool, Oid | None]:
        refs = self.refs(
            MAIN_BRANCH, MAIN_REF, MAIN_BACKUP, f"{PULLS}*", f"{LEASES}*"
        )
        return any(ref != MAIN_BRANCH for ref in refs), refs.get(MAIN_BRANCH)

    def pull_requests(self) -> Iterator[int]:
        refs = self.refs(f"{PULLS}*")
        return (_pull_number(ref) for ref in refs)

    def fetch_tips(
        self,
        tips: Iterable[Oid | None],
        *,
        at: OrderedMapping[str, Oid],
        watching: Iterable[str],
    ) -> FrozenList[Oid] | _Fetch:
        present = FrozenList.of(tip for tip in tips if tip is not None)
        if missing := FrozenList.of(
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
            if fetched.status != 0:
                watched = FrozenList.of(watching)
                after = self.refs(*watched)
                if any(after.get(ref) != at.get(ref) for ref in watched):
                    return _Fetch.REFS_MOVED
                _require(fetched, "fetch notes")
        return present

    def sources(
        self,
        number: int | None = None,
        *,
        included: Iterable[int] = (),
    ) -> FrozenList[Oid]:
        selected = (number, *included) if number is not None else included
        scoped = FrozenList.of(
            pr_ref(pr) for pr in FrozenOrderedSet.of(selected)
        )
        watching = (MAIN_REF, MAIN_BACKUP, *scoped)
        for _ in range(ATTEMPTS):
            at = self.refs(*watching)
            main = _main_baseline(at)
            sources = self.fetch_tips(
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
    ) -> bool:
        if self.replacing is not None:
            return self.replacing(self, at=at, updates=updates)
        return self.apply_ref_updates(at=at, updates=updates)

    def apply_ref_updates(
        self,
        *,
        at: OrderedMapping[str, Oid],
        updates: OrderedMapping[str, Oid | None],
    ) -> bool:
        leases = FrozenList.of(
            f"--force-with-lease={ref}:{at.get(ref, '')}" for ref in updates
        )
        refspecs = FrozenList.of(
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
        return pushed.status == 0 or self._confirm_push(
            pushed, at=at, updates=updates
        )

    def _confirm_push(
        self,
        pushed: Exited,
        *,
        at: OrderedMapping[str, Oid],
        updates: OrderedMapping[str, Oid | None],
    ) -> bool:
        after = self.refs(*updates)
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


def _restore_main(remote: SnapshotRemote, *, attempt: _MainAttempt) -> None:
    restored = (
        _fresh_copy(remote, source=attempt.backup)
        if not _without_baseline(remote, main=attempt.backup)
        else None
    )
    _ = remote.replace_refs(
        at=attempt.provisional(),
        updates=FrozenOrderedDict((MAIN_REF, restored), (MAIN_BACKUP, None)),
    )


def _stable_plan(plan: SnapshotPlan) -> SnapshotPlan:
    return SnapshotPlan(
        revision=plan.revision,
        keys=FrozenList.of(plan.keys),
        observations=FrozenList.of(plan.observations),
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
    updates: OrderedMapping[str, Oid | None],
) -> bool | None:
    new_updates: FrozenOrderedDict[str, Oid | None] = (
        FrozenOrderedDict.of_pairs(attempt.provisional().items())
    )
    if not remote.replace_refs(
        at=attempt.at,
        updates=new_updates,
    ):
        return None
    finalized = _finalize_main(
        remote, attempt=attempt, accepted=accepted, updates=updates
    )
    if finalized != Ok(True):
        _restore_main(remote, attempt=attempt)
    return raised(finalized)


@catching(Exception)
def _finalize_main(
    remote: SnapshotRemote,
    *,
    attempt: _MainAttempt,
    accepted: Callable[[], bool],
    updates: OrderedMapping[str, Oid | None],
) -> bool | None:
    return accepted() and (
        remote.replace_refs(
            at=attempt.published(),
            updates=FrozenOrderedDict.of(updates)
            | FrozenOrderedDict(
                (MAIN_REF, _fresh_copy(remote, source=attempt.candidate)),
                (MAIN_BACKUP, None),
            ),
        )
        or None
    )


def _publish_main_once(
    remote: SnapshotRemote,
    *,
    plan: SnapshotPlan,
    promotion: Promotion | None,
    accepted: Callable[[], bool],
) -> bool | None:
    scope = (
        (pr_ref(promotion.number), _pr_state(promotion.number))
        if promotion is not None
        else ()
    )
    watching = (MAIN_REF, MAIN_BACKUP, *scope)
    at = remote.refs(*watching)
    baseline = _main_baseline(at)
    pr = at.get(pr_ref(promotion.number)) if promotion is not None else None
    if (
        remote.fetch_tips((baseline, pr), at=at, watching=watching)
        is _Fetch.REFS_MOVED
    ):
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
    return accepted() and _finish_main(
        remote, attempt=attempt, accepted=accepted, updates=updates
    )


def publish_main(
    remote: SnapshotRemote,
    *,
    plan: SnapshotPlan,
    current: Callable[[], Oid | None],
    promotion: Promotion | None = None,
) -> bool:
    stable_plan = _stable_plan(plan)
    accepted = partial(
        _still_current, stable_plan, current=current, promotion=promotion
    )
    for _ in range(ATTEMPTS):
        finished = _publish_main_once(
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
        updates = FrozenOrderedDict((ref, restore), (state, marker))
        if remote.replace_refs(at=at, updates=updates):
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
    checked = _pr_state_after_push(current=current, merged=merged)
    match checked:
        case Err():
            restore(restore=publication.prior)
            raise checked.error
        case _:
            pass
    after, closed = checked.value
    if after != publication.revision:
        restore(restore=None if closed else publication.prior)
    return after == publication.revision


@catching(Exception)
def _pr_state_after_push(
    *,
    current: Callable[[], Oid | None],
    merged: Callable[[], bool] | None,
) -> tuple[Oid | None, bool]:
    after = current()
    return after, after is None and not (merged is not None and merged())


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
        updates = FrozenOrderedDict[str, Oid | None](
            (ref, candidate), (state, _marker(remote, status="open"))
        )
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
    remote: SnapshotRemote,
    *,
    number: int,
    prior: Oid | None,
    marker: Oid,
) -> None:
    if prior is None:
        return
    state = _pr_state(number)
    _ = remote.replace_refs(
        at=FrozenOrderedDict((state, marker)),
        updates=FrozenOrderedDict(
            (pr_ref(number), prior), (state, _marker(remote, status="restored"))
        ),
    )


def _confirm_retirement(
    remote: SnapshotRemote,
    *,
    number: int,
    prior: Oid | None,
    marker: Oid,
    closed: Callable[[], bool],
) -> bool:
    checked = catching(Exception)(closed)()
    if checked != Ok(True):
        _restore_retired_pr(remote, number=number, prior=prior, marker=marker)
    return raised(checked)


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
