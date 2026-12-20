from itertools import chain
from json import dumps
from typing import Final, assert_never, final
lazy from collections.abc import Callable, Iterable, Iterator

from pydantic import TypeAdapter
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedSet

from librarian.core.digests import Digest, chunks_digest, source_chunks
from librarian.core.grouping import group
from librarian.core.imports import UsedBy, WholeModule
from librarian.core.languages import parser_for
from librarian.core.resolution import ResolutionGraph
from librarian.core.resync import SyncedFilePath
from librarian.core.scip import (
    IndexContents,
    IndexDocuments,
    indexed_grammars,
    indexed_hashes,
)
from librarian.core.sync import parsed
from librarian.core.tree import RepoPath, parse_path
from librarian.shell.history_objects import Object, Update
from librarian.shell.index_wire import SNAPSHOT, wire_snapshot
from librarian.shell.wire import WireSymbol, wire_symbol
lazy from librarian.core.imports import ImportUsers
lazy from librarian.core.scip import IndexInput
lazy from librarian.core.sync import ReadFile
lazy from librarian.shell.history_objects import Store

SYMBOL: Final = TypeAdapter[WireSymbol](WireSymbol)


def stored_users(users: ImportUsers) -> str | None:
    match users:
        case WholeModule():
            return None
        case UsedBy(symbols=symbols):
            return dumps(FrozenList(map(str, symbols)))
        case _:
            assert_never(users)


