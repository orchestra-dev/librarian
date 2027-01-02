from functools import cache, reduce
from itertools import accumulate, compress, count, pairwise, repeat, takewhile
from typing import Final, final
lazy from collections.abc import Callable, Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
)
from std.consumers import related
from std.record import record
lazy from std.collections import OrderedCollection, OrderedSequence, OrderedSet

lazy from librarian.core.symbols import SymbolId
lazy from librarian.core.tree import RepoPath

BINARY_DIGITS: Final = bytes.maketrans(b"01", bytes((0, 1)))

type Links = Callable[[SymbolId], Iterable[SymbolId]]
type Trace = Callable[[FrozenList[SymbolId]], int]


@final
class SymbolOrder:
    def __init__(self, symbols: Iterable[SymbolId]) -> None:
        self.symbols = FrozenOrderedSet.of(symbols)
        self.positions = FrozenOrderedDict.of_pairs(
            (symbol, bit) for bit, symbol in enumerate(self.symbols)
        )
        self.at = FrozenOrderedDict.of_pairs(enumerate(self.symbols))


def _mask(positions: Iterable[int]) -> int:
    def include(mask: int, bit: int) -> int:
        return mask | (1 << bit)

    return reduce(include, positions, 0)


def _bits(mask: int) -> Iterator[int]:
    digits = format(mask, "b").encode().translate(BINARY_DIGITS)
    return compress(count(), reversed(digits))


def _traversal(order: SymbolOrder, *, links: Links) -> Trace:
    def targets(symbol: SymbolId) -> OrderedSequence[int]:
        return FrozenList.of(
            target
            for linked in links(symbol)
            if (target := order.positions.get(linked)) is not None
        )

    @cache
    def following(bit: int) -> OrderedSequence[int]:
        match order.at.get(bit):
            case None:
                return FrozenList()
            case symbol:
                return targets(symbol)

    def roots(seed: SymbolId) -> Iterable[int]:
        match order.positions.get(seed):
            case None:
                return targets(seed)
            case position:
                return (position,)

    @cache
    def reached(bit: int) -> int:
        return _mask(following(bit))

    def joined(mask: int, bit: int) -> int:
        return mask | reached(bit)

    def advance(layer: tuple[int, int], _: None) -> tuple[int, int]:
        seen, pending = layer
        linked = reduce(joined, _bits(pending), 0)
        return seen | linked, linked & ~seen

    @cache
    def trace(seeds: OrderedSequence[SymbolId]) -> int:
        starts = _mask(root for seed in seeds for root in roots(seed))
        layers = accumulate(repeat(None), advance, initial=(starts, starts))
        return next(seen for seen, pending in layers if not pending)

    return trace


@final
class Closures:
    def __init__(self, order: SymbolOrder, *, links: Links) -> None:
        self.order = order.symbols
        self.positions = order.positions
        self.trace = _traversal(order, links=links)


def fixed_point[T](rounds: Iterable[T]) -> T:
    return next(after for before, after in pairwise(rounds) if before == after)


def closure(seeds: OrderedCollection[SymbolId], *, closures: Closures) -> int:
    return closures.trace(FrozenList.of(seeds))


def own(symbols: OrderedCollection[SymbolId], *, closures: Closures) -> int:
    return _mask(
        bit
        for symbol in symbols
        if (bit := closures.positions.get(symbol)) is not None
    )


def members(mask: int, *, closures: Closures) -> FrozenList[SymbolId]:
    digits = format(mask, "b").encode().translate(BINARY_DIGITS)
    present = compress(closures.order, reversed(digits))
    return FrozenList.of(present)


def by_path(closures: Closures) -> OrderedMapping[RepoPath, int]:
    grouped = (
        (each.path, bit) for each, bit in closures.positions.items()
    ) ^ related()
    return FrozenOrderedDict.of_pairs(
        (path, _mask(bits)) for path, bits in sorted(grouped.items())
    )


type Neighbors[K] = Callable[[K], FrozenOrderedSet[K]]


@final
@record
class _Layer[K]:
    seen: FrozenOrderedSet[K]
    outgoing: FrozenOrderedDict[K, FrozenOrderedSet[K]]


def _advance[K](layer: _Layer[K], links: Neighbors[K]) -> _Layer[K]:
    new = FrozenOrderedSet.of(
        target
        for targets in layer.outgoing.values()
        for target in targets
        if target not in layer.seen
    )
    return _Layer(
        seen=layer.seen | new,
        outgoing=FrozenOrderedDict.of_pairs(
            (node, links(node)) for node in new
        ),
    )


def _more[K](layer: _Layer[K]) -> bool:
    return bool(layer.outgoing)


def _layers[K](
    starts: OrderedSet[K],
    *,
    links: Neighbors[K],
) -> Iterator[_Layer[K]]:
    first = _Layer(
        seen=FrozenOrderedSet.of(starts),
        outgoing=FrozenOrderedDict.of_pairs(
            (node, links(node)) for node in starts
        ),
    )
    layers = accumulate(repeat(links), _advance, initial=first)
    return takewhile(_more, layers)


def reachable[K](
    starts: OrderedSet[K],
    *,
    links: Neighbors[K],
) -> Iterator[tuple[K, FrozenOrderedSet[K]]]:
    yield from (
        pair
        for layer in _layers(starts, links=links)
        for pair in layer.outgoing.items()
    )


def connected[K](
    starts: OrderedSet[K],
    *,
    edges: OrderedMapping[K, FrozenOrderedSet[K]],
) -> OrderedSet[K]:
    def following(node: K) -> FrozenOrderedSet[K]:
        return edges.get(node, FrozenOrderedSet[K]())

    return FrozenOrderedSet.of(
        node for node, _ in reachable(starts, links=following)
    )


def _extended[K](
    frontier: OrderedMapping[K, FrozenList[K]],
    layer: _Layer[K],
) -> OrderedMapping[K, FrozenList[K]]:
    reached = FrozenList.of(frontier.items())
    return FrozenOrderedDict.of_pairs(
        (target, FrozenList(*route, target))
        for node, route in reversed(reached)
        for target in layer.outgoing.get(node, ())
        if target not in layer.seen
    )


def routes[K](
    start: K,
    *,
    edges: OrderedMapping[K, FrozenOrderedSet[K]],
) -> Iterator[tuple[K, FrozenList[K]]]:
    def following(node: K) -> FrozenOrderedSet[K]:
        return edges.get(node, FrozenOrderedSet[K]())

    root = FrozenOrderedDict((start, FrozenList(start)))
    layers = _layers(FrozenOrderedSet(start), links=following)
    for frontier in accumulate(layers, _extended, initial=root):
        yield from frontier.items()
