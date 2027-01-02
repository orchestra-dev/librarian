from enum import Enum, auto
from fnmatch import fnmatchcase
from typing import Final, assert_never
lazy from collections.abc import Iterable

from std.collections import FrozenList, OrderedSequence

from librarian.core.tree import SEPARATOR, normalized

ANY_DEPTH: Final = "**"
NEGATION: Final = "!"


class Reading(Enum):
    SEGMENTS = auto()
    WIDE = auto()


def _widths(reading: Reading, *, count: int) -> range:
    match reading:
        case Reading.SEGMENTS:
            return range(1, min(count, 1) + 1)
        case Reading.WIDE:
            return range(1, count + 1)
        case _:
            assert_never(reading)


def _matches(
    pattern: OrderedSequence[str],
    *,
    parts: OrderedSequence[str],
    reading: Reading,
) -> bool:
    match (pattern, parts):
        case ([], []):
            return True
        case ([first, *rest], _) if first == ANY_DEPTH:
            remaining = FrozenList.of(rest)
            return any(
                _matches(
                    remaining,
                    parts=FrozenList.of(parts[start:]),
                    reading=reading,
                )
                for start in range(len(parts) + 1)
            )
        case ([first, *rest], _):
            remaining = FrozenList.of(rest)
            return any(
                fnmatchcase(SEPARATOR.join(parts[:width]), first)
                and _matches(
                    remaining,
                    parts=FrozenList.of(parts[width:]),
                    reading=reading,
                )
                for width in _widths(reading, count=len(parts))
            )
        case _:
            return False


def _anchored(glob: str, *, base: str) -> FrozenList[str]:
    return FrozenList.of(
        normalized(f"{base}{SEPARATOR}{glob}").split(SEPARATOR)
    )


def _patterns(
    glob: str,
    *,
    base: str,
    reading: Reading,
) -> FrozenList[FrozenList[str]]:
    match reading:
        case Reading.WIDE if glob.startswith(NEGATION):
            return FrozenList(FrozenList(ANY_DEPTH))
        case Reading.WIDE if SEPARATOR not in glob:
            return FrozenList(
                _anchored(glob, base=base),
                _anchored(f"{ANY_DEPTH}{SEPARATOR}{glob}", base=base),
            )
        case Reading.WIDE | Reading.SEGMENTS:
            return FrozenList(_anchored(glob, base=base))
        case _:
            assert_never(reading)


def globbed(
    parts: Iterable[str],
    *,
    base: str,
    globs: Iterable[str],
    reading: Reading,
) -> bool:
    segments = FrozenList.of(parts)
    return any(
        _matches(pattern, parts=segments, reading=reading)
        for glob in globs
        for pattern in _patterns(glob, base=base, reading=reading)
    )
