from enum import Enum, auto
from functools import lru_cache, partial
from itertools import chain
from operator import contains
from time import monotonic, sleep, time
from typing import Final, Literal, Never, final
lazy from collections.abc import (
    Callable,
    Iterable,
    Iterator,
)

from pygit2 import (
    Blob,
    Commit,
    GitError,
    Object,
    Oid,
    Repository,
    Tree,
)
from std import effect
from std.codec import Codec, Json, Tags
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.consumers import related
from std.effect import do
from std.record import stateful
from std.result import Ok, catching
lazy from std.collections import OrderedSet
lazy from std.effect import Effect, Environment, Steps

from librarian.core.observations import (
    Kind,
    Refused,
    Synced,
    merged,
)
from librarian.core.outcomes import Evidence
from librarian.shell.infrastructure.notes.data import (
    ATTEMPTS,
    WIRE_OBSERVATION,
    about_key,
    encoded,
    found_notes,
    lines,
    note_commit,
    notes_tree,
    outcome_oid,
)
from librarian.shell.infrastructure.notes.transport import (
    ReplaceRefs,
    SnapshotRemote,
)
from librarian.shell.outcome_scope import (
    MAIN_SCOPE,
    OUTCOME_REVISION,
    OutcomeScope,
    outcome_scope,
)
from librarian.shell.wire import wire_observed
lazy from librarian.core.digests import Digest
lazy from librarian.core.keys import Key
lazy from librarian.core.outcomes import Noted, Observed, OutcomeValues
lazy from librarian.core.recordings import Recording
lazy from librarian.core.tree import RepoPath
lazy from librarian.shell.infrastructure.notes.snapshots import (
    noted,
    rejected_reads,
)
lazy from librarian.shell.process_environment import (
    EnvironmentVariables,
    ProcessEnvironment,
)
lazy from librarian.shell.run_notes import distinct_runs, fresh_lines, run_lines
lazy from librarian.shell.run_retention import retained
lazy from librarian.shell.wire import WireObserved

CONTENDED_SECONDS: Final = 60.0
BACKOFF_SECONDS: Final = 0.002
CONTENDED_ATTEMPTS: Final = 1000
OUTCOMES: Final = Kind(name="outcomes")
RUNS: Final = Kind(name="runs")
READ_REJECTIONS: Final = Kind(name="read-rejections")
READ_REJECTION: Final = Json(
    Literal["pytest-audit-rejected"], tags=Tags.OMITTED
)
KINDS: Final = (READ_REJECTIONS, RUNS, OUTCOMES)
WORKTREE_OUTCOMES: Final = "refs/worktree/librarian/outcomes"
LOCAL_OUTCOMES: Final = f"{WORKTREE_OUTCOMES}/local"
BRANCHES: Final = "refs/heads/*"
KEEP_REFS: Final = ("refs/heads/", "refs/remotes/")


def note_ref(kind: Kind) -> str:
    return f"refs/notes/librarian-{kind.name}"


@final
@stateful
class Log[T]:
    repository: Repository
    ref: str
    wire: Codec[str, T]

    def add(
        self,
        values: OrderedMapping[Digest, T],
        *,
        known: Callable[[OrderedSequence[T], T], bool] = contains,
    ) -> None:
        if not values:
            return
        _noted_at_once(
            self.repository,
            ref=self.ref,
            abouts=FrozenOrderedSet.of(values),
            notes=partial(self.appended, values=values, known=known),
        )

    def appended(
        self,
        noted: OrderedMapping[str, bytes],
        *,
        values: OrderedMapping[Digest, T],
        known: Callable[[OrderedSequence[T], T], bool],
    ) -> OrderedMapping[str, bytes]:
        records = (
            (about, value, noted.get(about, b""))
            for about, value in values.items()
        )
        return FrozenOrderedDict.of_pairs(
            (about, encoded(self.wire, values=(*prior, value)))
            for about, value, data in records
            if not known(prior := lines(self.wire, data=data), value)
        )

    def get(self, about: Digest) -> OrderedSequence[T]:
        tree = _noted_tree(
            self.repository, tip=_tip(self.repository, ref=self.ref)
        )
        input_found_notes = found_notes(tree, abouts=FrozenList(about))
        found = _contents(input_found_notes)
        return lines(self.wire, data=found.get(about, b""))


