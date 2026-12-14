from functools import partial, reduce
from itertools import accumulate, compress, pairwise, repeat
lazy from collections.abc import Mapping, Sequence

from std.collections import FrozenList, FrozenOrderedDict
lazy from std.collections import OrderedCollection, OrderedSet

lazy from librarian.core.symbols import SymbolId


def combined[K](nodes: OrderedCollection[K], *, masks: Mapping[K, int]) -> int:
    return reduce(lambda found, node: found | masks.get(node, 0), nodes, 0)


def _round(
    masks: Mapping[SymbolId, int],
    *,
    links: Mapping[SymbolId, OrderedSet[SymbolId]],
) -> FrozenOrderedDict[SymbolId, int]:
    return FrozenOrderedDict(
        (node, masks.get(node, 0) | combined(targets, masks=masks))
        for node, targets in links.items()
    )


def propagated(
    own: Mapping[SymbolId, int],
    *,
    links: Mapping[SymbolId, OrderedSet[SymbolId]],
) -> FrozenOrderedDict[SymbolId, int]:
    step = partial(_round, links=links)
    rounds = accumulate(
        repeat(step),
        lambda masks, apply: apply(masks),
        initial=FrozenOrderedDict(own),
    )
    return next(after for before, after in pairwise(rounds) if before == after)


def positions[T](rows: Sequence[T]) -> FrozenOrderedDict[T, int]:
    return FrozenOrderedDict(
        (row, 1 << index) for index, row in enumerate(rows)
    )


def selected[T](rows: Sequence[T], *, mask: int) -> FrozenList[T]:
    return FrozenList(
        compress(rows, (digit == "1" for digit in reversed(format(mask, "b"))))
    )
