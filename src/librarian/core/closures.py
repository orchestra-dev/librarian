from functools import lru_cache, partial, reduce
from itertools import accumulate, compress, pairwise, repeat
from typing import Final, final
lazy from collections.abc import (
    Callable,
    Iterable,
    Mapping,
    Sequence,
)

from std.collections import FrozenList, FrozenOrderedDict
from std.record import record
lazy from std.collections import OrderedCollection

from librarian.core.grouping import group
lazy from librarian.core.symbols import SymbolId
lazy from librarian.core.tree import RepoPath

DIRECTIONS: Final = 2

type Links = Callable[[SymbolId], Iterable[SymbolId]]
type Masks = FrozenOrderedDict[int, int]


@final
@record
class Closures:
    order: FrozenList[SymbolId]
    bits: FrozenOrderedDict[SymbolId, int]
    masks: FrozenOrderedDict[SymbolId, int]
    links: Links


def _gathered[K](keys: Iterable[K], *, mask: Callable[[K], int]) -> int:
    return reduce(lambda found, key: found | mask(key), keys, 0)


def _round(masks: Masks, *, successors: Mapping[int, FrozenList[int]]) -> Masks:
    return FrozenOrderedDict(
        (
            at,
            masks.get(at, 0)
            | _gathered(targets, mask=lambda each: masks.get(each, 0)),
        )
        for at, targets in successors.items()
    )


def _fixed(start: Masks, *, step: Callable[[Masks], Masks]) -> Masks:
    rounds = accumulate(
        repeat(step), lambda masks, apply: apply(masks), initial=start
    )
    return next(after for before, after in pairwise(rounds) if before == after)


@lru_cache(maxsize=DIRECTIONS)
def _masks(successors: FrozenOrderedDict[int, FrozenList[int]]) -> Masks:
    return _fixed(
        FrozenOrderedDict((bit, 1 << bit) for bit in successors),
        step=lambda masks: _round(masks, successors=successors),
    )


def closures(order: Sequence[SymbolId], *, links: Links) -> Closures:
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
    return _gathered(
        closures.links(seed), mask=lambda target: masks.get(target, 0)
    )


def closure(seeds: OrderedCollection[SymbolId], *, closures: Closures) -> int:
    return _gathered(seeds, mask=partial(_reached, closures=closures))


def own(symbols: OrderedCollection[SymbolId], *, closures: Closures) -> int:
    bits = closures.bits
    return _gathered(symbols, mask=lambda symbol: bits.get(symbol, 0))


def members(mask: int, *, closures: Closures) -> FrozenList[SymbolId]:
    digits = (digit == "1" for digit in reversed(format(mask, "b")))
    return FrozenList(compress(closures.order, digits))


def by_path(closures: Closures) -> FrozenOrderedDict[RepoPath, int]:
    grouped = group(FrozenList((each.path, each) for each in closures.order))
    return FrozenOrderedDict(
        (path, own(symbols, closures=closures))
        for path, symbols in sorted(grouped.items())
    )
