from contextlib import suppress
from enum import Enum, auto
from functools import lru_cache, partial
from itertools import chain
from operator import contains
from re import fullmatch
from time import monotonic, sleep, time
from typing import Final, Literal, Protocol, final, override
lazy from collections.abc import (
    Callable,
    Iterable,
    Iterator,
)

from pydantic import TypeAdapter
from pygit2 import (
    Blob,
    Commit,
    GitError,
    KeypairFromAgent,
    Object,
    Oid,
    RemoteCallbacks,
    Repository,
    Tree,
    TreeBuilder,
    UserPass,
)
from pygit2.enums import FileMode
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.record import record, stateful
from std.result import Err, Ok, catching
lazy from pygit2.credentials import Keypair, Username
lazy from pygit2.enums import CredentialType
lazy from pygit2.remotes import PushUpdate, Remote
lazy from std.collections import OrderedSet

from librarian.core.grouping import group
from librarian.core.observations import (
    Accumulate,
    Kind,
    Refused,
    Synced,
    merged,
)
from librarian.core.outcomes import Evidence, agreed
from librarian.shell.infrastructure.outcome_notes.data import (
    ATTEMPTS,
    FANOUT,
    OUTCOME_KIND,
    RECORDER,
    TOKENS,
    WIRE_OBSERVATION,
    about_key,
    decode_observations,
    decoded,
    found_notes,
    lines,
    outcome_oid,
    subtree,
)
from librarian.shell.infrastructure.outcome_notes.transport import (
    LEGACY_LEASE,
    MAIN_BACKUP,
    MAIN_REF,
    SnapshotRemote,
    legacy_lease,
)
from librarian.shell.wire import wire_observed
lazy from librarian.core.digests import Digest
lazy from librarian.core.keys import Key
lazy from librarian.core.outcomes import Noted, Observed
lazy from librarian.core.recordings import Recording
lazy from librarian.core.tree import RepoPath
lazy from librarian.shell.infrastructure.outcome_notes.snapshots import noted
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
MERGED: Final = "Merge notes"
SQUASHED: Final = "Squash notes"
OUTCOMES: Final = OUTCOME_KIND
OBSERVED_WIRE: Final = WIRE_OBSERVATION
RUNS: Final = Kind(name="runs", merge=Accumulate())
READ_REJECTIONS: Final = Kind(name="read-rejections", merge=Accumulate())
READ_REJECTION: Final = TypeAdapter(Literal["pytest-audit-rejected"])
KINDS: Final = (READ_REJECTIONS, RUNS, OUTCOMES)
ACCESS_USER: Final = "x-access-token"
SSH_USER: Final = "git"
UNSIGNED_HTTPS: Final = "set GH_TOKEN or GITHUB_TOKEN to sync notes over https"
OUTCOME_SCOPE: Final = "LIBRARIAN_OUTCOME_SCOPE"
OUTCOME_REVISION: Final = "LIBRARIAN_OUTCOME_REVISION"
WORKTREE_OUTCOMES: Final = "refs/worktree/librarian/outcomes"
BRANCHES: Final = "refs/heads/*"
KEEP_REFS: Final = ("refs/heads/", "refs/remotes/")


def _ref(kind: Kind) -> str:
    return f"refs/notes/librarian-{kind.name}"


def _incoming(kind: Kind) -> str:
    return f"{_ref(kind)}-incoming"


@catching(KeyError)
def _read_message(repository: Repository, *, about: Digest, ref: str) -> str:
    return repository.lookup_note(about, ref).message


def _message(repository: Repository, *, about: Digest, ref: str) -> str:
    found = _read_message(repository, about=about, ref=ref)
    return found.value if isinstance(found, Ok) else ""


@final
@stateful
class Single[T]:
    repository: Repository
    kind: Kind
    wire: TypeAdapter[T]

    def put(self, about: Digest, *, value: T) -> None:
        _noted_at_once(
            self.repository,
            kind=self.kind,
            abouts=FrozenOrderedSet[str](),
            notes=_replacing(
                FrozenOrderedDict((
                    (about, self.wire.dump_json(value).decode()),
                ))
            ),
        )

    def get(self, about: Digest) -> T | None:
        found = _message(self.repository, about=about, ref=_ref(self.kind))
        return decoded(self.wire, text=found) if found else None


def _never_known[T](_noted: OrderedSequence[T], _value: T) -> bool:
    return False