@lru_cache(maxsize=1)
def _noted_tree(repository: Repository, *, tip: Oid | None) -> Tree | None:
    found = repository.get(tip) if tip is not None else None
    return found.peel(Tree) if found is not None else None


def _contents(
    found: Iterable[tuple[str, Object]],
) -> OrderedMapping[str, bytes]:
    return FrozenOrderedDict.of_pairs(
        (about, entry.peel(Blob).data) for about, entry in found
    )


def _staged_ref(scope: OutcomeScope, revision: Oid) -> str:
    return f"{WORKTREE_OUTCOMES}/{scope.name}/local/{revision}"


def source_refs(scope: OutcomeScope) -> OrderedSequence[str]:
    count = 1 + (1 if scope.number is not None else len(scope.included))
    return FrozenList.of(
        f"{WORKTREE_OUTCOMES}/{scope.name}/source/{index}"
        for index in range(count)
    )


def staged_tip(
    repository: Repository,
    *,
    revision: Oid,
    environment: EnvironmentVariables,
) -> Oid | None:
    scope = outcome_scope(environment)
    if scope is None or not scope.writable:
        return None
    return _tip(repository, ref=_staged_ref(scope, revision))


def clear_published_staging(
    repository: Repository,
    *,
    revision: Oid,
    environment: EnvironmentVariables,
    staged: Oid,
    keys: Iterable[Key],
) -> bool:
    scope = outcome_scope(environment)
    if scope is None or not scope.writable:
        return False
    tree = _noted_tree(repository, tip=staged)
    published = FrozenOrderedSet.of(about_key(key) for key in keys)
    if tree is None or any(
        about not in published for about, _ in _leaves(tree, prefix="")
    ):
        return False
    removed = _remove_staging(
        repository, ref=_staged_ref(scope, revision), staged=staged
    )
    return isinstance(removed, Ok) and removed.value


@catching(GitError, OSError)
def _remove_staging(repository: Repository, *, ref: str, staged: Oid) -> bool:
    with repository.transaction() as updating:
        updating.lock_ref(ref)
        if _tip(repository, ref=ref) != staged:
            return False
        updating.remove(ref)
    return True


def outcomes_at(
    repository: Repository,
    *,
    environment: EnvironmentVariables,
) -> Outcomes:
    scope = outcome_scope(environment)
    if scope is None:
        return Outcomes(repository=repository)
    revision = environment.get(OUTCOME_REVISION)
    has_revision = revision is not None or not repository.head_is_unborn
    if scope.writable and has_revision:
        tip = (
            outcome_oid(revision)
            if revision is not None
            else repository.head.peel(Commit).id
        )
        local = _staged_ref(scope, tip)
    else:
        local = None
    return Outcomes(
        repository=repository, local=local, sources=source_refs(scope)
    )


