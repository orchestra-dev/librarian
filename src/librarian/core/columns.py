import re
from bisect import bisect_right
from enum import IntEnum
from itertools import accumulate
from re import Match
from typing import Final, assert_never, final

from std.collections import FrozenList, FrozenOrderedDict
from std.record import record
from std.result import Err, catching

from librarian.core.symbols import Position

NON_ASCII: Final = re.compile(r"[^\x00-\x7f]")


class PositionEncoding(IntEnum):
    UNSPECIFIED = 0
    UTF8 = 1
    UTF16 = 2
    UTF32 = 3


@final
@record
class Column:
    characters: int
    utf16: int
    utf8: int

    def after(self, found: Match[str]) -> Column:
        gap = found.start() - self.characters
        char = found.group()
        return Column(
            characters=found.end(),
            utf16=self.utf16 + gap + len(char.encode("utf-16-le")) // 2,
            utf8=self.utf8 + gap + len(char.encode()),
        )


START: Final = Column(characters=0, utf16=0, utf8=0)
type Columns = FrozenOrderedDict[int, FrozenList[Column]]


def _line_columns(line: str) -> FrozenList[Column]:
    matches = NON_ASCII.finditer(line)
    return FrozenList.of(accumulate(matches, Column.after, initial=START))


@catching(UnicodeDecodeError)
def _columns(source: bytes) -> Columns:
    return FrozenOrderedDict.of_pairs(
        (number, _line_columns(line))
        for number, line in enumerate(source.decode().split("\n"), 1)
        if not line.isascii()
    )


def columns(source: bytes) -> Columns | None:
    if source.isascii():
        return FrozenOrderedDict()
    found = _columns(source)
    return None if isinstance(found, Err) else found.value


def byte_position(
    at: Position,
    *,
    lines: Columns,
    encoding: PositionEncoding,
) -> Position | None:
    if not (offsets := lines.get(at.line)):
        return at

    def units(column: Column) -> int:
        match encoding:
            case PositionEncoding.UTF8:
                return column.utf8
            case PositionEncoding.UTF16 | PositionEncoding.UNSPECIFIED:
                return column.utf16
            case PositionEncoding.UTF32:
                return column.characters
            case _:
                assert_never(encoding)

    index = bisect_right(offsets, at.column, key=units)
    if not index:
        return None
    match offsets[index - 1 : index + 1]:
        case [previous, following] if (
            at.column - units(previous)
            >= following.characters - previous.characters
        ):
            return None
        case [previous, *_]:
            return Position(
                line=at.line, column=previous.utf8 + at.column - units(previous)
            )
        case _:
            return None
