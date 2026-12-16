import re
from itertools import chain
from operator import attrgetter
from typing import Final, final

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.record import record

from librarian.core.edges import (
    Edge,
    EdgeKind,
    Evidence,
    kind_for_target,
    of_kinds,
)
from librarian.core.imports import resolved
from librarian.core.selection import FileImport, ImportPath, ImportRows
from librarian.core.symbols import Function, SymbolId
lazy from librarian.core.imports import ImportedPath
lazy from librarian.core.packages import PackageGraph
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.tree import RepoPath

NO_INDEX: Final = "none"
TEST_PATH: Final = re.compile(
    r"(^|/)(tests?|__tests__|spec|specs)/|(^|/)(test_[^/]*\.py|[^/]*_test\.(py|go|rs)|[^/]*\.(test|spec)\.[cm]?[jt]sx?)$"
)
TEST_PREFIXES: Final = ("test_", "Test")
TEST_MODULES: Final = FrozenOrderedSet(("tests", "test"))


@final
@record
class NameUse:
    src: SymbolId
    path: RepoPath


@final
@record
class NameLink:
    src: SymbolId
    target: Symbol


@final
@record
class SymbolImport:
    path: RepoPath
    target: SymbolId


@final
@record
class Walk:
    reached: FrozenOrderedDict[SymbolId, int]
    seen: FrozenOrderedSet[SymbolId]
    frontier: FrozenList[SymbolId]
    distance: int


@final
@record
class Impact:
    reach: FrozenOrderedDict[SymbolId, int]
    tests: FrozenList[SymbolId]


def edges_to(
    symbol_id: SymbolId,
    *,
    scip: OrderedSequence[Edge],
    names: OrderedSequence[NameUse],
    target: Symbol | None,
    kinds: OrderedSequence[EdgeKind] | None,
) -> FrozenList[Edge]:
    kind = kind_for_target(target)
    by_name = (
        Edge(
            src=use.src,
            dst=symbol_id,
            kind=kind,
            path=use.path,
            evidence=Evidence.NAME,
        )
        for use in names
        if use.src != symbol_id
    )
    first = FrozenOrderedDict(
        ((edge.src, edge.kind), edge)
        for edge in reversed(FrozenList(chain(scip, by_name)))
    )
    return of_kinds(FrozenList(first.values()), kinds=kinds)


def name_edges(links: OrderedSequence[NameLink]) -> OrderedSequence[Edge]:
    return FrozenList(
        Edge(
            src=link.src,
            dst=link.target.id,
            kind=kind_for_target(link.target),
            path=link.src.path,
            evidence=Evidence.NAME,
        )
        for link in links
        if link.target.id != link.src
    )


def edges_from_names(
    symbol_id: SymbolId,
    *,
    targets: OrderedSequence[Symbol],
    kinds: OrderedSequence[EdgeKind] | None,
) -> FrozenList[Edge]:
    return of_kinds(
        name_edges(
            FrozenList(
                NameLink(src=symbol_id, target=target) for target in targets
            )
        ),
        kinds=kinds,
    )


def start_walk(seeds: OrderedSequence[SymbolId], *, depth: int | None) -> Walk:
    start = FrozenOrderedSet(seeds)
    frontier = start if depth is None or depth > 0 else FrozenOrderedSet()
    return Walk(
        reached=FrozenOrderedDict(),
        seen=start,
        frontier=FrozenList(frontier),
        distance=0,
    )


def step(
    walk: Walk,
    *,
    uses: OrderedMapping[SymbolId, FrozenList[Edge]],
    depth: int | None,
) -> Walk:
    new = FrozenOrderedSet(
        edge.src
        for sid in walk.frontier
        for edge in uses.get(sid, ())
        if edge.src not in walk.seen
    )
    distance = walk.distance + 1
    expand = depth is None or distance < depth
    return Walk(
        reached=walk.reached
        | FrozenOrderedDict((sid, distance) for sid in new),
        seen=walk.seen | new,
        frontier=FrozenList(new if expand else ()),
        distance=distance,
    )


def _scopes(symbol_id: SymbolId) -> FrozenList[str]:
    match symbol_id.qualname.parts:
        case [*scopes, _]:
            return FrozenList(scopes)
        case _:
            return FrozenList()


def is_test(symbol_id: SymbolId) -> bool:
    return bool(
        TEST_PATH.search(str(symbol_id.path))
        or symbol_id.name.startswith(TEST_PREFIXES)
        or any(scope in TEST_MODULES for scope in _scopes(symbol_id))
    )


def _is_test(symbol: Symbol) -> bool:
    match symbol:
        case Function(id=symbol_id):
            return is_test(symbol_id)
        case _:
            return False


def affected_tests(symbols: OrderedSequence[Symbol]) -> FrozenList[SymbolId]:
    return FrozenList(
        sorted(
            FrozenOrderedSet(
                symbol.id for symbol in symbols if _is_test(symbol)
            )
        )
    )


def _distance_first(hop: tuple[SymbolId, int]) -> tuple[int, SymbolId]:
    symbol, distance = hop
    return distance, symbol


def nearest_first(
    reach: OrderedMapping[SymbolId, int],
) -> FrozenList[tuple[SymbolId, int]]:
    return FrozenList(sorted(reach.items(), key=_distance_first))


def _file_import(use: SymbolImport) -> FileImport:
    return FileImport(
        path=ImportPath(str(use.path)), target=str(use.target.path)
    )


def import_rows(
    imports: OrderedSequence[ImportedPath],
    *,
    names: OrderedSequence[SymbolImport],
    files: OrderedSequence[str],
    packages: PackageGraph,
) -> ImportRows:
    found = resolved(imports, files=files, packages=packages)
    return ImportRows(
        files=file_imports(names, reach=found.reach),
        third_party=found.third_party,
    )


def file_imports(
    names: OrderedSequence[SymbolImport],
    *,
    reach: OrderedMapping[str, FrozenOrderedSet[str]],
) -> FrozenList[FileImport]:
    found = (_file_import(use) for use in names)
    imported = (
        use
        for use in found
        if use.target == use.path
        or use.target in reach.get(use.path, FrozenOrderedSet[str]())
    )
    resolved = (
        FileImport(path=ImportPath(path), target=target)
        for path, targets in reach.items()
        for target in targets
        if target != path
    )
    return FrozenList(
        sorted(
            FrozenOrderedSet((*imported, *resolved)),
            key=attrgetter("path", "target"),
        )
    )
