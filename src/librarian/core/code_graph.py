from enum import StrEnum, auto
from functools import reduce
from itertools import accumulate, repeat
from pathlib import PurePosixPath
from typing import Final, NewType, assert_never, final
lazy from collections.abc import Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
)
from std.consumers import grouped, related, tallied
from std.record import amend, record, to
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.closures import connected, fixed_point
from librarian.core.codemap import MapFile, MapPackage
from librarian.core.dependency_graph import Resolution
from librarian.core.measures import NO_COUNTS
from librarian.core.profiles import CODE, Subject, matches, measure_names
lazy from librarian.core.codemap import MapData, MapSymbol
lazy from librarian.core.measures import Counts
lazy from librarian.core.profiles import Profile, Scale

SEPARATOR: Final = " · "
NO_LINKS: Final = FrozenOrderedSet[int]()

type Links = OrderedMapping[int, FrozenOrderedSet[int]]

GraphNodeId = NewType("GraphNodeId", str)
NO_FILE: Final = MapFile("")
NO_PACKAGE: Final = MapPackage(name="", root="")


class Level(StrEnum):
    SYMBOL = auto()
    FILE = auto()
    PACKAGE = auto()


@final
@record
class GraphNode:
    id: GraphNodeId
    kind: str
    file: MapFile
    package: str
    symbols: int
    kinds: FrozenOrderedDict[str, int]
    counts: FrozenOrderedDict[str, Counts]
    scores: FrozenOrderedDict[str, float]
    cycle: int | None = None


@final
@record
class GraphLink:
    source: int
    target: int
    kinds: FrozenOrderedDict[str, int]


@final
@record
class CodeGraph:
    level: Level
    measures: FrozenList[str]
    categories: FrozenList[str]
    scales: FrozenOrderedDict[str, Scale]
    nodes: FrozenList[GraphNode]
    links: FrozenList[GraphLink]
    cycles: FrozenList[FrozenList[int]]
    limitations: FrozenList[str] = FrozenList()


@final
@record
class _Placed:
    node: GraphNodeId
    package: MapPackage
    category: str
    symbol: MapSymbol
    counts: Counts


def _within(file: str, package: MapPackage) -> bool:
    return not package.root or file.startswith(f"{package.root}/")


def _root_length(package: MapPackage) -> int:
    return len(package.root)


def _package(
    file: str,
    *,
    packages: OrderedSequence[MapPackage],
) -> MapPackage:
    holding = (package for package in packages if _within(file, package))
    return max(holding, key=_root_length, default=NO_PACKAGE)


def _node(
    symbol: MapSymbol,
    *,
    package: MapPackage,
    level: Level,
) -> GraphNodeId:
    match level:
        case Level.SYMBOL:
            return GraphNodeId(symbol.id)
        case Level.FILE:
            return GraphNodeId(symbol.file)
        case Level.PACKAGE:
            return GraphNodeId(package.name)
        case _:
            assert_never(level)


def _placed(
    data: MapData,
    *,
    measured: OrderedMapping[str, Counts],
    profile: Profile,
    level: Level,
) -> Iterator[_Placed]:
    located = ((symbol, PurePosixPath(symbol.file)) for symbol in data.symbols)
    kept = (
        (symbol, path)
        for symbol, path in located
        if not matches(path, globs=profile.ignore)
    )
    for symbol, path in kept:
        counts = measured.get(symbol.id, NO_COUNTS)
        package = _package(symbol.file, packages=data.packages)
        subject = Subject(
            path=path, kind=symbol.kind, role=symbol.role, counts=counts
        )
        yield _Placed(
            node=_node(symbol, package=package, level=level),
            package=package,
            category=profile.category(subject),
            symbol=symbol,
            counts=counts,
        )


def _node_of(placed: _Placed) -> GraphNodeId:
    return placed.node


def _category_of(placed: _Placed) -> str:
    return placed.category


def _total(counts: Iterable[Counts]) -> Counts:
    amounts = (pair for found in counts for pair in found.items()) ^ grouped(
        by=_name
    )
    return FrozenOrderedDict.of_pairs(
        (name, sum(amount for _, amount in pairs))
        for name, pairs in amounts.items()
    )


def _name(pair: tuple[str, int]) -> str:
    name, _ = pair
    return name


def _described(
    members: OrderedSequence[_Placed],
    *,
    level: Level,
) -> tuple[str, MapFile]:
    match level, members:
        case Level.SYMBOL, [only, *_]:
            return only.symbol.kind, only.symbol.file
        case Level.FILE, [first, *_]:
            return level.value, first.symbol.file
        case Level.PACKAGE, [first, *_]:
            return level.value, MapFile(first.package.root)
        case _:
            return level.value, NO_FILE


