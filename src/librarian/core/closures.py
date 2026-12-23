from functools import lru_cache, partial, reduce
from itertools import accumulate, compress, pairwise, repeat, takewhile
from typing import Final, final
lazy from collections.abc import Callable, Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.record import record
lazy from std.collections import OrderedCollection, OrderedSet

from librarian.core.grouping import group
lazy from librarian.core.symbols import SymbolId
lazy from librarian.core.tree import RepoPath

DIRECTIONS: Final = 2

type Links = Callable[[SymbolId], Iterable[SymbolId]]
type Masks = FrozenOrderedDict[int, int]


@final
class Closures:
    def __init__(
        self,
        *,
        order: OrderedSequence[SymbolId],
        bits: OrderedMapping[SymbolId, int],
        masks: OrderedMapping[SymbolId, int],
        links: Links,
    ) -> None:
        self.order = order
        self.bits = bits
        self.masks = masks
        self.links = links


def _gathered[K](keys: Iterable[K], *, mask: Callable[[K], int]) -> int:
    def union(found: int, key: K) -> int:
        return found | mask(key)

    return reduce(union, keys, 0)


def _round(
    masks: Masks,
    successors: OrderedMapping[int, FrozenList[int]],
) -> Masks:
    def mask(bit: int) -> int:
        return masks.get(bit, 0)

    return FrozenOrderedDict(
        (
            at,
            masks.get(at, 0) | _gathered(targets, mask=mask),
        )
        for at, targets in successors.items()
    )


def fixed_point[T](rounds: Iterable[T]) -> T:
    return next(after for before, after in pairwise(rounds) if before == after)


@lru_cache(maxsize=DIRECTIONS)
def _masks(successors: OrderedMapping[int, FrozenList[int]]) -> Masks:
    start = FrozenOrderedDict((bit, 1 << bit) for bit in successors)
    sums = accumulate(repeat(successors), _round, initial=start)
    return fixed_point(sums)


def closures(order: OrderedSequence[SymbolId], *, links: Links) -> Closures:
    at = FrozenOrderedDict((symbol, bit) for bit, symbol in enumerate(order))
    successors = FrozenOrderedDict(
        (
            bit,
            FrozenList(
                found
                for target in links(symbol)
                if (found := at.get(target)) is not None
            ),
        )
        for symbol, bit in at.items()
    )
    masks = _masks(successors)
    return Closures(
        order=FrozenList(at),
        bits=FrozenOrderedDict(
            (symbol, 1 << bit) for symbol, bit in at.items()
        ),
        masks=FrozenOrderedDict(
            (symbol, masks.get(bit, 0)) for symbol, bit in at.items()
        ),
        links=links,
    )


def _reached(seed: SymbolId, *, closures: Closures) -> int:
    masks = closures.masks
    found = masks.get(seed)
    if found is not None:
        return found

    def mask(target: SymbolId) -> int:
        return masks.get(target, 0)

    return _gathered(closures.links(seed), mask=mask)


def closure(seeds: OrderedCollection[SymbolId], *, closures: Closures) -> int:
    return _gathered(seeds, mask=partial(_reached, closures=closures))


def own(symbols: OrderedCollection[SymbolId], *, closures: Closures) -> int:
    def mask(symbol: SymbolId) -> int:
        return closures.bits.get(symbol, 0)

    return _gathered(symbols, mask=mask)


def members(mask: int, *, closures: Closures) -> FrozenList[SymbolId]:
    digits = (digit == "1" for digit in reversed(format(mask, "b")))
    return FrozenList(compress(closures.order, digits))


def by_path(closures: Closures) -> OrderedMapping[RepoPath, int]:
    grouped = group(FrozenList((each.path, each) for each in closures.order))
    return FrozenOrderedDict(
        (path, own(symbols, closures=closures))
        for path, symbols in sorted(grouped.items())
    )


type Neighbors[K] = Callable[[K], FrozenOrderedSet[K]]


@final
@record
class _Layer[K]:
    seen: FrozenOrderedSet[K]
    outgoing: FrozenOrderedDict[K, FrozenOrderedSet[K]]


def _advance[K](layer: _Layer[K], links: Neighbors[K]) -> _Layer[K]:
    new = FrozenOrderedSet(
        target
        for targets in layer.outgoing.values()
        for target in targets
        if target not in layer.seen
    )
    return _Layer(
        seen=layer.seen | new,
        outgoing=FrozenOrderedDict((node, links(node)) for node in new),
    )


def _more[K](layer: _Layer[K]) -> bool:
    return bool(layer.outgoing)


def _layers[K](
    starts: OrderedSet[K],
    *,
    links: Neighbors[K],
) -> Iterator[_Layer[K]]:
    first = _Layer(
        seen=FrozenOrderedSet(starts),
        outgoing=FrozenOrderedDict((node, links(node)) for node in starts),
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

    return FrozenOrderedSet(
        node for node, _ in reachable(starts, links=following)
    )


def _extended[K](
    frontier: OrderedMapping[K, FrozenList[K]],
    layer: _Layer[K],
) -> OrderedMapping[K, FrozenList[K]]:
    return FrozenOrderedDict(
        (target, FrozenList((*route, target)))
        for node, route in reversed(frontier.items())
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

    root = FrozenOrderedDict(((start, FrozenList((start,))),))
    layers = _layers(FrozenOrderedSet((start,)), links=following)
    for frontier in accumulate(layers, _extended, initial=root):
        yield from frontier.items()
