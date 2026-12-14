from dataclasses import replace
from itertools import chain
from typing import final
lazy from collections.abc import Container, Mapping, Sequence

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.core.digests import tree_ids
from librarian.core.edges import Evidence
from librarian.core.grouping import regrouped
from librarian.core.keys import Snapshot
from librarian.core.lockfiles import Configs, third_party_paths
from librarian.core.selection import ImportGraph, import_edges, modules_of
from librarian.core.settings import ConfigFiles, config_paths
from librarian.core.tree import File, InvalidPath, parse_paths
lazy from librarian.core.declarations import Literals
lazy from librarian.core.digests import FileDigest
lazy from librarian.core.edges import Edge
lazy from librarian.core.keys import Lock, Pins
lazy from librarian.core.lockfiles import Environment
lazy from librarian.core.selection import Graph, ImportRows
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.tree import FileTree, RepoPath


@final
@record
class Synced:
    index: str | None
    files: FrozenOrderedDict[str, str]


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
class ChangedRows:
    paths: FrozenOrderedSet[RepoPath]
    imports: ImportRows
    symbols: FrozenList[Symbol]
    literals: Literals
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
    edges = import_edges(rows.imports.files, tree=tree, files=changed)
    old = FrozenList(
        (path, target)
        for path in rows.paths
        for target in graph.files.imports.get(path, ())
    )
    return ImportGraph(
        imports=regrouped(graph.files.imports, removed=old, added=edges),
        importers=regrouped(
            graph.files.importers,
            removed=FrozenList((target, path) for path, target in old),
            added=FrozenList((target, path) for path, target in edges),
        ),
        modules=modules_of(tree),
    )


def _stale_edges(
    graph: Graph, *, paths: Container[RepoPath]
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
    session: Snapshot, *, digests: Mapping[RepoPath, FileDigest]
) -> FrozenList[RepoPath]:
    return FrozenList(
        path
        for path in config_paths(session.tree)
        if (digest := digests.get(path)) is not None
        and session.files.get(path) != digest
    )


def _carried[T](
    paths: Sequence[RepoPath],
    *,
    fresh: Mapping[RepoPath, T],
    decoded: Container[RepoPath],
    kept: Mapping[RepoPath, T],
) -> FrozenOrderedDict[RepoPath, T]:
    return FrozenOrderedDict(
        (path, found)
        for path in paths
        if (found := (fresh if path in decoded else kept).get(path)) is not None
    )


def carried(session: Snapshot, *, fresh: ConfigFiles) -> ConfigFiles:
    paths = config_paths(session.tree)
    decoded = FrozenOrderedSet(fresh.settings)
    return ConfigFiles(
        settings=_carried(
            paths,
            fresh=fresh.settings,
            decoded=decoded,
            kept=session.graph.configs.settings,
        ),
        manifests=_carried(
            paths,
            fresh=fresh.manifests,
            decoded=decoded,
            kept=session.manifests,
        ),
    )


def resynced(
    session: Snapshot,
    *,
    rows: ChangedRows,
    digests: Mapping[RepoPath, FileDigest],
    configs: ConfigFiles,
    environment: Environment,
    pins: Pins,
    lock: Lock,
) -> Snapshot:
    graph, tree = session.graph, session.tree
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
        files=FrozenOrderedDict.of(digests),
        trees=tree_ids(digests),
        lock=lock,
        pins=pins,
        manifests=configs.manifests,
        literals=FrozenOrderedDict((
            *(
                (src, found)
                for src, found in session.literals.items()
                if src.path not in rows.paths
            ),
            *rows.literals.items(),
        )),
    )
