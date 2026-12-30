from collections.abc import Iterable
from typing import final

from google.protobuf.message import Message

@final
class _SingleLineRange(Message):
    line: int
    start_character: int
    end_character: int

@final
class _MultiLineRange(Message):
    start_line: int
    start_character: int
    end_line: int
    end_character: int

@final
class _Diagnostic(Message):
    severity: int

@final
class Occurrence(Message):
    range: Iterable[int]
    symbol: str
    symbol_roles: int
    diagnostics: Iterable[_Diagnostic]
    enclosing_range: Iterable[int]
    single_line_range: _SingleLineRange
    multi_line_range: _MultiLineRange

@final
class _Relationship(Message):
    symbol: str
    is_implementation: bool

@final
class _SymbolInformation(Message):
    symbol: str
    relationships: Iterable[_Relationship]

@final
class DocumentPath(Message):
    relative_path: str

@final
class Document(Message):
    relative_path: str
    occurrences: Iterable[Occurrence]
    symbols: Iterable[_SymbolInformation]
    position_encoding: int