@final
@stateful
class Outcomes:
    repository: Repository
    local: str | None = LOCAL_OUTCOMES
    sources: OrderedSequence[str] = source_refs(MAIN_SCOPE)

    rejection_ref: str = note_ref(READ_REJECTIONS)

    @classmethod
    def private(cls, repository: Repository, *, name: str) -> Outcomes:
        base = f"{WORKTREE_OUTCOMES}/private/{name}"
        return cls(
            repository=repository,
            local=f"{base}/outcomes",
            sources=FrozenList(),
            rejection_ref=f"{base}/read-rejections",
        )

    def put(self, observed: OutcomeValues) -> None:
        if self.local is None:
            return
        log = Log(
            repository=self.repository,
            ref=self.local,
            wire=WIRE_OBSERVATION,
        )
        log.add(
            FrozenOrderedDict.of_pairs(
                (about_key(key), wire_observed(seen))
                for key, seen in observed.items()
            ),
            known=_same_outcome,
        )

    def reject_reads(self, keys: Iterable[Key]) -> None:
        rejected = Log(
            repository=self.repository,
            ref=self.rejection_ref,
            wire=READ_REJECTION,
        )
        rejected.add(
            FrozenOrderedDict.of_pairs(
                (about_key(key), "pytest-audit-rejected") for key in keys
            ),
        )

    def _rejections(self) -> Tree | None:
        tip = _tip(self.repository, ref=self.rejection_ref)
        return _noted_tree(self.repository, tip=tip)

    def rejected_reads(self, keys: Iterable[Key]) -> OrderedSet[Key]:
        wanted = FrozenOrderedDict.of_pairs(
            (key, about_key(key)) for key in keys
        )
        return rejected_reads(wanted, tree=self._rejections())

    def noted(self, keys: Iterable[Key]) -> OrderedMapping[Key, Noted | None]:
        refs = (
            (*self.sources, self.local)
            if self.local is not None
            else self.sources
        )
        return noted(
            self.repository,
            keys=keys,
            rejections=self._rejections(),
            sources=(
                tip
                for ref in refs
                if (tip := _tip(self.repository, ref=ref)) is not None
            ),
        )


def _appended(
    noted: OrderedMapping[str, bytes],
    *,
    lines: OrderedMapping[str, FrozenOrderedSet[str]],
) -> OrderedMapping[str, bytes]:
    return FrozenOrderedDict.of_pairs(
        (about, (text + extra).encode())
        for about, new in lines.items()
        for text in (noted.get(about, b"").decode(),)
        if (
            extra := "".join(f"{line}\n" for line in fresh_lines(text, new=new))
        )
    )


def _same_outcome(
    noted: OrderedSequence[WireObserved],
    value: WireObserved,
) -> bool:
    return any(
        each.observed.outcome == value.observed.outcome
        and (
            each.evidence is value.evidence
            or value.evidence is Evidence.UNAUDITED
        )
        for each in noted
    )


@final
class MovedNotesError(OSError):
    def __init__(self, ref: str) -> None:
        super().__init__(f"{ref} moved while librarian was writing to it")


def _advanced(
    repository: Repository,
    *,
    ref: str,
    at: Oid | None,
    to: Oid,
) -> None:
    with repository.transaction() as moving:
        moving.lock_ref(ref)
        if _tip(repository, ref=ref) != at:
            raise MovedNotesError(ref)
        moving.set_target(ref, to)


def _tried(write: Callable[[], None]) -> bool:
    return isinstance(catching(OSError, GitError)(write)(), Ok)


def _contended(write: Callable[[], None], *, until: float) -> None:
    for attempt in range(1, CONTENDED_ATTEMPTS + 1):
        if _tried(write):
            return
        if monotonic() >= until:
            break
        sleep(BACKOFF_SECONDS * min(attempt, 50))
    write()


def _noted_once(
    repository: Repository,
    *,
    ref: str,
    abouts: OrderedSet[str],
    notes: Callable[[OrderedMapping[str, bytes]], OrderedMapping[str, bytes]],
) -> None:
    with repository.transaction() as moving:
        moving.lock_ref(ref)
        tip = _tip(repository, ref=ref)
        noted = _noted_tree(repository, tip=tip)
        contents = _contents(found_notes(noted, abouts=abouts))
        changed = notes(contents)
        if not changed:
            return
        blobs = FrozenOrderedDict.of_pairs(
            (about, repository.create_blob(data))
            for about, data in changed.items()
        )
        tree = notes_tree(repository, previous=noted, blobs=blobs)
        commit = note_commit(repository, message="Record notes", tree=tree)
        moving.set_target(ref, commit)


def _noted_at_once(
    repository: Repository,
    *,
    ref: str,
    abouts: OrderedSet[str],
    notes: Callable[[OrderedMapping[str, bytes]], OrderedMapping[str, bytes]],
) -> None:
    _contended(
        partial(
            _noted_once,
            repository,
            ref=ref,
            abouts=abouts,
            notes=notes,
        ),
        until=monotonic() + CONTENDED_SECONDS,
    )