@final
@stateful
class Log[T]:
    repository: Repository
    kind: Kind
    wire: TypeAdapter[T]
    target: str | None = None

    def add(
        self,
        values: OrderedMapping[Digest, T],
        *,
        known: Callable[[OrderedSequence[T], T], bool] = _never_known,
    ) -> None:
        if not values:
            return
        _noted_at_once(
            self.repository,
            kind=self.kind,
            abouts=FrozenOrderedSet[str](values),
            notes=partial(self.appended, values=values, known=known),
            target=self.target,
        )

    def appended(
        self,
        noted: OrderedMapping[str, str],
        *,
        values: OrderedMapping[Digest, T],
        known: Callable[[OrderedSequence[T], T], bool],
    ) -> OrderedMapping[str, str]:
        return FrozenOrderedDict(
            (about, f"{text}{self.wire.dump_json(value).decode()}\n")
            for about, value in values.items()
            if not known(
                lines(self.wire, text=(text := noted.get(about, ""))), value
            )
        )

    def get(self, about: Digest) -> OrderedSequence[T]:
        found = _message(
            self.repository, about=about, ref=self.target or _ref(self.kind)
        )
        return lines(self.wire, text=found)


@lru_cache(maxsize=1)
def _noted_tree(repository: Repository, *, tip: Oid | None) -> Tree | None:
    found = repository.get(tip) if tip is not None else None
    return found.peel(Tree) if found is not None else None


def _texts(
    found: Iterable[tuple[str, Object]],
) -> OrderedMapping[str, str]:
    return FrozenOrderedDict(
        (about, entry.peel(Blob).data.decode()) for about, entry in found
    )


@final
@record
class OutcomeScope:
    name: str
    number: int | None = None
    included: FrozenOrderedSet[int] = FrozenOrderedSet()

    @property
    def writable(self) -> bool:
        return not self.included

    def staged_ref(self, revision: Oid) -> str:
        return f"{WORKTREE_OUTCOMES}/{self.name}/local/{revision}"

    def source_refs(self) -> OrderedSequence[str]:
        count = 1 + (1 if self.number is not None else len(self.included))
        return FrozenList(
            f"{WORKTREE_OUTCOMES}/{self.name}/source/{index}"
            for index in range(count)
        )


@final
class InvalidOutcomeScopeError(ValueError):
    def __init__(self) -> None:
        super().__init__(
            f"{OUTCOME_SCOPE} must be main, pr/<number>, or merge/<numbers>"
        )


def outcome_scope(environment: EnvironmentVariables) -> OutcomeScope | None:
    match scope := environment.get(OUTCOME_SCOPE):
        case None | "":
            return None
        case "main":
            return OutcomeScope(name=scope)
        case str() if fullmatch(r"pr/[1-9][0-9]*", scope):
            return OutcomeScope(
                name=scope, number=int(scope.removeprefix("pr/"))
            )
        case str() if fullmatch(r"merge/[1-9][0-9]*(,[1-9][0-9]*)*", scope):
            included = FrozenOrderedSet(
                int(part) for part in scope.removeprefix("merge/").split(",")
            )
            return OutcomeScope(name=scope, included=included)
        case _:
            raise InvalidOutcomeScopeError


