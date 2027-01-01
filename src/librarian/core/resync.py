from enum import Enum
from itertools import chain
from typing import NewType, final
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import change, record, to
lazy from std.collections import OrderedMapping, OrderedSet

from librarian.core.digests import Mode
from librarian.core.edges import Evidence
from librarian.core.grouping import regrouped
from librarian.core.indexers import index_setting
from librarian.core.keys import Snapshot
from librarian.core.lockfiles import Configs, third_party_paths
from librarian.core.settings import LOCKFILES, ConfigFiles, config_format
from librarian.core.tree import InvalidPath, RepoPath, parse_paths
lazy from librarian.core.declarations import Literals
lazy from librarian.core.digests import Digest, FileDigest
lazy from librarian.core.edges import Edge
lazy from librarian.core.keys import Lock, Pins
lazy from librarian.core.lockfiles import Environment
lazy from librarian.core.selection import Graph, ImportRows
lazy from librarian.core.symbols import Symbol, SymbolId

SyncedFilePath = NewType("SyncedFilePath", str)


@final
@record
class Synced:
    index: str | None
    files: FrozenOrderedDict[SyncedFilePath, Digest]
    parser: Digest | None
    resolutions: FrozenOrderedDict[SyncedFilePath, Digest] = FrozenOrderedDict()
    projection: Digest | None = None
    fixture_config: Digest | None = None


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
    guesses: FrozenOrderedSet[Edge] = FrozenOrderedSet()


def resync_paths(
    before: Synced,
    *,
    after: Synced,
) -> FrozenOrderedSet[RepoPath] | Rebuild:
    if after.parser is None or before.parser != after.parser:
        return Rebuild()
    if before.files.keys() != after.files.keys():
        return Rebuild()
    if before.index != after.index and (
        not before.resolutions
        or before.resolutions.keys() != after.resolutions.keys()
        or not after.resolutions.keys() <= after.files.keys()
    ):
        return Rebuild()
    changed = FrozenList(
        path
        for path, digest in after.files.items()
        if before.files.get(path) != digest
        or before.resolutions.get(path) != after.resolutions.get(path)
    )
    if not changed and before.projection != after.projection:
        return Rebuild()
    match parse_paths(changed):
        case InvalidPath():
            return Rebuild()
        case paths:
            return FrozenOrderedSet(paths)


def _stale_edges(
    graph: Graph,
    *,
    paths: OrderedSet[RepoPath],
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


def config_digests(
    files: OrderedMapping[RepoPath, FileDigest],
) -> OrderedMapping[RepoPath, FileDigest]:
    return FrozenOrderedDict(
        (path, digest)
        for path, digest in files.items()
        if config_format(path) is not None
        and (
            digest.mode is not Mode.SYMLINK
            or path.name in LOCKFILES
            or index_setting(str(path))
        )
    )


def stale_configs(
    snapshot: Snapshot,
    *,
    configs: OrderedMapping[RepoPath, FileDigest],
) -> OrderedMapping[RepoPath, FileDigest]:
    return FrozenOrderedDict(
        (path, digest)
        for path, digest in configs.items()
        if snapshot.files.get(path) != digest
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


def carried(
    snapshot: Snapshot,
    *,
    fresh: ConfigFiles,
    paths: OrderedSet[RepoPath],
) -> ConfigFiles:
    decoded = fresh.settings.keys()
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
    flattened_values = chain.from_iterable(defines.values())
    symbols = FrozenOrderedSet(flattened_values)
    combined = chain(
        (
            (path, parties)
            for path, parties in graph.configs.imports.items()
            if path not in rows.paths
        ),
        third_party_paths(rows.imports.third_party).items(),
    )
    imports = FrozenOrderedDict(combined)
    uses = regrouped(
        graph.uses,
        removed=FrozenList((edge.src, edge) for edge in stale),
        added=FrozenList((edge.src, edge) for edge in edges),
    )
    users = regrouped(
        graph.users,
        removed=FrozenList((edge.dst, edge) for edge in stale),
        added=FrozenList((edge.dst, edge) for edge in edges),
    )
    return Snapshot(
        tree=tree,
        graph=change(
            graph,
            to(
                Graph,
                files=graph.files.replaced(
                    rows.imports.files, paths=rows.paths, tree=tree
                ),
                configs=Configs.of(
                    configs.settings, imports=imports, environment=environment
                ),
                symbols=symbols,
                by_id=FrozenOrderedDict(
                    (symbol.id, symbol) for symbol in symbols
                ),
                defines=defines,
                uses=uses,
                users=users,
            ),
        ),
        files=current.files,
        lock=current.lock,
        pins=current.pins,
        manifests=configs.manifests,
        syntax_errors=snapshot.syntax_errors,
        indexed_sources=current.indexed_sources,
        name_edges=rows.guesses,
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


class IndexPolicy(Enum):
    EXISTING = "existing"
    BUILD_IF_NEEDED = "build_if_needed"
    CLAIM = "claim"
    LOCAL = "local"
