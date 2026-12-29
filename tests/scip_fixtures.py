from enum import Enum
from typing import Final, final

from std.record import record


def varint(value: int) -> bytes:
    bits = value & ((1 << 64) - 1)
    count = max(1, -(-bits.bit_length() // 7))
    return bytes(
        bits >> 7 * group & 0x7F | (0x80 if group < count - 1 else 0)
        for group in range(count)
    )


def tag(number: int, wire: int) -> bytes:
    return varint(number << 3 | wire)


def field_bytes(number: int, data: bytes) -> bytes:
    return tag(number, 2) + varint(len(data)) + data


def field_int(number: int, value: int) -> bytes:
    return tag(number, 0) + varint(value)


@final
@record
class Range:
    line: int
    start: int
    end: int


class OccurrenceRole(Enum):
    REFERENCE = "reference"
    DEFINITION = "definition"


class RangeEncoding(Enum):
    NUMERIC = "numeric"
    TYPED = "typed"


def occ(
    symbol: str,
    at: Range,
    *,
    role: OccurrenceRole = OccurrenceRole.REFERENCE,
    encoding: RangeEncoding = RangeEncoding.NUMERIC,
) -> bytes:
    span = (
        field_bytes(
            8,
            field_int(1, at.line)
            + field_int(2, at.start)
            + field_int(3, at.end),
        )
        if encoding is RangeEncoding.TYPED
        else field_bytes(1, varint(at.line) + varint(at.start) + varint(at.end))
    )
    roles = field_int(3, 1) if role is OccurrenceRole.DEFINITION else b""
    return span + field_bytes(2, symbol.encode()) + roles


def doc(file_name: str, *occurrences: bytes) -> bytes:
    return field_bytes(
        2,
        field_bytes(1, file_name.encode())
        + b"".join(field_bytes(2, o) for o in occurrences),
    )


def index(*docs: bytes) -> bytes:
    return field_bytes(1, b"") + b"".join(docs)


RUST_RUN: Final = occ(
    "rust-analyzer cargo sample 0.1.0 run().",
    Range(line=0, start=7, end=10),
    role=OccurrenceRole.DEFINITION,
)


TOTAL, INVOICE, AMOUNT = (
    "py . shop billing/total().",
    "py . shop billing/Invoice#",
    "py . shop billing/Invoice#amount().",
)
CALLER: Final = """\
from billing import total as t


def report(inv):
    return t(inv.items)


def total(x):
    return x
"""


def billing_index(*, encoding: RangeEncoding = RangeEncoding.NUMERIC) -> bytes:
    document = doc(
        "billing.py",
        occ(
            TOTAL,
            Range(line=5, start=4, end=9),
            role=OccurrenceRole.DEFINITION,
            encoding=encoding,
        ),
        occ(
            INVOICE,
            Range(line=9, start=6, end=13),
            role=OccurrenceRole.DEFINITION,
            encoding=encoding,
        ),
        occ(
            AMOUNT,
            Range(line=14, start=8, end=14),
            role=OccurrenceRole.DEFINITION,
            encoding=encoding,
        ),
        occ(TOTAL, Range(line=15, start=15, end=20), encoding=encoding),
        occ(AMOUNT, Range(line=19, start=20, end=26), encoding=encoding),
        occ("local 0", Range(line=6, start=15, end=16), encoding=encoding),
    )
    parsed_document = doc(
        "caller.py",
        occ(TOTAL, Range(line=0, start=21, end=26), encoding=encoding),
        occ(TOTAL, Range(line=4, start=11, end=12), encoding=encoding),
        occ(
            "py . shop caller/total().",
            Range(line=7, start=4, end=9),
            role=OccurrenceRole.DEFINITION,
            encoding=encoding,
        ),
    )
    return index(
        document,
        parsed_document,
    )


IMPL_SRC: Final = """\
class Priced:
    def price(self):
        raise NotImplementedError


class Book(Priced):
    def price(self):
        return 1
"""


def symbol_info(symbol: str, implements: str) -> bytes:
    relationship = field_bytes(1, implements.encode()) + field_int(3, 1)
    return field_bytes(1, symbol.encode()) + field_bytes(4, relationship)