def staged_tip(
    repository: Repository, *, revision: Oid, environment: EnvironmentVariables
) -> Oid | None:
    scope = outcome_scope(environment)
    if scope is None or not scope.writable:
        return None
    return _tip(repository, ref=scope.staged_ref(revision))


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
    published = FrozenOrderedSet(about_key(key) for key in keys)
    if tree is None or any(
        about not in published for about, _ in _leaves(tree, prefix="")
    ):
        return False
    removed = _remove_staging(
        repository, ref=scope.staged_ref(revision), staged=staged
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
    repository: Repository, *, environment: EnvironmentVariables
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
        local = scope.staged_ref(tip)
    else:
        local = None
    return Outcomes(
        repository=repository, local=local, sources=scope.source_refs()
    )


class OutcomeValues(Protocol):
    def items(self) -> Iterable[tuple[Key, Observed]]: ...


@final
@stateful
class Outcomes:
    repository: Repository
    local: str | None = None
    sources: OrderedSequence[str] = FrozenList()

    @property
    def _log(self) -> Log[WireObserved]:
        return Log(
            repository=self.repository,
            kind=OUTCOMES,
            wire=OBSERVED_WIRE,
            target=self.local,
        )

    def put(self, observed: OutcomeValues) -> None:
        if self.sources and self.local is None:
            return
        self._log.add(
            FrozenOrderedDict(
                (about_key(key), wire_observed(seen))
                for key, seen in observed.items()
            ),
            known=_same_outcome,
        )

    def reject_reads(self, keys: Iterable[Key]) -> None:
        rejected = Log(
            repository=self.repository,
            kind=READ_REJECTIONS,
            wire=READ_REJECTION,
        )
        rejected.add(
            FrozenOrderedDict(
                (about_key(key), "pytest-audit-rejected") for key in keys
            ),
            known=contains,
        )

    def rejected_reads(self, keys: Iterable[Key]) -> OrderedSet[Key]:
        return self._rejected(
            FrozenOrderedDict((key, about_key(key)) for key in keys)
        )

    def _rejected(self, wanted: OrderedMapping[Key, Digest]) -> OrderedSet[Key]:
        if not wanted:
            return FrozenOrderedSet()
        tip = _tip(self.repository, ref=_ref(READ_REJECTIONS))
        rejected = FrozenOrderedSet(
            about
            for about, _ in found_notes(
                _noted_tree(self.repository, tip=tip), abouts=wanted.values()
            )
        )
        return FrozenOrderedSet(
            key for key, about in wanted.items() if about in rejected
        )

    def noted(self, keys: Iterable[Key]) -> OrderedMapping[Key, Noted | None]:
        wanted = FrozenOrderedDict((key, about_key(key)) for key in keys)
        rejected = self._rejected(wanted)
        reusable = self._noted(
            FrozenOrderedDict(
                (key, about)
                for key, about in wanted.items()
                if key not in rejected
            )
        )
        return FrozenOrderedDict((key, reusable.get(key)) for key in wanted)

    def _noted(
        self, wanted: OrderedMapping[Key, Digest]
    ) -> OrderedMapping[Key, Noted | None]:
        if self.sources:
            refs = (
                (*self.sources, self.local)
                if self.local is not None
                else self.sources
            )
            return noted(
                self.repository,
                keys=wanted,
                sources=(
                    tip
                    for ref in refs
                    if (tip := _tip(self.repository, ref=ref)) is not None
                ),
            )
        tip = _tip(self.repository, ref=_ref(OUTCOMES))
        texts = _texts(
            found_notes(
                _noted_tree(self.repository, tip=tip),
                abouts=wanted.values(),
            )
        )
        return FrozenOrderedDict(
            (key, agreed(decode_observations(texts.get(about, ""))))
            for key, about in wanted.items()
        )


def _appending(
    lines: OrderedMapping[str, FrozenOrderedSet[str]],
) -> Callable[[OrderedMapping[str, str]], OrderedMapping[str, str]]:
    return partial(_appended, lines=lines)


def _appended(
    noted: OrderedMapping[str, str],
    *,
    lines: OrderedMapping[str, FrozenOrderedSet[str]],
) -> OrderedMapping[str, str]:
    return FrozenOrderedDict(
        (about, text + extra)
        for about, new in lines.items()
        for text in (noted.get(about, ""),)
        if (
            extra := "".join(f"{line}\n" for line in fresh_lines(text, new=new))
        )
    )


def _replacing(
    notes: OrderedMapping[str, str],
) -> Callable[[OrderedMapping[str, str]], OrderedMapping[str, str]]:
    def replacement(
        _noted: OrderedMapping[str, str],
    ) -> OrderedMapping[str, str]:
        return notes

    return replacement


def _same_outcome(
    noted: OrderedSequence[WireObserved], value: WireObserved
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
    repository: Repository, *, ref: str, at: Oid | None, to: Oid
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
    kind: Kind,
    abouts: OrderedSet[str],
    notes: Callable[[OrderedMapping[str, str]], OrderedMapping[str, str]],
    target: str | None,
) -> None:
    ref = target or _ref(kind)
    with repository.transaction() as moving:
        moving.lock_ref(ref)
        tip = _tip(repository, ref=ref)
        noted = _noted_tree(repository, tip=tip)
        found = FrozenList(found_notes(noted, abouts=abouts))
        changed = notes(_texts(found))
        if not changed:
            return
        blobs = FrozenOrderedDict(
            (about, repository.create_blob(text))
            for about, text in changed.items()
        )
        tree = _fanned_tree(repository, previous=noted, blobs=blobs)
        commit = repository.create_commit(
            None,
            RECORDER,
            RECORDER,
            f"Note {kind.name}",
            tree,
            list[Oid]((tip,) if target is None and tip is not None else ()),
        )
        moving.set_target(ref, commit)


def _noted_at_once(
    repository: Repository,
    *,
    kind: Kind,
    abouts: OrderedSet[str],
    notes: Callable[[OrderedMapping[str, str]], OrderedMapping[str, str]],
    target: str | None = None,
) -> None:
    _contended(
        partial(
            _noted_once,
            repository,
            kind=kind,
            abouts=abouts,
            notes=notes,
            target=target,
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
        lines = group(
            line
            for each in recordings
            for line in run_lines(each, noted_at=now)
        )
        if not lines:
            return
        _noted_at_once(
            self.repository,
            kind=RUNS,
            abouts=FrozenOrderedSet[str](lines),
            notes=_appending(lines),
        )


@final
@record
class Rejected:
    reason: str


@final
@stateful
class Connection:
    repository: Repository
    remote: str
    callbacks: RemoteCallbacks

    def fresh_remote(self) -> Remote:
        return _remote(self.repository, name=self.remote)


class Push(Protocol):
    def __call__(
        self, connection: Connection, *, ref: str, tip: Oid
    ) -> Rejected | None: ...


def _ssh_user(url: str) -> str | None:
    if url.startswith("ssh://"):
        host, _, _ = url.removeprefix("ssh://").partition("/")
        user, at, _ = host.rpartition("@")
        return user if at and user else SSH_USER
    if "://" in url:
        return None
    before, colon, _ = url.partition(":")
    if not colon or "/" in before:
        return None
    user, at, _ = before.rpartition("@")
    return user if at and user else SSH_USER


def credentials(
    remote: Remote, *, environment: EnvironmentVariables
) -> RemoteCallbacks | Rejected:
    url = remote.url or ""
    tokens = (environment.get(name) for name in TOKENS)
    token = next((each for each in tokens if each), None)
    user = _ssh_user(url)
    if url.startswith("https://") and token is None:
        return Rejected(reason=UNSIGNED_HTTPS)
    found = _credential_callbacks(url=url, token=token, user=user)
    return (
        found.value
        if isinstance(found, Ok)
        else Rejected(reason=str(found.error))
    )


@catching(GitError)
def _credential_callbacks(
    *, url: str, token: str | None, user: str | None
) -> RemoteCallbacks:
    if url.startswith("https://") and token is not None:
        return RemoteCallbacks(credentials=UserPass(ACCESS_USER, token))
    if user is not None:
        return RemoteCallbacks(credentials=KeypairFromAgent(user))
    return RemoteCallbacks()


def _tip(repository: Repository, *, ref: str) -> Oid | None:
    found = repository.references.get(ref)
    return found.peel(Commit).id if found is not None else None


def _advertised(connection: Connection, *, ref: str) -> Oid | None:
    heads = connection.fresh_remote().list_heads(callbacks=connection.callbacks)
    return next((head.oid for head in heads if head.name == ref), None)


@final
class OutcomeGitError(GitError):
    def __init__(self, *, reason: str) -> None:
        super().__init__(reason)


@final
class UnavailableSnapshotError(OSError):
    def __init__(self) -> None:
        super().__init__("main outcome snapshot is unavailable")


def _lease_callbacks(
    callbacks: RemoteCallbacks, *, at: Oid | None
) -> RemoteCallbacks:
    expected = str(at) if at is not None else "0" * 40

    @final
    class LeaseCallbacks(RemoteCallbacks):
        @override
        def credentials(
            self,
            url: str,
            username_from_url: str | None,
            allowed_types: CredentialType,
        ) -> Username | UserPass | Keypair:
            return callbacks.credentials(url, username_from_url, allowed_types)

        @override
        def push_negotiation(self, updates: list[PushUpdate]) -> None:
            if any(str(update.src) != expected for update in updates):
                raise OutcomeGitError(
                    reason="the remote outcomes ref moved during publication"
                )

    return LeaseCallbacks(certificate_check=callbacks.certificate_check)


def pushed(connection: Connection, *, ref: str, tip: Oid) -> Rejected | None:
    return _pushed(connection, ref=ref, tip=tip, callbacks=connection.callbacks)


def _pushed(
    connection: Connection, *, ref: str, tip: Oid, callbacks: RemoteCallbacks
) -> Rejected | None:
    found = _push_and_read(connection, ref=ref, callbacks=callbacks)
    if isinstance(found, Err):
        return Rejected(reason=str(found.error))
    kept = found.value
    return (
        None
        if kept == tip
        else Rejected(reason=f"the remote kept {kept} for {ref}")
    )


@catching(GitError)
def _push_and_read(
    connection: Connection, *, ref: str, callbacks: RemoteCallbacks
) -> Oid | None:
    connection.fresh_remote().push(
        list[str]((f"{ref}:{ref}",)), callbacks=callbacks
    )
    return _advertised(connection, ref=ref)


def _leaves(tree: Tree, *, prefix: str) -> Iterator[tuple[str, Object]]:
    for entry in tree:
        path = f"{prefix}{entry.name}"
        match entry:
            case Tree():
                yield from _leaves(entry, prefix=path)
            case _:
                yield path, entry


def _blobs(tree: Tree, *, prefix: str = "") -> OrderedMapping[str, Oid]:
    return FrozenOrderedDict(
        (about, entry.id) for about, entry in _leaves(tree, prefix=prefix)
    )


def _fanned(tree: Tree) -> bool:
    return all(
        len(entry.name or "") == FANOUT and isinstance(entry, Tree)
        for entry in tree
    )


def _bucket_with_notes(
    repository: Repository,
    *,
    previous: Tree | None,
    blobs: OrderedSet[tuple[str, Oid]],
) -> Oid:
    bucket = _existing_bucket(repository, previous=previous)
    for about, blob in blobs:
        bucket.insert(about, blob, FileMode.BLOB)
    return bucket.write()


def _existing_bucket(
    repository: Repository, *, previous: Tree | None
) -> TreeBuilder:
    if previous is None:
        return repository.TreeBuilder()
    if not any(isinstance(entry, Tree) for entry in previous):
        return repository.TreeBuilder(previous)
    bucket = repository.TreeBuilder()
    for about, blob in _blobs(previous).items():
        bucket.insert(about, blob, FileMode.BLOB)
    return bucket


def _fanned_tree(
    repository: Repository,
    *,
    previous: Tree | None,
    blobs: OrderedMapping[str, Oid],
) -> Oid:
    if previous is not None and not _fanned(previous):
        return _fanned_tree(
            repository,
            previous=None,
            blobs=FrozenOrderedDict.of(_blobs(previous)) | blobs,
        )
    root = (
        repository.TreeBuilder(previous)
        if previous is not None
        else repository.TreeBuilder()
    )
    buckets = group(
        FrozenList(
            (about[:FANOUT], (about[FANOUT:], blob))
            for about, blob in blobs.items()
        )
    )
    for head, notes in buckets.items():
        found = _bucket_with_notes(
            repository, previous=subtree(previous, head=head), blobs=notes
        )
        root.insert(head, found, FileMode.TREE)
    return root.write()


def _entries(tree: Tree, *, prefix: str) -> Iterator[tuple[str, str]]:
    return (
        (path, entry.peel(Blob).data.decode())
        for path, entry in _leaves(tree, prefix=prefix)
    )


def _notes(
    repository: Repository, *, at: Oid | None
) -> FrozenOrderedDict[str, str]:
    found = repository.get(at) if at is not None else None
    if found is None:
        return FrozenOrderedDict()
    return FrozenOrderedDict(_entries(found.peel(Tree), prefix=""))


def _merge(repository: Repository, *, kind: Kind, incoming: Oid) -> None:
    _contended(
        partial(_merged_once, repository, kind=kind, incoming=incoming),
        until=monotonic() + CONTENDED_SECONDS,
    )


def _merged_once(repository: Repository, *, kind: Kind, incoming: Oid) -> None:
    ref = _ref(kind)
    at = repository.references.get(ref)
    ours = at.peel(Commit).id if at is not None else None
    if ours is None or repository.descendant_of(incoming, ours):
        _advanced(repository, ref=ref, at=ours, to=incoming)
        return
    if ours == incoming or repository.descendant_of(ours, incoming):
        return
    base = _notes(repository, at=repository.merge_base(ours, incoming))
    mine = _notes(repository, at=ours)
    theirs = _notes(repository, at=incoming)
    blobs = FrozenOrderedDict(
        (
            about,
            repository.create_blob(
                distinct_runs(note) if kind == RUNS else note
            ),
        )
        for about in FrozenOrderedSet((*mine, *theirs))
        if (
            note := merged(
                kind.merge,
                base=base.get(about),
                ours=mine.get(about),
                theirs=theirs.get(about),
            )
        )
        is not None
    )
    commit = repository.create_commit(
        None,
        RECORDER,
        RECORDER,
        MERGED,
        _fanned_tree(repository, previous=None, blobs=blobs),
        list[Oid]((ours, incoming)),
    )
    _advanced(repository, ref=ref, at=ours, to=commit)


def _fetched(
    repository: Repository, *, connection: Connection, kind: Kind
) -> Oid | None:
    heads = connection.fresh_remote().list_heads(callbacks=connection.callbacks)
    names = FrozenOrderedSet(head.name for head in heads)
    if _ref(kind) not in names:
        if kind == OUTCOMES and (MAIN_REF in names or MAIN_BACKUP in names):
            raise OutcomeGitError(
                reason=f"Legacy outcomes were retired. Set {OUTCOME_SCOPE}."
            )
        return None
    incoming = _incoming(kind)
    force = "+" if kind in KINDS else ""
    _ = connection.fresh_remote().fetch(
        list[str]((f"{force}{_ref(kind)}:{incoming}",)),
        callbacks=connection.callbacks,
    )
    found = _tip(repository, ref=incoming)
    if found is None:
        return None
    _merge(repository, kind=kind, incoming=found)
    repository.references.delete(incoming)
    return found


def _landed(
    repository: Repository, *, connection: Connection, kind: Kind
) -> Refused | Oid | None:
    found = catching(GitError)(_fetched)(
        repository, connection=connection, kind=kind
    )
    return (
        found.value
        if isinstance(found, Ok)
        else Refused(kind=kind, reason=str(found.error))
    )


def _received(
    repository: Repository, *, connection: Connection, kind: Kind
) -> Refused | None:
    match _landed(repository, connection=connection, kind=kind):
        case Refused() as refused:
            return refused
        case _:
            return None


def _squashed_once(
    repository: Repository, *, ref: str, onto: Oid | None
) -> None:
    with repository.transaction() as moving:
        moving.lock_ref(ref)
        tip = _tip(repository, ref=ref)
        if tip is None or tip == onto:
            return
        if onto is not None and not repository.descendant_of(tip, onto):
            return
        noted = _noted_tree(repository, tip=tip)
        if noted is None:
            return
        commit = repository.create_commit(
            None,
            RECORDER,
            RECORDER,
            SQUASHED,
            noted.id
            if _fanned(noted)
            else _fanned_tree(
                repository, previous=noted, blobs=FrozenOrderedDict()
            ),
            list[Oid]((onto,) if onto is not None else ()),
        )
        moving.set_target(ref, commit)


def _outcome(
    kinds: Iterable[Kind], *, refusals: Iterable[Refused | None]
) -> Synced | Refused:
    found = (each for each in refusals if each is not None)
    return next(found, Synced(kinds=FrozenList(kinds)))


def _shared(
    repository: Repository,
    *,
    connection: Connection,
    kind: Kind,
    push: Push,
    attempts: int,
) -> Refused | None:
    match _landed(repository, connection=connection, kind=kind):
        case Refused() as refused:
            return refused
        case remote:
            _contended(
                partial(
                    _squashed_once, repository, ref=_ref(kind), onto=remote
                ),
                until=monotonic() + CONTENDED_SECONDS,
            )
    tip = _tip(repository, ref=_ref(kind))
    if tip is None:
        return None
    match (
        _pushed(
            connection,
            ref=_ref(kind),
            tip=tip,
            callbacks=_lease_callbacks(connection.callbacks, at=remote),
        )
        if kind == OUTCOMES and push is pushed
        else push(connection, ref=_ref(kind), tip=tip)
    ):
        case None:
            return None
        case Rejected(reason=reason) if attempts <= 1:
            return Refused(kind=kind, reason=reason)
        case _:
            return _shared(
                repository,
                connection=connection,
                kind=kind,
                push=push,
                attempts=attempts - 1,
            )


def _notes_snapshot(
    repository: Repository, *, ref: str, published: Oid | None
) -> Oid | None:
    tip = _tip(repository, ref=ref)
    if tip is None:
        return None
    snapshot = _snapshot_tip(repository, tip=tip, published=published)
    if snapshot != tip:
        with suppress(MovedNotesError, GitError):
            _advanced(repository, ref=ref, at=tip, to=snapshot)
    return snapshot


def _snapshot_tip(
    repository: Repository, *, tip: Oid, published: Oid | None
) -> Oid:
    commit = _notes_commit(repository, tip)
    tree = commit.tree
    fanned = _fanned(tree)
    remote = _notes_commit(repository, published) if published else None
    if (
        remote is not None
        and not remote.parent_ids
        and remote.tree_id == tree.id
    ):
        return remote.id
    if not commit.parent_ids and fanned:
        return tip
    return repository.create_commit(
        None,
        RECORDER,
        RECORDER,
        SQUASHED,
        tree.id
        if fanned
        else _fanned_tree(repository, previous=tree, blobs=FrozenOrderedDict()),
        [],
    )


def _notes_commit(repository: Repository, oid: Oid) -> Commit:
    match repository.get(oid):
        case None:
            raise KeyError(oid)
        case found:
            return found.peel(Commit)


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
    return FrozenOrderedSet(chain(branches, head))


def _protected_trees(
    repository: Repository, *, heads: OrderedSet[Oid], before: int
) -> Iterator[Tree]:
    history = repository.walk(None)
    for head in heads:
        history.push(head)
    for commit in history:
        if commit.id in heads or commit.commit_time >= before:
            yield commit.tree


def _versions(
    path: RepoPath, *, trees: OrderedSequence[Tree]
) -> Iterator[bytes]:
    name = str(path)
    blobs = FrozenOrderedDict(
        (file.id, file)
        for tree in trees
        if name in tree and isinstance(file := tree / name, Blob)
    )
    return (blob.data for blob in blobs.values())


def _pruned(
    repository: Repository, *, tip: Oid, heads: OrderedSet[Oid], before: int
) -> Oid:
    trees = FrozenList(_protected_trees(repository, heads=heads, before=before))
    notes = _notes(repository, at=tip)
    keep = retained(
        notes, before=before, versions=partial(_versions, trees=trees)
    )
    if keep == notes:
        return tip
    blobs = FrozenOrderedDict(
        (about, repository.create_blob(text)) for about, text in keep.items()
    )
    return repository.create_commit(
        None,
        RECORDER,
        RECORDER,
        "Prune run notes",
        _fanned_tree(repository, previous=None, blobs=blobs),
        [],
    )


def _remote_heads(at: OrderedMapping[str, Oid]) -> OrderedSet[Oid]:
    return FrozenOrderedSet(
        oid for ref, oid in at.items() if ref.startswith("refs/heads/")
    )


def _prune_once(remote: SnapshotRemote, *, before: int) -> bool:
    repository = remote.repository
    ref = _ref(RUNS)
    at = remote.refs(ref, BRANCHES)
    published = at.get(ref)
    branches = _remote_heads(at)
    if repository.is_shallow or not branches:
        raise RunHistoryError
    match remote.fetch_tips(
        (*branches, published), at=at, watching=(ref, BRANCHES)
    ):
        case FrozenList():
            if published is not None:
                _merge(repository, kind=RUNS, incoming=published)
            return _prune_merged(remote, at=at, before=before)
        case _:
            return False


def _prune_merged(
    remote: SnapshotRemote, *, at: OrderedMapping[str, Oid], before: int
) -> bool:
    repository = remote.repository
    match _tip(repository, ref=_ref(RUNS)):
        case None:
            return True
        case tip:
            local = _local_heads(repository)
            protected = FrozenOrderedSet(chain(local, _remote_heads(at)))
            pruned = _pruned(
                repository, tip=tip, heads=protected, before=before
            )
            return _publish_pruned(
                remote, at=at, tip=tip, pruned=pruned, local=local
            )


def _publish_pruned(
    remote: SnapshotRemote,
    *,
    at: OrderedMapping[str, Oid],
    tip: Oid,
    pruned: Oid,
    local: OrderedSet[Oid],
) -> bool:
    ref = _ref(RUNS)
    repository = remote.repository
    target = _snapshot_tip(repository, tip=pruned, published=at.get(ref))
    if remote.refs(ref, BRANCHES) != at or local != _local_heads(repository):
        return False
    if target != at.get(ref) and not _update_notes(
        remote, kind=RUNS, ref=ref, at=at, tip=target
    ):
        return False
    if target != tip:
        _advanced(repository, ref=ref, at=tip, to=target)
    return True


@catching(GitError, OSError, KeyError, ValueError)
def _prune(remote: SnapshotRemote, *, before: int) -> bool:
    return any(_prune_once(remote, before=before) for _ in range(ATTEMPTS))


def prune_runs(remote: SnapshotRemote, *, before: int) -> Synced | Refused:
    result = _prune(remote, before=before)
    if isinstance(result, Err):
        return Refused(kind=RUNS, reason=str(result.error))
    if not result.value:
        return Refused(kind=RUNS, reason="branches or run notes kept changing")
    return Synced(kinds=FrozenList((RUNS,)))


def _published_notes(remote: SnapshotRemote, *, kind: Kind) -> bool:
    ref = _ref(kind)
    watching = (
        (ref, MAIN_REF, MAIN_BACKUP, LEGACY_LEASE)
        if kind == OUTCOMES
        else (ref,)
    )
    at = remote.refs(*watching)
    published = at.get(ref)
    if (
        kind == OUTCOMES
        and published is None
        and (MAIN_REF in at or MAIN_BACKUP in at)
    ):
        raise OutcomeGitError(
            reason=f"Legacy outcomes were retired. Set {OUTCOME_SCOPE}."
        )
    match remote.fetch_tips((published,), at=at, watching=watching):
        case FrozenList() as tips:
            return _replace_notes(remote, kind=kind, ref=ref, at=at, tips=tips)
        case _:
            return False


def _replace_notes(
    remote: SnapshotRemote,
    *,
    kind: Kind,
    ref: str,
    at: OrderedMapping[str, Oid],
    tips: Iterable[Oid],
) -> bool:
    published = at.get(ref)
    for incoming in tips:
        _merge(remote.repository, kind=kind, incoming=incoming)
    tip = _notes_snapshot(remote.repository, ref=ref, published=published)
    return (
        tip is None
        or tip == published
        or _update_notes(remote, kind=kind, ref=ref, at=at, tip=tip)
    )


def _update_notes(
    remote: SnapshotRemote,
    *,
    kind: Kind,
    ref: str,
    at: OrderedMapping[str, Oid],
    tip: Oid,
) -> bool:
    lease = ((LEGACY_LEASE, legacy_lease(remote)),) if kind == OUTCOMES else ()
    return remote.replace_refs(
        at=at, updates=FrozenOrderedDict[str, Oid | None](((ref, tip), *lease))
    )


def _shared_snapshot(remote: SnapshotRemote, *, kind: Kind) -> Refused | None:
    found = _publish_notes(remote, kind=kind)
    if isinstance(found, Err):
        return Refused(kind=kind, reason=str(found.error))
    return (
        None
        if found.value
        else Refused(
            kind=kind, reason=f"the remote {kind.name} ref kept changing"
        )
    )


@catching(OSError, GitError)
def _publish_notes(remote: SnapshotRemote, *, kind: Kind) -> bool:
    return any(_published_notes(remote, kind=kind) for _ in range(ATTEMPTS))


def synced_through(
    repository: Repository,
    *,
    kinds: Iterable[Kind],
    connection: Connection,
    push: Push,
    snapshot_remote: SnapshotRemote | None = None,
) -> Synced | Refused:
    requested = FrozenList(kinds)
    return _outcome(
        requested,
        refusals=(
            _shared_snapshot(snapshot_remote, kind=kind)
            if kind in KINDS and snapshot_remote is not None
            else _shared(
                repository,
                connection=connection,
                kind=kind,
                push=push,
                attempts=ATTEMPTS,
            )
            for kind in requested
        ),
    )


def _remote(repository: Repository, *, name: str) -> Remote:
    named = (each for each in repository.remotes if each.name == name)
    return next(named, None) or repository.remotes.create_anonymous(name)


def _connection(
    repository: Repository, *, remote: str, environment: EnvironmentVariables
) -> Connection | Rejected:
    match credentials(
        _remote(repository, name=remote), environment=environment
    ):
        case Rejected() as rejected:
            return rejected
        case callbacks:
            return Connection(
                repository=repository, remote=remote, callbacks=callbacks
            )


def _rejected(kinds: Iterable[Kind], *, reason: str) -> Synced | Refused:
    return _outcome(
        kinds, refusals=(Refused(kind=kind, reason=reason) for kind in kinds)
    )


def _snapshot_sources(
    connection: SnapshotRemote,
    *,
    scope: OutcomeScope,
) -> None:
    repository = connection.repository
    refs = scope.source_refs()
    with repository.transaction() as updating:
        for ref in refs:
            updating.lock_ref(ref)
        tips = (
            connection.sources(included=scope.included)
            if scope.included
            else connection.sources(scope.number)
        )
        if not tips:
            raise UnavailableSnapshotError
        sources = iter(tips)
        for destination in refs:
            if tip := next(sources, None):
                updating.set_target(destination, tip)
            elif _tip(repository, ref=destination) is not None:
                updating.remove(destination)


def _snapshot_received(connection: SnapshotRemote) -> Refused | None:
    found = _receive_snapshot(connection)
    return (
        Refused(kind=OUTCOMES, reason=str(found.error))
        if isinstance(found, Err)
        else None
    )


@catching(GitError, OSError, ValueError)
def _receive_snapshot(connection: SnapshotRemote) -> None:
    if scope := outcome_scope(connection.environment):
        _snapshot_sources(connection, scope=scope)


class _Exchange(Enum):
    SYNC = auto()
    FETCH = auto()


def _communicated(
    snapshot_remote: SnapshotRemote,
    *,
    kinds: OrderedSequence[Kind],
    exchange: _Exchange,
) -> Synced | Refused:
    repository = snapshot_remote.repository
    remote = snapshot_remote.remote
    environment = snapshot_remote.environment
    bounded = OUTCOMES in kinds and bool(environment.get(OUTCOME_SCOPE))
    if remaining := FrozenList(
        kind for kind in kinds if not bounded or kind != OUTCOMES
    ):
        match _connection(repository, remote=remote, environment=environment):
            case Rejected(reason=reason):
                return _rejected(remaining, reason=reason)
            case connection if exchange is _Exchange.SYNC:
                synced = synced_through(
                    repository,
                    kinds=remaining,
                    connection=connection,
                    push=pushed,
                    snapshot_remote=snapshot_remote,
                )
                if isinstance(synced, Refused):
                    return synced
            case connection:
                if isinstance(
                    received := _outcome(
                        remaining,
                        refusals=(
                            _received(
                                repository, connection=connection, kind=kind
                            )
                            for kind in remaining
                        ),
                    ),
                    Refused,
                ):
                    return received
    refused = _snapshot_received(snapshot_remote) if bounded else None
    return _outcome(kinds, refusals=(refused,))


class SnapshotRemoteFactory(Protocol):
    def __call__(
        self,
        *,
        repository: Repository,
        remote: str,
        environment: ProcessEnvironment,
    ) -> SnapshotRemote: ...


def sync(
    repository: Repository,
    *,
    kinds: Iterable[Kind],
    remote: str,
    environment: ProcessEnvironment,
    snapshot_remote_factory: SnapshotRemoteFactory = SnapshotRemote,
) -> Synced | Refused:
    return _communicated(
        snapshot_remote_factory(
            repository=repository, remote=remote, environment=environment
        ),
        kinds=FrozenList(kinds),
        exchange=_Exchange.SYNC,
    )


def fetched(
    repository: Repository,
    *,
    kinds: Iterable[Kind],
    remote: str,
    environment: ProcessEnvironment,
) -> Synced | Refused:
    return _communicated(
        SnapshotRemote(
            repository=repository, remote=remote, environment=environment
        ),
        kinds=FrozenList(kinds),
        exchange=_Exchange.FETCH,
    )