@final
@stateful
class RecordingNotes:
    repository: Repository
    clock: Callable[[], float] = time

    def put(self, recordings: Iterable[Recording]) -> None:
        now = int(self.clock())
        lines = (
            line
            for each in recordings
            for line in run_lines(each, noted_at=now)
        ) ^ related()
        if not lines:
            return
        _noted_at_once(
            self.repository,
            ref=note_ref(RUNS),
            abouts=FrozenOrderedSet.of(lines),
            notes=partial(_appended, lines=lines),
        )


def _tip(repository: Repository, *, ref: str) -> Oid | None:
    found = repository.references.get(ref)
    return found.peel(Commit).id if found is not None else None


@final
class UnavailableSnapshotError(OSError):
    def __init__(self) -> None:
        super().__init__("main outcome snapshot is unavailable")


def _leaves(tree: Tree, *, prefix: str) -> Iterator[tuple[str, Object]]:
    for entry in tree:
        path = f"{prefix}{entry.name}"
        match entry:
            case Tree():
                yield from _leaves(entry, prefix=path)
            case _:
                yield path, entry


def local_observations(repository: Repository) -> Iterator[Observed]:
    tree = _noted_tree(repository, tip=_tip(repository, ref=LOCAL_OUTCOMES))
    if tree is not None:
        for _, entry in _leaves(tree, prefix=""):
            for record in lines(WIRE_OBSERVATION, data=entry.peel(Blob).data):
                yield record.observed


def _notes(tree: Tree) -> OrderedMapping[str, str]:
    return FrozenOrderedDict.of_pairs(
        (about, entry.peel(Blob).data.decode())
        for about, entry in _leaves(tree, prefix="")
    )


def _merge(repository: Repository, *, kind: Kind, incoming: Oid) -> None:
    _contended(
        partial(_merged_once, repository, kind=kind, incoming=incoming),
        until=monotonic() + CONTENDED_SECONDS,
    )


def _merged_once(repository: Repository, *, kind: Kind, incoming: Oid) -> None:
    ref = note_ref(kind)
    local = _tip(repository, ref=ref)
    match local:
        case None:
            _advanced(repository, ref=ref, at=None, to=incoming)
            return
        case _ if local == incoming:
            return
        case _:
            pass
    ours = repository.revparse_single(str(local)).peel(Tree)
    theirs = repository.revparse_single(str(incoming)).peel(Tree)
    if ours.id == theirs.id:
        _advanced(repository, ref=ref, at=local, to=incoming)
        return
    mine, other = _notes(ours), _notes(theirs)
    blobs = FrozenOrderedDict.of_pairs(
        (
            about,
            repository.create_blob(
                distinct_runs(note) if kind == RUNS else note
            ),
        )
        for about in FrozenOrderedSet(*mine, *other)
        for note in (merged(mine.get(about, ""), theirs=other.get(about, "")),)
    )
    tree = notes_tree(repository, blobs=blobs)
    if tree == ours.id:
        return
    commit = (
        incoming
        if tree == theirs.id
        else note_commit(repository, message="Merge notes", tree=tree)
    )
    _advanced(repository, ref=ref, at=local, to=commit)


@final
class RunHistoryError(OSError):
    def __init__(self) -> None:
        super().__init__(
            "Pruning run notes requires a complete repository with remote branches."
        )


def _local_heads(repository: Repository) -> OrderedSet[Oid]:
    branches = (
        ref.peel(Commit).id
        for ref in repository.references.iterator()
        if ref.name.startswith(KEEP_REFS)
    )
    head = (
        () if repository.head_is_unborn else (repository.head.peel(Commit).id,)
    )
    return FrozenOrderedSet.of(chain(branches, head))


def _protected_trees(
    repository: Repository,
    *,
    heads: OrderedSet[Oid],
    before: int,
) -> Iterator[Tree]:
    history = repository.walk(None)
    for head in heads:
        history.push(head)
    for commit in history:
        if commit.id in heads or commit.commit_time >= before:
            yield commit.tree


