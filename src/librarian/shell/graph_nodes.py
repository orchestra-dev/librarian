from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from itertools import chain
from threading import Lock
from typing import Final, assert_never, final
lazy from collections.abc import Callable, Generator, Iterable, Iterator

from std.codec import Json, Tags
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.consumers import related
from std.effect import Steps, do
from std.record import amend, record, stateful, to
from std.result import raised
lazy from std.collections import OrderedMapping
lazy from std.effect import Effect

from librarian.core.digests import Digest
from librarian.core.imports import UsedBy, WholeModule
from librarian.core.indexers import RUST_ANALYZER
from librarian.core.languages import parser_for
from librarian.core.resync import SyncedFilePath
from librarian.core.scip import (
    indexed_grammars,
    indexed_hashes,
    symbol_hashes,
)
from librarian.core.sync import parse_identity, parsed
from librarian.core.tree import Language, RepoPath, language_of, parse_path
from librarian.shell.history_objects import (
    HistoryError,
    Object,
    Update,
    restored,
)
from librarian.shell.index_inputs import IndexDocuments
from librarian.shell.resolution_nodes import Analysis, analyze
from librarian.shell.wire import WireSymbol, wire_symbol
lazy from librarian.core.imports import ImportUsers
lazy from librarian.core.scip import SymbolHashes
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.sync import (
    ParsedFile,
    ParsedFiles,
    ReadFile,
    WorktreeStatus,
)
lazy from librarian.shell.history_objects import Store
lazy from librarian.shell.index_inputs import IndexInput

SYMBOL: Final = Json(WireSymbol, tags=Tags.OMITTED)


def stored_users(users: ImportUsers) -> str | None:
    match users:
        case WholeModule():
            return None
        case UsedBy(symbols=symbols):
            names = FrozenList.of(symbol.to_text() for symbol in symbols)
            return raised(Json.render(names))
        case _:
            assert_never(users)


@final
@record
class _Symbol:
    symbol: str
    name: str
    payload: str

    @classmethod
    def of(cls, symbol: Symbol) -> _Symbol:
        wire = wire_symbol(symbol)
        payload = raised(SYMBOL.render(wire))
        return cls(
            symbol=symbol.id.to_text(),
            name=symbol.id.name,
            payload=payload,
        )


@final
@record
class _Import:
    owner: str
    target: str
    anchor: str
    users: str | None
    deferred: str
    member: str


@final
@record
class _Request:
    requester: str
    name: str
    kind: str


@final
@record
class FileRows:
    path: SyncedFilePath
    symbols: FrozenList[_Symbol]
    names: FrozenList[tuple[str, str]]
    literals: FrozenList[tuple[str, str]]
    readers: FrozenList[str]
    imports: FrozenList[_Import]
    fixtures: FrozenList[tuple[str, str]]
    requests: FrozenList[_Request]

    @classmethod
    def of(cls, path: RepoPath, *, contents: ParsedFile) -> FileRows:
        readers = FrozenList.of(map(str, contents.position_readers))
        return cls(
            path=SyncedFilePath(str(path)),
            symbols=FrozenList.of(
                _Symbol.of(symbol) for symbol in contents.symbols
            ),
            names=FrozenList.of(
                (str(row.src), row.name) for row in contents.names
            ),
            literals=FrozenList.of(
                (str(src), literal)
                for src, literals in contents.literals.items()
                for literal in literals
            ),
            readers=readers,
            imports=FrozenList.of(
                _Import(
                    owner=str(row.owner),
                    target=row.target,
                    anchor=row.anchor.value,
                    users=stored_users(row.users),
                    deferred=row.deferred,
                    member=row.member,
                )
                for row in contents.imports
            ),
            fixtures=FrozenList.of(
                (str(fixture.id), fixture.name) for fixture in contents.fixtures
            ),
            requests=FrozenList.of(
                _Request(
                    requester=str(request.requester),
                    name=request.name,
                    kind=request.kind.value,
                )
                for request in contents.requests
            ),
        )


@final
@record
class _File:
    rows: FileRows
    id: Digest
    addition: tuple[str, Object] | None
    parses: int = 0


@final
@record
class Files:
    rows: FrozenList[FileRows]
    nodes: FrozenOrderedDict[str, Digest]
    parsed: int


FILE: Final = Json(FileRows, tags=Tags.OMITTED)


def _encoded(
    path: RepoPath,
    *,
    data: bytes,
    name: str | None,
    found: ParsedFile | None,
) -> _File:
    contents = (
        found
        if found is not None
        else parsed(path, data=data, parsers=parser_for)
    )
    rows = FileRows.of(path, contents=contents)
    node = Object.encoded(rows, codec=FILE)
    return _File(
        rows=rows,
        id=node.id,
        addition=(name, node) if name is not None else None,
        parses=int(found is None),
    )


