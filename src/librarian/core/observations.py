from itertools import chain

from std.collections import FrozenList, FrozenOrderedSet
from std.record import record


@record
class Kind:
    name: str


@record
class Synced:
    kinds: FrozenList[Kind]


@record
class Refused:
    kind: Kind
    reason: str


def merged(ours: str, *, theirs: str) -> str:
    if not theirs or ours == theirs:
        return ours
    if not ours:
        return theirs
    combined_splitlines = chain(ours.splitlines(), theirs.splitlines())
    lines = FrozenOrderedSet.of(combined_splitlines)
    return "".join(f"{line}\n" for line in sorted(lines))