def _graph_node(
    members: OrderedSequence[_Placed],
    *,
    name: GraphNodeId,
    level: Level,
    profile: Profile,
) -> GraphNode:
    kind, file = _described(members, level=level)
    counts = FrozenOrderedDict.of_pairs(
        (category, _total(each.counts for each in found))
        for category, found in (members ^ grouped(by=_category_of)).items()
    )
    packages = FrozenOrderedSet.of(each.package.name for each in members)
    kinds = sorted(each.symbol.kind for each in members)
    return GraphNode(
        id=name,
        kind=kind,
        file=file,
        package=next(iter(packages), ""),
        symbols=len(members),
        kinds=(kinds ^ tallied()),
        counts=counts,
        scores=FrozenOrderedDict.of(profile.scores(counts)),
    )


def _evidence_kind(evidence: str) -> str:
    _, _, kind = evidence.rpartition(SEPARATOR)
    return kind


def _linked(
    data: MapData,
    *,
    places: OrderedMapping[str, int],
    level: Level,
) -> Iterator[tuple[tuple[int, int], str]]:
    resolved = (
        each
        for each in data.relationships
        if each.resolution == Resolution.RESOLVED.value
    )
    for each in resolved:
        match places.get(each.consumer), places.get(each.input):
            case int() as source, int() as target if (
                source != target or level is Level.SYMBOL
            ):
                yield (source, target), _evidence_kind(each.evidence)
            case _:
                pass


def _ends(pair: tuple[tuple[int, int], str]) -> tuple[int, int]:
    ends, _ = pair
    return ends


def _graph_links(
    linked: Iterable[tuple[tuple[int, int], str]],
) -> Iterator[GraphLink]:
    by_ends = linked ^ grouped(by=_ends)
    for (source, target), found in sorted(by_ends.items()):
        kinds = sorted(kind for _, kind in found) ^ tallied()
        yield GraphLink(source=source, target=target, kinds=kinds)


def _reversed(links: Links) -> Links:
    return (
        (target, source)
        for source, targets in links.items()
        for target in targets
    ) ^ related()


def _trimmed(links: Links, _: None = None) -> Links:
    targets = FrozenOrderedSet.of(
        target for found in links.values() for target in found
    )
    return FrozenOrderedDict.of_pairs(
        (source, kept)
        for source, found in links.items()
        if source in targets
        and (
            kept := FrozenOrderedSet.of(each for each in found if each in links)
        )
    )


@final
@record
class _Found:
    seen: FrozenOrderedSet[int] = NO_LINKS
    cycles: FrozenList[FrozenList[int]] = FrozenList()


def _recurs(members: OrderedSet[int], *, links: Links) -> bool:
    return len(members) > 1 or any(
        each in links.get(each, NO_LINKS) for each in members
    )


def cycles(links: Links) -> FrozenList[FrozenList[int]]:
    rounds = accumulate(repeat(None), _trimmed, initial=links)
    core = fixed_point(rounds)
    back = _reversed(core)

    def joined(found: _Found, node: int) -> _Found:
        if node in found.seen:
            return found
        start = FrozenOrderedSet(node)
        ahead = connected(start, edges=core)
        behind = connected(start, edges=back)
        members = FrozenOrderedSet.of(
            sorted(each for each in ahead if each in behind)
        )
        recurring = (
            (FrozenList.of(members),) if _recurs(members, links=core) else ()
        )
        return _Found(
            seen=found.seen | members,
            cycles=FrozenList(*found.cycles, *recurring),
        )

    return reduce(joined, sorted(core), _Found()).cycles


def _cycled(node: GraphNode, *, cycle: int | None) -> GraphNode:
    return amend(node, to(GraphNode, cycle=cycle))


def _categories(profile: Profile) -> OrderedSet[str]:
    return FrozenOrderedSet(*(each.name for each in profile.categories), CODE)


def code_graph(
    data: MapData,
    *,
    measured: OrderedMapping[str, Counts],
    profile: Profile,
    level: Level,
) -> CodeGraph:
    placed = _placed(data, measured=measured, profile=profile, level=level)
    members = sorted((placed ^ grouped(by=_node_of)).items())
    places = FrozenOrderedDict.of_pairs(
        (str(each.symbol.id), place)
        for place, (_, found) in enumerate(members)
        for each in found
    )
    linked = _linked(data, places=places, level=level)
    links = FrozenList.of(_graph_links(linked))
    found = cycles(((link.source, link.target) for link in links) ^ related())
    cycle_of = FrozenOrderedDict.of_pairs(
        (node, cycle) for cycle, nodes in enumerate(found) for node in nodes
    )
    nodes = (
        _graph_node(found_members, name=name, level=level, profile=profile)
        for name, found_members in members
    )
    return CodeGraph(
        level=level,
        measures=FrozenList.of(measure_names(profile)),
        categories=FrozenList.of(_categories(profile)),
        scales=profile.scales,
        nodes=FrozenList.of(
            _cycled(node, cycle=cycle_of.get(place))
            for place, node in enumerate(nodes)
        ),
        links=links,
        cycles=found,
        limitations=data.limitations,
    )
