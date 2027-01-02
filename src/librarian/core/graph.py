import re
from itertools import chain
from operator import attrgetter
from typing import Final, final
lazy from collections.abc import Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
    OrderedSet,
)
from std.record import record

from librarian.core.collection import PytestDiscovery
from librarian.core.edges import (
    Edge,
    EdgeKind,
    Evidence,
    kind_for_target,
    of_kinds,
)
from librarian.core.imports import FileImport, resolved
from librarian.core.inventory import (
    NO_COLLECTION,
    InventoryReport,
    TestInventory,
)
from librarian.core.recordings import collected_definition
from librarian.core.selection import ImportRows
from librarian.core.symbols import TOPLEVEL, Function, SymbolId
from librarian.core.tree import Language, classify
lazy from librarian.core.imports import ImportedPath
lazy from librarian.core.packages import PackageGraph
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.tree import RepoPath

NO_INDEX: Final = "none"
TEST_PATH: Final = re.compile(
    r"(^|/)(tests?|__tests__|spec|specs)/|(^|/)(test_[^/]*\.py|[^/]*_test\.(py|go|rs)|[^/]*\.(test|spec)\.[cm]?[jt]sx?)$"
)
TEST_PREFIXES: Final = ("test_", "Test")
TEST_MODULES: Final = FrozenOrderedSet("tests", "test")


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
    tests: FrozenOrderedDict[SymbolId, FrozenList[str]] = FrozenOrderedDict()
    candidates: FrozenList[SymbolId] = FrozenList()
    collection: InventoryReport = NO_COLLECTION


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
    candidates = FrozenList.of(chain(scip, by_name))
    first = FrozenOrderedDict.of_pairs(
        ((edge.src, edge.kind), edge) for edge in reversed(candidates)
    )
    preferred = FrozenList.of(first.values())
    return of_kinds(preferred, kinds=kinds)


def name_edges(links: OrderedSequence[NameLink]) -> OrderedSequence[Edge]:
    return FrozenList.of(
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
    input_name_edges = name_edges(
        FrozenList.of(
            NameLink(src=symbol_id, target=target) for target in targets
        )
    )
    return of_kinds(
        input_name_edges,
        kinds=kinds,
    )


def start_walk(seeds: OrderedSequence[SymbolId], *, depth: int | None) -> Walk:
    start = FrozenOrderedSet.of(seeds)
    frontier = start if depth is None or depth > 0 else FrozenOrderedSet()
    return Walk(
        reached=FrozenOrderedDict(),
        seen=start,
        frontier=FrozenList.of(frontier),
        distance=0,
    )


def step(
    walk: Walk,
    *,
    users: Iterable[SymbolId],
    depth: int | None,
) -> Walk:
    new = FrozenOrderedSet.of(user for user in users if user not in walk.seen)
    distance = walk.distance + 1
    expand = depth is None or distance < depth
    return Walk(
        reached=walk.reached
        | FrozenOrderedDict.of_pairs((sid, distance) for sid in new),
        seen=walk.seen | new,
        frontier=FrozenList.of(new if expand else ()),
        distance=distance,
    )


def _scopes(symbol_id: SymbolId) -> FrozenList[str]:
    match symbol_id.qualname.parts:
        case [*scopes, _]:
            return FrozenList.of(scopes)
        case _:
            return FrozenList()


def is_test(symbol_id: SymbolId) -> bool:
    return bool(
        TEST_PATH.search(str(symbol_id.path))
        or symbol_id.name.startswith(TEST_PREFIXES)
        or any(scope in TEST_MODULES for scope in _scopes(symbol_id))
    )


def _candidate(
    symbol: Function,
    *,
    discovery: PytestDiscovery,
    symbols: OrderedMapping[SymbolId, Symbol],
) -> bool:
    path = symbol.id.path
    file = classify(path)
    if file.language is not Language.PYTHON:
        return is_test(symbol.id)
    return discovery.includes(file) and collected_definition(
        symbol, symbols=symbols, collection=discovery.for_path(path)
    )


def test_candidates(
    symbols: OrderedMapping[SymbolId, Symbol],
    *,
    discovery: PytestDiscovery,
    inventory: TestInventory,
) -> Iterator[SymbolId]:
    functions = (
        symbol
        for symbol in symbols.values()
        if isinstance(symbol, Function) and symbol.id not in inventory.units
    )
    return (
        symbol.id
        for symbol in functions
        if _candidate(symbol, discovery=discovery, symbols=symbols)
    )


def _distance_first(hop: tuple[SymbolId, int]) -> tuple[int, SymbolId]:
    symbol, distance = hop
    return distance, symbol


def nearest_first(
    reach: OrderedMapping[SymbolId, int],
) -> FrozenList[tuple[SymbolId, int]]:
    ordered_items = sorted(reach.items(), key=_distance_first)
    return FrozenList.of(ordered_items)


def import_rows(
    imports: OrderedSequence[ImportedPath],
    *,
    names: OrderedSequence[SymbolImport],
    files: OrderedSequence[str],
    packages: PackageGraph,
) -> ImportRows:
    found = resolved(imports, files=files, packages=packages)
    return ImportRows(
        files=file_imports(names, imports=found.files),
        third_party=found.third_party,
    )


def file_imports(
    names: OrderedSequence[SymbolImport],
    *,
    imports: OrderedSet[FileImport],
) -> FrozenList[FileImport]:
    imported = (
        FileImport(
            owner=SymbolId(path=use.path, qualname=TOPLEVEL),
            target=str(use.path),
        )
        for use in names
        if use.target.path == use.path
    )
    external = (use for use in imports if use.target != str(use.owner.path))
    ordered = sorted(
        FrozenOrderedSet(*imported, *external),
        key=attrgetter("owner", "target", "deferred", "member"),
    )
    return FrozenList.of(ordered)