@final
@record
class _Symbol:
    symbol: str
    name: str
    payload: str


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
    def of(cls, path: RepoPath, *, data: bytes) -> FileRows:
        contents = parsed(path, data=data, parsers=parser_for)
        return cls(
            path=SyncedFilePath(str(path)),
            symbols=FrozenList(
                _Symbol(
                    symbol=str(symbol.id),
                    name=symbol.id.name,
                    payload=SYMBOL.dump_json(wire_symbol(symbol)).decode(),
                )
                for symbol in contents.symbols
            ),
            names=FrozenList(
                (str(row.src), row.name) for row in contents.names
            ),
            literals=FrozenList(
                (str(src), literal)
                for src, literals in contents.literals.items()
                for literal in literals
            ),
            readers=FrozenList(map(str, contents.position_readers)),
            imports=FrozenList(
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
            fixtures=FrozenList(
                (str(fixture.id), fixture.name) for fixture in contents.fixtures
            ),
            requests=FrozenList(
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


@final
@record
class Files:
    rows: FrozenList[FileRows]
    nodes: FrozenOrderedDict[str, Digest]
    parsed: int


FILE: Final = TypeAdapter(FileRows)


def _file(store: Store, file: ReadFile, *, path: RepoPath) -> _File:
    identity = chunks_digest(source_chunks(file.path, data=file.data))
    name = f"parses/1/{identity}"
    if known := store.target(name):
        return _File(
            rows=FILE.validate_json(store.read(known)), id=known, addition=None
        )
    rows = FileRows.of(path, data=file.data)
    node = Object.of(FILE.dump_json(rows))
    return _File(rows=rows, id=node.id, addition=(name, node))


def files_for(
    store: Store, files: Iterable[ReadFile], *, untracked: OrderedSet[str]
) -> Files:
    found = FrozenOrderedDict(
        (file.path, _file(store, file, path=path))
        for file in files
        if isinstance(path := parse_path(file.path), RepoPath)
    )
    if additions := FrozenOrderedDict(
        file.addition
        for path, file in found.items()
        if path not in untracked and file.addition is not None
    ):
        store.publish(
            (
                Update(name=name, expected=None, target=node.id)
                for name, node in additions.items()
            ),
            objects=additions.values(),
        )
    return Files(
        rows=FrozenList(file.rows for file in found.values()),
        nodes=FrozenOrderedDict(
            (str(path), file.id) for path, file in found.items()
        ),
        parsed=sum(1 for file in found.values() if file.addition is not None),
    )


@final
@record
class _Hashes:
    symbol: str
    signature: Digest
    body: Digest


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


INDEXED: Final = TypeAdapter(IndexedFile)
INDEX: Final = TypeAdapter(Index)


def _indexed_files(
    loaded: IndexContents,
) -> Iterator[tuple[SyncedFilePath, IndexedFile]]:
    symbols = group(
        (
            item.id.path,
            _Hashes(
                symbol=str(item.id), signature=item.signature, body=item.body
            ),
        )
        for item in indexed_hashes(loaded.meta)
    )
    edges = group(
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
    )
    paths = FrozenOrderedSet(
        chain((item.path for item in loaded.meta.files), symbols, edges)
    )
    return (
        (
            SyncedFilePath(str(path)),
            IndexedFile(
                definitions=FrozenList(symbols.get(path, ())),
                references=FrozenList(edges.get(path, ())),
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

    def file(
        self, store: Store, path: SyncedFilePath, *, digest: Digest
    ) -> IndexedFile:
        return self.loaded.get(path) or INDEXED.validate_json(
            store.read(digest)
        )


GRAPH: Final = TypeAdapter(ResolutionGraph)


def _graph(source: IndexDocuments) -> ResolutionGraph | None:
    documents = FrozenOrderedDict(
        (str(version.document.relative_path), version.digest.encode())
        for version in source.versions
    )
    snapshots = source.meta.snapshots()
    paths = FrozenOrderedSet(chain(documents, snapshots))
    inputs = FrozenOrderedDict(
        (
            path,
            chunks_digest(
                chain(
                    source_chunks(path, data=documents.get(path)),
                    source_chunks(
                        "snapshot",
                        data=SNAPSHOT.dump_json(wire_snapshot(snapshot))
                        if (snapshot := snapshots.get(path)) is not None
                        else None,
                    ),
                )
            ),
        )
        for path in paths
    )
    return ResolutionGraph.of(source, inputs=inputs)


@final
@record
class _Selection:
    contents: IndexContents
    kept: FrozenOrderedDict[SyncedFilePath, Digest] = FrozenOrderedDict()
    graph: ResolutionGraph | None = None

    def roots(
        self, stamp: str, *, index: Object
    ) -> Iterator[tuple[str, Object]]:
        yield f"indexes/1/{stamp}", index
        if self.graph is not None:
            yield f"analysis/1/{stamp}", Object.of(GRAPH.dump_json(self.graph))


def _selected(
    store: Store, source: IndexInput, *, previous: str | None
) -> _Selection:
    if isinstance(source, IndexContents):
        return _Selection(contents=source)
    graph = _graph(source)
    if graph is None:
        return _Selection(contents=source.contents())
    if (
        previous is None
        or not (prior := store.target(f"analysis/1/{previous}"))
        or not (root := store.target(f"indexes/1/{previous}"))
    ):
        return _Selection(contents=source.contents(), graph=graph)
    before = INDEX.validate_json(store.read(root))
    selected = graph.affected(GRAPH.validate_json(store.read(prior)))
    current = source.meta.snapshots()
    return _Selection(
        contents=graph.resolve(source, selected=selected),
        kept=FrozenOrderedDict(
            (path, digest)
            for path, digest in before.files.items()
            if path in current and path not in selected
        ),
        graph=graph,
    )


def index_for(
    store: Store,
    stamp: str,
    *,
    contents: Callable[[], IndexInput],
    previous: str | None,
) -> Resolved:
    name = f"indexes/1/{stamp}"
    if known := store.target(name):
        return Resolved(
            id=known,
            index=INDEX.validate_json(store.read(known)),
            loaded=FrozenOrderedDict(),
        )
    source = contents()
    selection = _selected(store, source, previous=previous)
    files = FrozenOrderedDict(_indexed_files(selection.contents))
    nodes = FrozenOrderedDict(
        (path, Object.of(INDEXED.dump_json(file)))
        for path, file in files.items()
    )
    updated = selection.kept | FrozenOrderedDict(
        (path, node.id) for path, node in nodes.items()
    )
    index = Index(
        grammars=" ".join(sorted(indexed_grammars(source.meta))),
        files=FrozenOrderedDict(sorted(updated.items())),
    )
    root = Object.of(INDEX.dump_json(index))
    roots = FrozenOrderedDict(selection.roots(stamp, index=root))
    store.publish(
        (
            Update(name=key, expected=None, target=node.id)
            for key, node in roots.items()
        ),
        objects=chain(nodes.values(), roots.values()),
    )
    return Resolved(id=root.id, index=index, loaded=files)