type SharedParse = Callable[[RepoPath, bytes], _File]
type ProjectParses = Callable[[str], SharedParse]
_PROJECT: Final = ContextVar[ProjectParses | None](
    "librarian_project_parses", default=None
)
MAX_ROW_BYTES: Final = 128 * 1024
RECENT_PARSES: Final = 2048


@final
class _SharedParse:
    def __init__(self, name: str) -> None:
        self.name: Final = name
        self.lock: Final = Lock()
        self.cached: _File | None = None

    def remember(self, result: _File) -> None:
        if result.addition is None:
            return
        _, node = result.addition
        if len(node.data) <= MAX_ROW_BYTES:
            self.cached = amend(result, to(_File, parses=0))

    def read(self, path: RepoPath, data: bytes) -> _File:
        with self.lock:
            if self.cached is not None:
                return self.cached
            result = _encoded(path, data=data, name=self.name, found=None)
            self.remember(result)
            return result


@contextmanager
def project_parses() -> Generator[None]:
    slots = lru_cache(maxsize=RECENT_PARSES)(_SharedParse)
    lock = Lock()

    def shared(name: str) -> SharedParse:
        with lock:
            return slots(name).read

    with _PROJECT.set(shared):
        yield


@do
def _sharing[T, E](
    work: Effect[T, E],
    *,
    parses: ProjectParses | None,
) -> Steps[T, E]:
    _ = _PROJECT.set(parses)
    done = yield from work
    return done


def sharing_parses[T, E](work: Effect[T, E]) -> Effect[T, E]:
    return _sharing(work, parses=_PROJECT.get())


@final
@stateful
class _SourceRows:
    parser: Digest | None
    prepared: ParsedFiles
    project: ProjectParses | None


def _file(
    store: Store,
    file: ReadFile,
    *,
    path: RepoPath,
    options: _SourceRows,
) -> _File:
    parser = options.parser
    prepared = options.prepared
    identity = parse_identity(file.path, data=file.data)
    name = f"parses/{parser}/{identity}" if parser is not None else None
    if name is not None and (known := store.target(name)):
        return _File(
            rows=restored(store, known, codec=FILE),
            id=known,
            addition=None,
        )
    found = prepared.get(identity) if parser is not None else None
    if (
        name is not None
        and found is None
        and (project := options.project) is not None
    ):
        return project(name)(path, file.data)
    return _encoded(path, data=file.data, name=name, found=found)


def files_for(
    store: Store,
    files: Iterable[ReadFile],
    *,
    status: WorktreeStatus | None,
    prepared: ParsedFiles,
    parser: Digest | None,
) -> Files:
    private = _SourceRows(parser=parser, prepared=prepared, project=None)
    shared = amend(private, to(_SourceRows, project=_PROJECT.get()))
    found = FrozenOrderedDict.of_pairs(
        (
            file.path,
            _file(
                store,
                file,
                path=path,
                options=shared
                if status is not None
                and status.unchanged.get(file.path) == file.hash
                else private,
            ),
        )
        for file in files
        if isinstance(path := parse_path(file.path), RepoPath)
    )
    if additions := FrozenOrderedDict.of_pairs(
        file.addition
        for path, file in found.items()
        if (status is None or path not in status.untracked)
        and file.addition is not None
    ):
        store.publish(
            (
                Update(name=name, expected=None, target=node.id)
                for name, node in additions.items()
            ),
            objects=additions.values(),
        )
    return Files(
        rows=FrozenList.of(file.rows for file in found.values()),
        nodes=FrozenOrderedDict.of_pairs(
            (str(path), file.id) for path, file in found.items()
        ),
        parsed=sum(file.parses for file in found.values()),
    )


@final
@record
class _Hashes:
    symbol: str
    signature: Digest
    body: Digest

    @classmethod
    def of(cls, item: SymbolHashes) -> _Hashes:
        return cls(
            symbol=str(item.id), signature=item.signature, body=item.body
        )


@final
@record
class _Reference:
    source: str
    target: str
    kind: str
    path: SyncedFilePath
    site: str


@final
@record
class IndexedFile:
    definitions: FrozenList[_Hashes]
    references: FrozenList[_Reference]


@final
@record
class Index:
    grammars: str
    files: FrozenOrderedDict[SyncedFilePath, Digest]


INDEXED: Final = Json(IndexedFile, tags=Tags.OMITTED)
INDEX: Final = Json(Index, tags=Tags.OMITTED)