def _versions(
    path: RepoPath,
    *,
    trees: OrderedSequence[Tree],
) -> Iterator[bytes]:
    name = str(path)
    blobs = FrozenOrderedDict.of_pairs(
        (file.id, file)
        for tree in trees
        if name in tree and isinstance(file := tree / name, Blob)
    )
    return (blob.data for blob in blobs.values())


def _pruned(
    repository: Repository,
    *,
    tip: Oid,
    heads: OrderedSet[Oid],
    before: int,
) -> Oid:
    trees = FrozenList.of(
        _protected_trees(repository, heads=heads, before=before)
    )
    notes = _notes(repository.revparse_single(str(tip)).peel(Tree))
    keep = retained(
        notes, before=before, versions=partial(_versions, trees=trees)
    )
    if keep == notes:
        return tip
    blobs = FrozenOrderedDict.of_pairs(
        (about, repository.create_blob(text)) for about, text in keep.items()
    )
    tree = notes_tree(repository, blobs=blobs)
    return note_commit(repository, message="Prune run notes", tree=tree)


def _remote_heads(at: OrderedMapping[str, Oid]) -> OrderedSet[Oid]:
    return FrozenOrderedSet.of(
        oid for ref, oid in at.items() if ref.startswith("refs/heads/")
    )


@do
def _prune_once(
    remote: SnapshotRemote,
    *,
    before: int,
) -> Steps[bool, OSError, Environment]:
    repository = remote.repository
    ref = note_ref(RUNS)
    at = yield from remote.refs(ref, BRANCHES)
    published = at.get(ref)
    branches = _remote_heads(at)
    if repository.is_shallow or not branches:
        raise RunHistoryError
    fetching = remote.fetch_tips(
        (*branches, published), at=at, watching=(ref, BRANCHES)
    )
    match (yield from fetching):
        case FrozenList():
            if published is not None:
                _merge(repository, kind=RUNS, incoming=published)
            pruned = yield from _prune_merged(remote, at=at, before=before)
            return pruned
        case _:
            return False


@do
def _prune_merged(
    remote: SnapshotRemote,
    *,
    at: OrderedMapping[str, Oid],
    before: int,
) -> Steps[bool, OSError, Environment]:
    repository = remote.repository
    match _tip(repository, ref=note_ref(RUNS)):
        case None:
            return True
        case tip:
            local = _local_heads(repository)
            combined_local = chain(local, _remote_heads(at))
            protected = FrozenOrderedSet.of(combined_local)
            pruned = _pruned(
                repository, tip=tip, heads=protected, before=before
            )
            published = yield from _publish_pruned(
                remote, at=at, tip=tip, pruned=pruned, local=local
            )
            return published


@do
def _publish_pruned(
    remote: SnapshotRemote,
    *,
    at: OrderedMapping[str, Oid],
    tip: Oid,
    pruned: Oid,
    local: OrderedSet[Oid],
) -> Steps[bool, OSError, Environment]:
    ref = note_ref(RUNS)
    repository = remote.repository
    current = yield from remote.refs(ref, BRANCHES)
    unchanged = current == at and local == _local_heads(repository)
    publishing = _publish_tip(remote, ref=ref, at=at, tip=pruned)
    published = unchanged and (yield from publishing)
    if published and pruned != tip:
        _advanced(repository, ref=ref, at=tip, to=pruned)
    return published


@do
def _retried(
    attempt: Effect[bool, OSError, Environment],
    *,
    left: int = ATTEMPTS,
) -> Steps[bool, OSError, Environment]:
    return (yield from attempt) or (
        left > 1 and (yield from _retried(attempt, left=left - 1))
    )


@effect.catching(GitError, OSError, KeyError, ValueError)
def _prune(
    remote: SnapshotRemote,
    *,
    before: int,
) -> Effect[bool, OSError, Environment]:
    return _retried(_prune_once(remote, before=before))


@do
def prune_runs(
    remote: SnapshotRemote,
    *,
    before: int,
) -> Steps[Synced | Refused, Never, Environment]:
    match (yield from _prune(remote, before=before).merged()):
        case Exception() as error:
            return Refused(kind=RUNS, reason=str(error))
        case True:
            return Synced(kinds=FrozenList(RUNS))
        case _:
            return Refused(
                kind=RUNS, reason="branches or run notes kept changing"
            )


