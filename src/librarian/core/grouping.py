from itertools import chain
lazy from collections.abc import Iterable

from std.collections import (
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    grouped,
)


def _key[K, V](pair: tuple[K, V]) -> K:
    key, _ = pair
    return key


def group[K, V](
    pairs: Iterable[tuple[K, V]],
) -> OrderedMapping[K, FrozenOrderedSet[V]]:
    return FrozenOrderedDict(
        (key, FrozenOrderedSet(value for _, value in run))
        for key, run in grouped(pairs, by=_key).items()
    )


def regrouped[K, V](
    groups: OrderedMapping[K, FrozenOrderedSet[V]],
    *,
    removed: Iterable[tuple[K, V]],
    added: Iterable[tuple[K, V]],
) -> FrozenOrderedDict[K, FrozenOrderedSet[V]]:
    before, after = FrozenOrderedSet(removed), FrozenOrderedSet(added)
    gone = group(pair for pair in before if pair not in after)
    fresh = group(pair for pair in after if pair not in before)
    changed = FrozenOrderedSet(chain(gone, fresh))
    additions = ((key, fresh.get(key, ())) for key in changed)
    rebuilt = (
        (
            key,
            FrozenOrderedSet(
                chain(
                    (
                        value
                        for value in groups.get(key, ())
                        if value not in gone.get(key, ())
                    ),
                    added_values,
                )
            ),
        )
        for key, added_values in additions
    )
    return FrozenOrderedDict(
        chain(
            (
                (key, values)
                for key, values in groups.items()
                if key not in changed
            ),
            ((key, values) for key, values in rebuilt if values),
        )
    )