def _indexed_files(
    selection: Analysis,
) -> Iterator[tuple[SyncedFilePath, IndexedFile]]:
    loaded = selection.contents
    rust = RUST_ANALYZER in loaded.meta.indexers

    def covered(item: SymbolHashes) -> bool:
        if rust and language_of(item.id.path) is Language.RUST:
            return item.id in selection.rust_definitions
        return True

    symbols = (
        (item.id.path, _Hashes.of(item))
        for item in indexed_hashes(loaded.meta)
        if covered(item)
    ) ^ related()
    edges = (
        (
            edge.src.path,
            _Reference(
                source=str(edge.src),
                target=str(edge.dst),
                kind=edge.kind.value,
                path=SyncedFilePath(str(edge.path)),
                site=edge.site.value,
            ),
        )
        for edge in loaded.edges
    ) ^ related()
    paths = FrozenOrderedSet.of(
        chain((item.path for item in loaded.meta.files), symbols, edges)
    )
    return (
        (
            SyncedFilePath(str(path)),
            IndexedFile(
                definitions=FrozenList.of(symbols.get(path, ())),
                references=FrozenList.of(edges.get(path, ())),
            ),
        )
        for path in paths
    )


@final
@record
class Resolved:
    id: Digest
    index: Index
    loaded: FrozenOrderedDict[SyncedFilePath, IndexedFile]
    recomputed: FrozenOrderedSet[str] = FrozenOrderedSet()

    def file(
        self,
        store: Store,
        path: SyncedFilePath,
        *,
        digest: Digest,
    ) -> IndexedFile:
        return self.loaded.get(path) or restored(store, digest, codec=INDEXED)


def _kept(
    store: Store,
    source: IndexInput,
    *,
    previous: Digest | None,
) -> Iterator[tuple[SyncedFilePath, Digest]]:
    if previous is None:
        return
    current = source.meta.snapshots()
    before = restored(store, previous, codec=INDEX)
    yield from (
        (path, digest)
        for path, digest in before.files.items()
        if path in current
    )


def _revised(
    store: Store,
    *,
    selection: Analysis,
    kept: OrderedMapping[SyncedFilePath, Digest],
) -> Iterator[tuple[SyncedFilePath, IndexedFile]]:
    for name, symbols in selection.revised.items():
        path = SyncedFilePath(name)
        match kept.get(path):
            case None:
                raise HistoryError(reason=f"Missing indexed file {path}")
            case digest:
                prior = restored(store, digest, codec=INDEXED)
        versions = symbol_hashes(symbols)
        covered = FrozenOrderedSet.of(item.symbol for item in prior.definitions)
        yield (
            path,
            IndexedFile(
                definitions=FrozenList.of(
                    _Hashes.of(item)
                    for item in versions
                    if str(item.id) in covered
                ),
                references=prior.references,
            ),
        )


def index_for(
    store: Store,
    stamp: str | None,
    *,
    contents: Callable[[], IndexInput],
    previous: str | None,
) -> Resolved:
    name = f"indexes/2/{stamp}"
    if stamp is not None and (known := store.target(name)):
        return Resolved(
            id=known,
            index=restored(store, known, codec=INDEX),
            loaded=FrozenOrderedDict(),
        )
    source = contents()
    prior = (
        store.target(f"indexes/2/{previous}")
        if previous is not None and isinstance(source, IndexDocuments)
        else None
    )
    selection = (
        analyze(store, source, previous=previous if prior is not None else None)
        if isinstance(source, IndexDocuments)
        else Analysis(contents=source)
    )
    kept = FrozenOrderedDict.of_pairs(_kept(store, source, previous=prior))
    entries = chain(
        _indexed_files(selection),
        _revised(store, selection=selection, kept=kept),
    )
    files = FrozenOrderedDict.of_pairs(entries)
    nodes = FrozenOrderedDict.of_pairs(
        (path, Object.encoded(file, codec=INDEXED))
        for path, file in files.items()
    )
    updated = kept | FrozenOrderedDict.of_pairs(
        (path, node.id) for path, node in nodes.items()
    )
    ordered_indexed_grammars = sorted(indexed_grammars(source.meta))
    ordered_items = sorted(updated.items())
    index = Index(
        grammars=" ".join(ordered_indexed_grammars),
        files=FrozenOrderedDict.of_pairs(ordered_items),
    )
    root = Object.encoded(index, codec=INDEX)
    if stamp is not None:
        roots = FrozenOrderedDict.of_pairs(selection.roots(stamp, index=root))
        objects = chain(selection.objects, nodes.values(), roots.values())
        store.publish(
            (
                Update(name=key, expected=None, target=node.id)
                for key, node in roots.items()
            ),
            objects=objects,
        )
    return Resolved(
        id=root.id, index=index, loaded=files, recomputed=selection.recomputed
    )