@do
def _publish_tip(
    remote: SnapshotRemote,
    *,
    ref: str,
    at: OrderedMapping[str, Oid],
    tip: Oid | None,
) -> Steps[bool, OSError, Environment]:
    updates = FrozenOrderedDict[str, Oid | None]((ref, tip))
    return (
        tip is None
        or tip == at.get(ref)
        or (yield from remote.replace_refs(at=at, updates=updates))
    )


@do
def _snapshot_sources(
    remote: SnapshotRemote,
) -> Steps[None, OSError, Environment]:
    scope = outcome_scope(remote.environment) or MAIN_SCOPE
    repository = remote.repository
    refs = source_refs(scope)
    with repository.transaction() as updating:
        for ref in refs:
            updating.lock_ref(ref)
        tips = yield from remote.sources(scope.number, included=scope.included)
        sources = iter(tips)
        for destination in refs:
            if tip := next(sources, None):
                updating.set_target(destination, tip)
            elif _tip(repository, ref=destination) is not None:
                updating.remove(destination)
    if not tips and scope != MAIN_SCOPE:
        raise UnavailableSnapshotError


class _Exchange(Enum):
    SYNC = auto()
    FETCH = auto()


@do
def _exchange_once(
    remote: SnapshotRemote,
    *,
    kind: Kind,
    exchange: _Exchange,
) -> Steps[bool, OSError, Environment]:
    ref = note_ref(kind)
    at = yield from remote.refs(ref)
    fetching = remote.fetch_tips((at.get(ref),), at=at, watching=(ref,))
    match (yield from fetching):
        case FrozenList() as tips:
            for incoming in tips:
                _merge(remote.repository, kind=kind, incoming=incoming)
            publishing = _publish_tip(
                remote, ref=ref, at=at, tip=_tip(remote.repository, ref=ref)
            )
            return exchange is _Exchange.FETCH or (yield from publishing)
        case _:
            return False


@effect.catching(GitError, OSError, KeyError, ValueError)
@do
def _exchange(
    remote: SnapshotRemote,
    *,
    kind: Kind,
    exchange: _Exchange,
) -> Steps[bool, OSError, Environment]:
    if kind == OUTCOMES:
        yield from _snapshot_sources(remote)
        return True
    once = _exchange_once(remote, kind=kind, exchange=exchange)
    exchanged = yield from _retried(once)
    return exchanged


@do
def _communicated(
    remote: SnapshotRemote,
    *,
    kinds: OrderedSequence[Kind],
    exchange: _Exchange,
) -> Steps[Synced | Refused, Never, Environment]:
    for kind in kinds:
        exchanging = _exchange(remote, kind=kind, exchange=exchange)
        match (yield from exchanging.merged()):
            case Exception() as error:
                return Refused(kind=kind, reason=str(error))
            case True:
                pass
            case _:
                return Refused(
                    kind=kind,
                    reason=f"the remote {kind.name} ref kept changing",
                )
    return Synced(kinds=FrozenList.of(kinds))


def sync(
    repository: Repository,
    *,
    kinds: Iterable[Kind],
    remote: str,
    environment: ProcessEnvironment,
    replacing: ReplaceRefs | None = None,
) -> Effect[Synced | Refused, Never, Environment]:
    return _communicated(
        SnapshotRemote(
            repository=repository,
            remote=remote,
            environment=environment,
            replacing=replacing,
        ),
        kinds=FrozenList.of(kinds),
        exchange=_Exchange.SYNC,
    )


def fetched(
    repository: Repository,
    *,
    kinds: Iterable[Kind],
    remote: str,
    environment: ProcessEnvironment,
) -> Effect[Synced | Refused, Never, Environment]:
    return _communicated(
        SnapshotRemote(
            repository=repository, remote=remote, environment=environment
        ),
        kinds=FrozenList.of(kinds),
        exchange=_Exchange.FETCH,
    )
