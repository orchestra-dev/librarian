from itertools import chain
from typing import final

from std.collections import FrozenList, FrozenOrderedSet
from std.record import record


@final
@record
class Kind:
    name: str


@final
@record
class Synced:
    kinds: FrozenList[Kind]


@final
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
