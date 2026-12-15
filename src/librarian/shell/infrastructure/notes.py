from contextlib import suppress
from functools import lru_cache, partial
from hashlib import sha1
from json import dumps
from re import fullmatch
from time import monotonic, sleep
from typing import Final, Protocol, final, override
lazy from collections.abc import (
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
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
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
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
from librarian.core.outcomes import agreed
from librarian.core.recordings import case_names, module_name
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
from librarian.shell.wire import (
    WireCaseRun,
    WireModuleRun,
    wire_case,
    wire_module,
    wire_observed,
)
lazy from librarian.core.digests import Digest
lazy from librarian.core.keys import Key
lazy from librarian.core.outcomes import Noted, Observed
lazy from librarian.core.recordings import CaseName, ModuleName, Recording
lazy from librarian.shell.infrastructure.outcome_notes.snapshots import noted
lazy from librarian.shell.wire import WireObserved

CONTENDED_SECONDS: Final = 60.0
BACKOFF_SECONDS: Final = 0.002
CONTENDED_ATTEMPTS: Final = 1000
MERGED: Final = "Merge notes"
SQUASHED: Final = "Squash notes"
OUTCOMES: Final = OUTCOME_KIND
OBSERVED_WIRE: Final = WIRE_OBSERVATION
RUNS: Final = Kind(name="runs", merge=Accumulate())
KINDS: Final = (RUNS, OUTCOMES)
CASE_WIRE: Final = TypeAdapter(WireCaseRun)
MODULE_WIRE: Final = TypeAdapter(WireModuleRun)
ACCESS_USER: Final = "x-access-token"
SSH_USER: Final = "git"
UNSIGNED_HTTPS: Final = "set GH_TOKEN or GITHUB_TOKEN to sync notes over https"
OUTCOME_SCOPE: Final = "LIBRARIAN_OUTCOME_SCOPE"
OUTCOME_REVISION: Final = "LIBRARIAN_OUTCOME_REVISION"
WORKTREE_OUTCOMES: Final = "refs/worktree/librarian/outcomes"


def _ref(kind: Kind) -> str:
    return f"refs/notes/librarian-{kind.name}"


def _incoming(kind: Kind) -> str:
    return f"{_ref(kind)}-incoming"


def _message(repository: Repository, *, about: Digest, ref: str) -> str:
    try:
        return repository.lookup_note(about, ref).message
    except KeyError:
        return ""


@final
@record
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


@final
@record
class Log[T]:
    repository: Repository
    kind: Kind
    wire: TypeAdapter[T]
    target: str | None = None

    def add(
        self,
        values: Mapping[Digest, T],
        *,
        known: Callable[[Sequence[T], T], bool] = lambda _noted, _value: False,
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
        noted: Mapping[str, str],
        *,
        values: Mapping[Digest, T],
        known: Callable[[Sequence[T], T], bool],
    ) -> FrozenOrderedDict[str, str]:
        return FrozenOrderedDict(
            (about, f"{text}{self.wire.dump_json(value).decode()}\n")
            for about, value in values.items()
            if not known(
                lines(self.wire, text=(text := noted.get(about, ""))), value
            )
        )

    def get(self, about: Digest) -> FrozenList[T]:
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
) -> FrozenOrderedDict[str, str]:
    return FrozenOrderedDict(
        (about, entry.peel(Blob).data.decode()) for about, entry in found
    )


@final
@record
class OutcomeScope:
    name: str
    number: int | None = None
    included: FrozenList[int] = FrozenList()

    @property
    def writable(self) -> bool:
        return not self.included

    def staged_ref(self, revision: Oid) -> str:
        return f"{WORKTREE_OUTCOMES}/{self.name}/local/{revision}"

    def source_refs(self) -> FrozenList[str]:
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


