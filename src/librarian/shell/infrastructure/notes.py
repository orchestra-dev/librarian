from functools import lru_cache, partial
from hashlib import sha1
from json import dumps
from time import monotonic, sleep
from typing import Final, Protocol, final
lazy from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence

from pydantic import TypeAdapter, ValidationError
from pygit2 import (
    Blob,
    Commit,
    GitError,
    KeypairFromAgent,
    Object,
    Oid,
    RemoteCallbacks,
    Repository,
    Signature,
    Tree,
    TreeBuilder,
    UserPass,
)
from pygit2.enums import FileMode
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from pygit2.remotes import Remote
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
from librarian.shell.wire import (
    WireCaseRun,
    WireModuleRun,
    WireObserved,
    wire_case,
    wire_module,
    wire_observed,
)
lazy from librarian.core.digests import Digest
lazy from librarian.core.keys import Key
lazy from librarian.core.outcomes import Noted, Observed
lazy from librarian.core.recordings import CaseName, ModuleName, Recording

RECORDER: Final = Signature("librarian", "librarian@localhost")
ATTEMPTS: Final = 3
CONTENDED_SECONDS: Final = 60.0
BACKOFF_SECONDS: Final = 0.002
CONTENDED_ATTEMPTS: Final = 1000
MERGED: Final = "Merge notes"
SQUASHED: Final = "Squash notes"
FANOUT: Final = 2
RUNS: Final = Kind(name="runs", merge=Accumulate())
OUTCOMES: Final = Kind(name="outcomes", merge=Accumulate())
KINDS: Final = (RUNS, OUTCOMES)
CASE_WIRE: Final = TypeAdapter(WireCaseRun)
MODULE_WIRE: Final = TypeAdapter(WireModuleRun)
OBSERVED_WIRE: Final = TypeAdapter(WireObserved)
TOKENS: Final = ("GH_TOKEN", "GITHUB_TOKEN")
ACCESS_USER: Final = "x-access-token"
SSH_USER: Final = "git"
UNSIGNED_HTTPS: Final = "set GH_TOKEN or GITHUB_TOKEN to sync notes over https"


def _ref(kind: Kind) -> str:
    return f"refs/notes/librarian-{kind.name}"


def _incoming(kind: Kind) -> str:
    return f"{_ref(kind)}-incoming"


def _message(repository: Repository, *, about: Digest, kind: Kind) -> str:
    try:
        return repository.lookup_note(about, _ref(kind)).message
    except KeyError:
        return ""


def _decoded[T](wire: TypeAdapter[T], *, text: str) -> T | None:
    try:
        return wire.validate_json(text)
    except ValidationError:
        return None


def _lines[T](wire: TypeAdapter[T], *, text: str) -> FrozenList[T]:
    decoded = (_decoded(wire, text=line) for line in text.splitlines())
    return FrozenList(each for each in decoded if each is not None)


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
        found = _message(self.repository, about=about, kind=self.kind)
        return _decoded(self.wire, text=found) if found else None


@final
@record
class Log[T]:
    repository: Repository
    kind: Kind
    wire: TypeAdapter[T]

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
                _lines(self.wire, text=(text := noted.get(about, ""))), value
            )
        )

    def get(self, about: Digest) -> FrozenList[T]:
        found = _message(self.repository, about=about, kind=self.kind)
        return _lines(self.wire, text=found)


def _about_key(key: Key) -> Digest:
    return Digest(sha1(key.encode(), usedforsecurity=False).hexdigest())


def _observed(text: str) -> FrozenList[Observed]:
    noted = _lines(OBSERVED_WIRE, text=text)
    return FrozenList(each.observed for each in noted)


@lru_cache(maxsize=1)
def _noted_tree(repository: Repository, *, tip: Oid | None) -> Tree | None:
    found = repository.get(tip) if tip is not None else None
    return found.peel(Tree) if found is not None else None


def _subtree(tree: Tree | None, *, head: str) -> Tree | None:
    match tree / head if tree is not None and head in tree else None:
        case Tree() as found:
            return found
        case _:
            return None


def _found(
    tree: Tree | None, *, abouts: Sequence[str]
) -> Iterator[tuple[str, Object]]:
    if tree is None:
        return
    flat = FrozenOrderedSet(about for about in abouts if about in tree)
    for about in flat:
        yield about, tree / about
    heads = group(
        FrozenList(
            (about[:FANOUT], about[FANOUT:])
            for about in abouts
            if about not in flat
        )
    )
    for head, rests in heads.items():
        below = _found(_subtree(tree, head=head), abouts=FrozenList(rests))
        for rest, entry in below:
            yield f"{head}{rest}", entry


