from base64 import b64encode
from enum import Enum, auto
from os import environ
from secrets import token_hex
from shutil import which
from subprocess import CompletedProcess, run
from typing import Final, final
lazy from collections.abc import Callable, Iterable, Mapping

from pygit2 import Oid, Repository
from std.record import record

from librarian.shell.infrastructure.notes.data import ATTEMPTS, RECORDER, TOKENS
from librarian.shell.infrastructure.notes.snapshots import materialize
lazy from librarian.core.keys import Key

MAIN_REF: Final = "refs/notes/librarian-outcomes-main"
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
        watching: tuple[str, ...],
    ) -> tuple[Oid, ...] | None:
        present = tuple(tip for tip in tips if tip is not None)
        missing = tuple(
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
    ) -> tuple[Oid, ...]:
        scoped = tuple(pr_ref(pr) for pr in dict.fromkeys(included))
        if number is not None and pr_ref(number) not in scoped:
            scoped = (pr_ref(number), *scoped)
        watching = (MAIN_REF, *scoped)
        for _ in range(ATTEMPTS):
            at = self.refs(*watching)
            if MAIN_REF not in at:
                raise SnapshotTransportError(
                    action="read a main outcome snapshot before migration"
                )
            sources = self.fetch_tips(
                (at.get(ref) for ref in watching), at=at, watching=watching
            )
            if sources is not None:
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
        leases = tuple(
            f"--force-with-lease={ref}:{at.get(ref, '')}" for ref in updates
        )
        refspecs = tuple(f"{tip or ''}:{ref}" for ref, tip in updates.items())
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


def _main_sources(
    at: Mapping[str, Oid], *, migration: Migration | None
) -> tuple[Oid | None, ...]:
    main = at.get(MAIN_REF)
    legacy = at.get(LEGACY_REF)
    if migration is not None:
        return main, legacy
    if main is None and legacy is not None:
        raise SnapshotTransportError(
            action="publish main outcomes before migrating the legacy ref"
        )
    return (main,)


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
    wanted, observed = tuple(plan.keys), tuple(plan.observations)
    scoped = (
        ()
        if promotion is None
        else (pr_ref(promotion.number), _pr_state(promotion.number))
    )
    watching = (MAIN_REF, LEGACY_REF, *scoped)
    for _ in range(ATTEMPTS):
        at = remote.refs(*watching)
        pr = at.get(scoped[0]) if scoped else None
        sources = remote.fetch_tips(
            (*_main_sources(at, migration=migration), pr),
            at=at,
            watching=watching,
        )
        if sources is None:
            continue
        candidate = _snapshot(
            remote,
            keys=wanted,
            sources=(*sources, *observed),
            revision=plan.revision,
        )
        updates = _main_updates(
            remote, promotion=promotion, migration=migration, at=at
        )
        updates[MAIN_REF] = candidate
        if (
            promotion is not None and not promotion.merged()
        ) or current() != plan.revision:
            return False
        if remote.replace_refs(at=at, updates=updates):
            return True
    raise SnapshotTransportError(
        action="publish main outcomes while refs keep changing"
    )


def publish_pr(
    remote: SnapshotRemote,
    *,
    number: int,
    plan: SnapshotPlan,
    current: Callable[[], Oid | None],
) -> bool:
    ref = pr_ref(number)
    state = _pr_state(number)
    wanted, observed = tuple(plan.keys), tuple(plan.observations)
    for _ in range(ATTEMPTS):
        at = remote.refs(ref, state)
        sources = remote.fetch_tips(
            (at.get(ref),), at=at, watching=(ref, state)
        )
        if sources is None:
            continue
        candidate = _snapshot(
            remote,
            keys=wanted,
            sources=(*sources, *observed),
            revision=plan.revision,
        )
        updates = {ref: candidate, state: _marker(remote, status="open")}
        if current() != plan.revision:
            return False
        if remote.replace_refs(at=at, updates=updates):
            return True
    raise SnapshotTransportError(
        action=f"publish pull request {number} outcomes while refs keep changing"
    )


def retire_pr(
    remote: SnapshotRemote,
    *,
    number: int,
    closed: Callable[[], bool],
) -> bool:
    ref = pr_ref(number)
    state = _pr_state(number)
    for _ in range(ATTEMPTS):
        at = remote.refs(ref, state)
        updates: dict[str, Oid | None] = {
            state: _marker(remote, status="closed")
        }
        if ref in at:
            updates[ref] = None
        if not closed():
            return False
        if remote.replace_refs(at=at, updates=updates):
            return True
    raise SnapshotTransportError(
        action=f"retire pull request {number} outcomes while refs keep changing"
    )