def outcome_scope(environment: Mapping[str, str]) -> OutcomeScope | None:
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
            included = FrozenList(
                FrozenOrderedSet(
                    int(part)
                    for part in scope.removeprefix("merge/").split(",")
                )
            )
            return OutcomeScope(name=scope, included=included)
        case _:
            raise InvalidOutcomeScopeError


def staged_tip(
    repository: Repository, *, revision: Oid, environment: Mapping[str, str]
) -> Oid | None:
    scope = outcome_scope(environment)
    if scope is None or not scope.writable:
        return None
    return _tip(repository, ref=scope.staged_ref(revision))


def clear_published_staging(
    repository: Repository,
    *,
    revision: Oid,
    environment: Mapping[str, str],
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
    ref = scope.staged_ref(revision)
    try:
        with repository.transaction() as updating:
            updating.lock_ref(ref)
            if _tip(repository, ref=ref) != staged:
                return False
            updating.remove(ref)
    except GitError, OSError:
        return False
    return True


def outcomes_at(
    repository: Repository, *, environment: Mapping[str, str]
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


@final
@record
class Outcomes:
    repository: Repository
    local: str | None = None
    sources: FrozenList[str] = FrozenList()

    @property
    def _log(self) -> Log[WireObserved]:
        return Log(
            repository=self.repository,
            kind=OUTCOMES,
            wire=OBSERVED_WIRE,
            target=self.local,
        )

    def put(self, observed: Mapping[Key, Observed]) -> None:
        if self.sources and self.local is None:
            return
        self._log.add(
            FrozenOrderedDict(
                (about_key(key), wire_observed(seen))
                for key, seen in observed.items()
            ),
            known=_same_outcome,
        )

    def noted(
        self, keys: Iterable[Key]
    ) -> FrozenOrderedDict[Key, Noted | None]:
        if self.sources:
            refs = (
                (*self.sources, self.local)
                if self.local is not None
                else self.sources
            )
            return noted(
                self.repository,
                keys=keys,
                sources=(
                    tip
                    for ref in refs
                    if (tip := _tip(self.repository, ref=ref)) is not None
                ),
            )
        wanted = FrozenOrderedDict((key, about_key(key)) for key in keys)
        tip = _tip(self.repository, ref=_ref(OUTCOMES))
        texts = _texts(
            found_notes(
                _noted_tree(self.repository, tip=tip),
                abouts=FrozenList(wanted.values()),
            )
        )
        return FrozenOrderedDict(
            (key, agreed(decode_observations(texts.get(about, ""))))
            for key, about in wanted.items()
        )


def _about_names(*names: str | None) -> Digest:
    text = dumps(names)
    return Digest(sha1(text.encode(), usedforsecurity=False).hexdigest())


def _about_case(name: CaseName) -> Digest:
    return _about_names(
        "case", str(name.test), name.case, name.body, name.module
    )


def _about_module(name: ModuleName) -> Digest:
    return _about_names("module", str(name.path), name.body)


def _run_lines(recording: Recording) -> FrozenList[tuple[str, str]]:
    module = recording.module
    return FrozenList((
        (
            _about_module(module_name(module)),
            MODULE_WIRE.dump_json(wire_module(module)).decode(),
        ),
        *(
            (
                _about_case(name),
                CASE_WIRE.dump_json(wire_case(name, ran=ran)).decode(),
            )
            for name, ran in case_names(recording).items()
        ),
    ))


def _appending(
    lines: Mapping[str, OrderedSet[str]],
) -> Callable[[Mapping[str, str]], Mapping[str, str]]:
    return partial(_appended, lines=lines)


def _appended(
    noted: Mapping[str, str], *, lines: Mapping[str, OrderedSet[str]]
) -> FrozenOrderedDict[str, str]:
    added = (
        (about, text, new - FrozenOrderedSet(text.splitlines()))
        for about, new in lines.items()
        for text in (noted.get(about, ""),)
    )
    return FrozenOrderedDict(
        (about, text + "".join(f"{line}\n" for line in new))
        for about, text, new in added
        if new
    )


def _replacing(
    notes: Mapping[str, str],
) -> Callable[[Mapping[str, str]], Mapping[str, str]]:
    return lambda _noted: notes


def _same_outcome(noted: Sequence[WireObserved], value: WireObserved) -> bool:
    return any(
        each.observed.outcome == value.observed.outcome for each in noted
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
    try:
        write()
    except OSError, GitError:
        return False
    return True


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
    notes: Callable[[Mapping[str, str]], Mapping[str, str]],
    target: str | None,
) -> None:
    ref = target or _ref(kind)
    with repository.transaction() as moving:
        moving.lock_ref(ref)
        tip = _tip(repository, ref=ref)
        noted = _noted_tree(repository, tip=tip)
        found = FrozenList(found_notes(noted, abouts=FrozenList(abouts)))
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
    notes: Callable[[Mapping[str, str]], Mapping[str, str]],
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
@record
class RecordingNotes:
    repository: Repository

    def put(self, recordings: Sequence[Recording]) -> None:
        lines = group(
            FrozenList(line for each in recordings for line in _run_lines(each))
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
@record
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
    remote: Remote, *, environment: Mapping[str, str]
) -> RemoteCallbacks | Rejected:
    url = remote.url or ""
    tokens = (environment.get(name) for name in TOKENS)
    token = next((each for each in tokens if each), None)
    user = _ssh_user(url)
    try:
        if url.startswith("https://"):
            if token is None:
                return Rejected(reason=UNSIGNED_HTTPS)
            return RemoteCallbacks(credentials=UserPass(ACCESS_USER, token))
        if user is not None:
            return RemoteCallbacks(credentials=KeypairFromAgent(user))
        return RemoteCallbacks()
    except GitError as failed:
        return Rejected(reason=str(failed))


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
    try:
        connection.fresh_remote().push(
            list[str]((f"{ref}:{ref}",)), callbacks=callbacks
        )
        kept = _advertised(connection, ref=ref)
    except GitError as failed:
        return Rejected(reason=str(failed))
    if kept == tip:
        return None
    return Rejected(reason=f"the remote kept {kept} for {ref}")


def _leaves(tree: Tree, *, prefix: str) -> Iterator[tuple[str, Object]]:
    for entry in tree:
        path = f"{prefix}{entry.name}"
        match entry:
            case Tree():
                yield from _leaves(entry, prefix=path)
            case _:
                yield path, entry


def _blobs(tree: Tree, *, prefix: str = "") -> FrozenOrderedDict[str, Oid]:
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
    blobs: Mapping[str, Oid],
) -> Oid:
    if previous is not None and not _fanned(previous):
        return _fanned_tree(
            repository, previous=None, blobs=_blobs(previous) | blobs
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
        (about, repository.create_blob(note))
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
    try:
        return _fetched(repository, connection=connection, kind=kind)
    except GitError as failed:
        return Refused(kind=kind, reason=str(failed))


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
    kinds: Sequence[Kind], *, refusals: Iterable[Refused | None]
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
    commit = repository[tip].peel(Commit)
    tree = commit.tree
    fanned = _fanned(tree)
    remote = repository[published].peel(Commit) if published else None
    if (
        remote is not None
        and not remote.parent_ids
        and remote.tree_id == tree.id
    ):
        snapshot = remote.id
    elif not commit.parent_ids and fanned:
        return tip
    else:
        snapshot = repository.create_commit(
            None,
            RECORDER,
            RECORDER,
            SQUASHED,
            tree.id
            if fanned
            else _fanned_tree(
                repository, previous=tree, blobs=FrozenOrderedDict()
            ),
            [],
        )
    if snapshot != tip:
        with suppress(MovedNotesError, GitError):
            _advanced(repository, ref=ref, at=tip, to=snapshot)
    return snapshot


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
    tips = remote.fetch_tips((published,), at=at, watching=watching)
    if not isinstance(tips, FrozenList):
        return False
    for incoming in tips:
        _merge(remote.repository, kind=kind, incoming=incoming)
    tip = _notes_snapshot(remote.repository, ref=ref, published=published)
    if tip is None or tip == published:
        return True
    lease = ((LEGACY_LEASE, legacy_lease(remote)),) if kind == OUTCOMES else ()
    return remote.replace_refs(
        at=at, updates=FrozenOrderedDict(((ref, tip), *lease))
    )


def _shared_snapshot(remote: SnapshotRemote, *, kind: Kind) -> Refused | None:
    try:
        for _ in range(ATTEMPTS):
            if _published_notes(remote, kind=kind):
                return None
    except (OSError, GitError) as failed:
        return Refused(kind=kind, reason=str(failed))
    return Refused(
        kind=kind, reason=f"the remote {kind.name} ref kept changing"
    )


def synced_through(
    repository: Repository,
    *,
    kinds: Sequence[Kind],
    connection: Connection,
    push: Push,
    snapshot_remote: SnapshotRemote | None = None,
) -> Synced | Refused:
    return _outcome(
        kinds,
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
            for kind in kinds
        ),
    )


def _remote(repository: Repository, *, name: str) -> Remote:
    named = (each for each in repository.remotes if each.name == name)
    return next(named, None) or repository.remotes.create_anonymous(name)


def _connection(
    repository: Repository, *, remote: str, environment: Mapping[str, str]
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


def _rejected(kinds: Sequence[Kind], *, reason: str) -> Synced | Refused:
    return _outcome(
        kinds, refusals=(Refused(kind=kind, reason=reason) for kind in kinds)
    )


def _snapshot_sources(
    repository: Repository,
    *,
    remote: str,
    environment: Mapping[str, str],
    scope: OutcomeScope,
) -> None:
    connection = SnapshotRemote(
        repository=repository, remote=remote, environment=environment
    )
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


def _snapshot_received(
    repository: Repository, *, remote: str, environment: Mapping[str, str]
) -> Refused | None:
    try:
        scope = outcome_scope(environment)
        if scope is not None:
            _snapshot_sources(
                repository, remote=remote, environment=environment, scope=scope
            )
    except (GitError, OSError, ValueError) as failed:
        return Refused(kind=OUTCOMES, reason=str(failed))
    return None


def _communicated(
    repository: Repository,
    *,
    kinds: Sequence[Kind],
    remote: str,
    environment: Mapping[str, str],
    sharing: bool,
) -> Synced | Refused:
    bounded = OUTCOMES in kinds and bool(environment.get(OUTCOME_SCOPE))
    if remaining := FrozenList(
        kind for kind in kinds if not bounded or kind != OUTCOMES
    ):
        match _connection(repository, remote=remote, environment=environment):
            case Rejected(reason=reason):
                return _rejected(remaining, reason=reason)
            case connection if sharing:
                synced = synced_through(
                    repository,
                    kinds=remaining,
                    connection=connection,
                    push=pushed,
                    snapshot_remote=SnapshotRemote(
                        repository=repository,
                        remote=remote,
                        environment=environment,
                    ),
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
    refused = (
        _snapshot_received(repository, remote=remote, environment=environment)
        if bounded
        else None
    )
    return _outcome(kinds, refusals=(refused,))


def sync(
    repository: Repository,
    *,
    kinds: Sequence[Kind],
    remote: str,
    environment: Mapping[str, str],
) -> Synced | Refused:
    return _communicated(
        repository,
        kinds=kinds,
        remote=remote,
        environment=environment,
        sharing=True,
    )


def fetched(
    repository: Repository,
    *,
    kinds: Sequence[Kind],
    remote: str,
    environment: Mapping[str, str],
) -> Synced | Refused:
    return _communicated(
        repository,
        kinds=kinds,
        remote=remote,
        environment=environment,
        sharing=False,
    )
