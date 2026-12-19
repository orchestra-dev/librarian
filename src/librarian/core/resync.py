from dataclasses import replace
from itertools import chain
from typing import NewType, final
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.edges import Evidence
from librarian.core.grouping import regrouped
from librarian.core.keys import Snapshot
from librarian.core.lockfiles import Configs, third_party_paths
from librarian.core.selection import (
    ImportGraph,
    import_edges,
    imports_by_path,
    modules_of,
)
from librarian.core.settings import ConfigFiles, config_paths
from librarian.core.tree import File, InvalidPath, RepoPath, parse_paths
lazy from librarian.core.declarations import Literals
lazy from librarian.core.digests import Digest, FileDigest
lazy from librarian.core.edges import Edge
lazy from librarian.core.keys import Lock, Pins
lazy from librarian.core.lockfiles import Environment
lazy from librarian.core.selection import Graph, ImportRows
lazy from librarian.core.symbols import Symbol, SymbolId
lazy from librarian.core.tree import FileTree

SyncedFilePath = NewType("SyncedFilePath", str)


@final
@record
class Synced:
    index: str | None
    files: FrozenOrderedDict[SyncedFilePath, Digest]


@final
@record
class Rebuild:
    pass


@final
@record
class Since:
    session: Snapshot
    changed: FrozenOrderedSet[RepoPath]


@final
@record
class Mentions:
    literals: Literals
    position_readers: FrozenOrderedSet[SymbolId]


@final
@record
class ChangedRows:
    paths: FrozenOrderedSet[RepoPath]
    imports: ImportRows
    symbols: FrozenList[Symbol]
    mentions: Mentions
    touching: FrozenList[Edge]
    fixtures: FrozenList[Edge]


def resync_paths(
    before: Synced, *, after: Synced
) -> FrozenOrderedSet[RepoPath] | Rebuild:
    if before.index != after.index or before.files.keys() != after.files.keys():
        return Rebuild()
    changed = FrozenList(
        path
        for path, digest in after.files.items()
        if before.files.get(path) != digest
    )
    match parse_paths(changed):
        case InvalidPath():
            return Rebuild()
        case paths:
            return FrozenOrderedSet(paths)


def _files(rows: ChangedRows, *, graph: Graph, tree: FileTree) -> ImportGraph:
    changed = FrozenList(
        file for path in rows.paths if isinstance(file := tree.file(path), File)
    )
    edges = FrozenList(
        import_edges(rows.imports.files, tree=tree, files=changed)
    )
    old_owners = chain.from_iterable(
        imports.items()
        for path in rows.paths
        if (imports := graph.files.imports.get(path)) is not None
    )
    old = (
        (target, owner) for owner, targets in old_owners for target in targets
    )
    return ImportGraph(
        imports=FrozenOrderedDict(
            chain(
                (
                    (path, imports)
                    for path, imports in graph.files.imports.items()
                    if path not in rows.paths
                ),
                imports_by_path(edges),
            )
        ),
        importers=regrouped(
            graph.files.importers,
            removed=old,
            added=((target, owner) for owner, target in edges),
        ),
        modules=modules_of(tree),
    )


def _stale_edges(
    graph: Graph, *, paths: OrderedSet[RepoPath]
) -> FrozenList[Edge]:
    return FrozenList(
        chain(
            (
                edge
                for key, edges in graph.uses.items()
                if key.path in paths
                for edge in edges
            ),
            (
                edge
                for key, edges in graph.users.items()
                if key.path in paths
                for edge in edges
            ),
            (
                edge
                for edges in graph.uses.values()
                for edge in edges
                if edge.evidence is Evidence.FIXTURE
            ),
        )
    )


def stale_configs(
    snapshot: Snapshot, *, digests: OrderedMapping[RepoPath, FileDigest]
) -> OrderedSequence[RepoPath]:
    return FrozenList(
        path
        for path in config_paths(snapshot.tree)
        if (digest := digests.get(path)) is not None
        and snapshot.files.get(path) != digest
    )


def _carried[T](
    paths: Iterable[RepoPath],
    *,
    fresh: OrderedMapping[RepoPath, T],
    decoded: OrderedSet[RepoPath],
    kept: OrderedMapping[RepoPath, T],
) -> Iterator[tuple[RepoPath, T]]:
    yield from (
        (path, found)
        for path in paths
        if (found := (fresh if path in decoded else kept).get(path)) is not None
    )


def carried(snapshot: Snapshot, *, fresh: ConfigFiles) -> ConfigFiles:
    paths = config_paths(snapshot.tree)
    decoded = FrozenOrderedSet(fresh.settings)
    return ConfigFiles(
        settings=FrozenOrderedDict(
            _carried(
                paths,
                fresh=fresh.settings,
                decoded=decoded,
                kept=snapshot.graph.configs.settings,
            )
        ),
        manifests=FrozenOrderedDict(
            _carried(
                paths,
                fresh=fresh.manifests,
                decoded=decoded,
                kept=snapshot.manifests,
            )
        ),
    )


@final
@record
class Current:
    files: FrozenOrderedDict[RepoPath, FileDigest]
    pins: Pins
    lock: Lock
    indexed_sources: FrozenOrderedSet[RepoPath] = FrozenOrderedSet[RepoPath]()


def resynced(
    snapshot: Snapshot,
    *,
    rows: ChangedRows,
    current: Current,
    configs: ConfigFiles,
    environment: Environment,
) -> Snapshot:
    graph, tree = snapshot.graph, snapshot.tree
    stale = _stale_edges(graph, paths=rows.paths)
    edges = FrozenList(chain(rows.touching, rows.fixtures))
    defines = regrouped(
        graph.defines,
        removed=FrozenList(
            (path, symbol)
            for path in rows.paths
            for symbol in graph.defines.get(path, ())
        ),
        added=FrozenList((symbol.id.path, symbol) for symbol in rows.symbols),
    )
    symbols = FrozenOrderedSet(chain.from_iterable(defines.values()))
    imports = FrozenOrderedDict(
        chain(
            (
                (path, parties)
                for path, parties in graph.configs.imports.items()
                if path not in rows.paths
            ),
            third_party_paths(rows.imports.third_party).items(),
        )
    )
    return Snapshot(
        tree=tree,
        graph=replace(
            graph,
            files=_files(rows, graph=graph, tree=tree),
            configs=Configs.of(
                configs.settings, imports=imports, environment=environment
            ),
            symbols=symbols,
            by_id=FrozenOrderedDict((symbol.id, symbol) for symbol in symbols),
            defines=defines,
            uses=regrouped(
                graph.uses,
                removed=FrozenList((edge.src, edge) for edge in stale),
                added=FrozenList((edge.src, edge) for edge in edges),
            ),
            users=regrouped(
                graph.users,
                removed=FrozenList((edge.dst, edge) for edge in stale),
                added=FrozenList((edge.dst, edge) for edge in edges),
            ),
        ),
        files=current.files,
        lock=current.lock,
        pins=current.pins,
        manifests=configs.manifests,
        syntax_errors=snapshot.syntax_errors,
        indexed_sources=current.indexed_sources,
        literals=FrozenOrderedDict((
            *(
                (src, found)
                for src, found in snapshot.literals.items()
                if src.path not in rows.paths
            ),
            *rows.mentions.literals.items(),
        )),
        position_readers=FrozenOrderedSet((
            *(
                reader
                for reader in snapshot.position_readers
                if reader.path not in rows.paths
            ),
            *rows.mentions.position_readers,
        )),
    )