def _texts(
    found: Iterable[tuple[str, Object]],
) -> FrozenOrderedDict[str, str]:
    return FrozenOrderedDict(
        (about, entry.peel(Blob).data.decode()) for about, entry in found
    )


@final
@record
class Outcomes:
    repository: Repository

    @property
    def _log(self) -> Log[WireObserved]:
        return Log(
            repository=self.repository, kind=OUTCOMES, wire=OBSERVED_WIRE
        )

    def put(self, observed: Mapping[Key, Observed]) -> None:
        self._log.add(
            FrozenOrderedDict(
                (_about_key(key), wire_observed(seen))
                for key, seen in observed.items()
            ),
            known=_same_outcome,
        )

    def noted(
        self, keys: Iterable[Key]
    ) -> FrozenOrderedDict[Key, Noted | None]:
        wanted = FrozenOrderedDict((key, _about_key(key)) for key in keys)
        tip = _tip(self.repository, ref=_ref(OUTCOMES))
        texts = _texts(
            _found(
                _noted_tree(self.repository, tip=tip),
                abouts=FrozenList(wanted.values()),
            )
        )
        return FrozenOrderedDict(
            (key, agreed(_observed(texts.get(about, ""))))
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
) -> None:
    ref = _ref(kind)
    with repository.transaction() as moving:
        moving.lock_ref(ref)
        tip = _tip(repository, ref=ref)
        noted = _noted_tree(repository, tip=tip)
        found = FrozenList(_found(noted, abouts=FrozenList(abouts)))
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
            list[Oid]((tip,) if tip is not None else ()),
        )
        moving.set_target(ref, commit)


def _noted_at_once(
    repository: Repository,
    *,
    kind: Kind,
    abouts: OrderedSet[str],
    notes: Callable[[Mapping[str, str]], Mapping[str, str]],
) -> None:
    _contended(
        partial(_noted_once, repository, kind=kind, abouts=abouts, notes=notes),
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


def pushed(connection: Connection, *, ref: str, tip: Oid) -> Rejected | None:
    try:
        connection.fresh_remote().push(
            list[str]((f"{ref}:{ref}",)), callbacks=connection.callbacks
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


def _bucket(
    repository: Repository, *, previous: Tree | None
) -> TreeBuilder:
    if previous is None:
        return repository.TreeBuilder()
    if not any(isinstance(entry, Tree) for entry in previous):
        return repository.TreeBuilder(previous)
    builder = repository.TreeBuilder()
    for about, blob in _blobs(previous).items():
        builder.insert(about, blob, FileMode.BLOB)
    return builder


def _bucket_with_notes(
    repository: Repository,
    *,
    previous: Tree | None,
    blobs: OrderedSet[tuple[str, Oid]],
) -> Oid:
    bucket = _bucket(repository, previous=previous)
    for about, blob in blobs:
        bucket.insert(about, blob, FileMode.BLOB)
    return bucket.write()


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
            repository, previous=_subtree(previous, head=head), blobs=notes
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
    if _advertised(connection, ref=_ref(kind)) is None:
        return None
    incoming = _incoming(kind)
    _ = connection.fresh_remote().fetch(
        list[str]((f"{_ref(kind)}:{incoming}",)), callbacks=connection.callbacks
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
    match push(connection, ref=_ref(kind), tip=tip):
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


def synced_through(
    repository: Repository,
    *,
    kinds: Sequence[Kind],
    connection: Connection,
    push: Push,
) -> Synced | Refused:
    return _outcome(
        kinds,
        refusals=(
            _shared(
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


def sync(
    repository: Repository,
    *,
    kinds: Sequence[Kind],
    remote: str,
    environment: Mapping[str, str],
) -> Synced | Refused:
    match _connection(repository, remote=remote, environment=environment):
        case Rejected(reason=reason):
            return _rejected(kinds, reason=reason)
        case connection:
            return synced_through(
                repository, kinds=kinds, connection=connection, push=pushed
            )


def fetched(
    repository: Repository,
    *,
    kinds: Sequence[Kind],
    remote: str,
    environment: Mapping[str, str],
) -> Synced | Refused:
    match _connection(repository, remote=remote, environment=environment):
        case Rejected(reason=reason):
            return _rejected(kinds, reason=reason)
        case connection:
            return _outcome(
                kinds,
                refusals=(
                    _received(repository, connection=connection, kind=kind)
                    for kind in kinds
                ),
            )
