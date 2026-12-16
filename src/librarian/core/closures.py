from functools import lru_cache, partial, reduce
from itertools import accumulate, compress, pairwise, repeat
from typing import Final, final
lazy from collections.abc import Callable, Iterable

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    OrderedMapping,
    OrderedSequence,
)
lazy from std.collections import OrderedCollection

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
    masks: Masks, *, successors: OrderedMapping[int, FrozenList[int]]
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


def _fixed(start: Masks, *, step: Callable[[Masks], Masks]) -> Masks:
    def advance(masks: Masks, apply: Callable[[Masks], Masks]) -> Masks:
        return apply(masks)

    rounds = accumulate(repeat(step), advance, initial=start)
    return next(after for before, after in pairwise(rounds) if before == after)


@lru_cache(maxsize=DIRECTIONS)
def _masks(successors: OrderedMapping[int, FrozenList[int]]) -> Masks:
    return _fixed(
        FrozenOrderedDict((bit, 1 << bit) for bit in successors),
        step=partial(_round, successors=successors),
    )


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
