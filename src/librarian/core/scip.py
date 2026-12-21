import re
from bisect import bisect_right
from dataclasses import replace
from enum import Enum, IntEnum, StrEnum, auto
from functools import partial, reduce
from itertools import accumulate, batched, chain, takewhile
from typing import Final, NewType, assert_never, final, override
lazy from collections.abc import (
    Callable,
    Iterable,
    Iterator,
)

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
    OrderedSet,
)
from std.record import error, record, stateful
from std.result import Err, Ok, Result, collected

from librarian.core.columns import (
    Columns,
    PositionEncoding,
    byte_position,
    columns,
)
from librarian.core.digests import Digest, blob_id, content_digest
from librarian.core.edges import Edge, EdgeKind, Site, kind_for_target
from librarian.core.grouping import group
from librarian.core.implicit import (
    CONSTRUCTION_DUNDERS,
    Construction,
    Conversion,
    DeclaredType,
    Dispatch,
    Element,
    Elements,
    ImplicitCall,
    Lookup,
    Named,
    Rendering,
    TypeAlias,
    Typed,
    TypeRef,
    dispatch,
    implicit_calls,
    module_names,
)
from librarian.core.languages import Grammar, spec_for
from librarian.core.symbols import (
    Alias,
    Declaration,
    Position,
    Span,
    SymbolId,
    SymbolKind,
    TopLevel,
    body_of,
    body_spans,
    declarations,
    extract,
    import_lines,
    innermost,
    kind_of,
    signature_of,
)
from librarian.core.tree import RepoPath, parse_path
lazy from librarian.core.symbols import Symbol

DECLARATIONS_PER_BLOCK: Final = 16
DEFINITION: Final = 0x1
IMPORT_ROLE: Final = 0x2
INDEX_DOCUMENTS: Final = 2
DOCUMENT_PATH: Final = 1
DOCUMENT_OCCURRENCES: Final = 2
DOCUMENT_SYMBOLS: Final = 3
DOCUMENT_POSITION_ENCODING: Final = 6
OCCURRENCE_RANGE: Final = 1
OCCURRENCE_SYMBOL: Final = 2
OCCURRENCE_ROLES: Final = 3
OCCURRENCE_DIAGNOSTICS: Final = 6
DIAGNOSTIC_SEVERITY: Final = 1
SEVERITY_ERROR: Final = 1
OCCURRENCE_SINGLE_LINE: Final = 8
OCCURRENCE_MULTI_LINE: Final = 9
INFO_SYMBOL: Final = 1
INFO_RELATIONSHIPS: Final = 4
RELATIONSHIP_SYMBOL: Final = 1
RELATIONSHIP_IS_IMPLEMENTATION: Final = 3
LOCAL: Final = "local "
MODULE_SUFFIXES: Final = ("/", "/__init__:")

RUST_TRAIT_IMPL: Final = re.compile(
    r"impl#\[[^\]]*\]\[([^\]]+)\]([^/#\[\]().]+)\(\)\.$"
)
METHOD: Final = re.compile(r"(?:^|[/ ])([^/# ]+)#([^/#().]+)\(\)\.$")
PYTHON_SCHEME: Final = "scip-python"
SYMBOL_FIELDS: Final = 4
CLASS_SUFFIX: Final = "#"
MODULE_SUFFIX: Final = "/"
FIELD_SUFFIX: Final = "."
METHOD_SUFFIX: Final = "()."
ITERABLE_FORMS: Final = FrozenOrderedSet((
    "builtins.list",
    "builtins.tuple",
    "builtins.set",
    "builtins.frozenset",
    "builtins.dict",
    "typing.Iterable",
    "typing.Iterator",
    "typing.Collection",
    "typing.Sequence",
    "typing.MutableSequence",
    "typing.AbstractSet",
    "typing.MutableSet",
    "typing.Mapping",
    "typing.MutableMapping",
    "std.collections.FrozenList",
    "std.collections.FrozenOrderedSet",
    "std.collections.FrozenOrderedDict",
    "std.collections.OrderedCollection",
    "std.collections.OrderedSequence",
    "std.collections.OrderedSet",
    "std.collections.OrderedMapping",
))
MAPPING_FORMS: Final = FrozenOrderedSet((
    "builtins.dict",
    "typing.Mapping",
    "typing.MutableMapping",
    "std.collections.FrozenOrderedDict",
    "std.collections.OrderedMapping",
))


class Wire(IntEnum):
    VARINT = 0
    FIXED64 = 1
    LENGTH = 2
    FIXED32 = 5


FIXED_WIDTHS: Final = FrozenOrderedDict[int, int]((
    (Wire.FIXED64, 8),
    (Wire.FIXED32, 4),
))


@final
@error
class TruncatedVarintError(ValueError):
    @override
    def __str__(self) -> str:
        return "truncated varint"


@final
@error
class UnsupportedWireError(ValueError):
    wire: int

    @override
    def __str__(self) -> str:
        return f"unsupported wire type {self.wire}"


@final
@error
class InvalidFieldError(ValueError):
    @override
    def __str__(self) -> str:
        return "invalid SCIP field"


type DecodeError = (
    TruncatedVarintError | UnsupportedWireError | InvalidFieldError
)
type Decoded[T] = Result[T, DecodeError]
type Read[T] = Decoded[tuple[T, int]]


@final
@record
class Field:
    number: int
    value: int | bytes


class Diagnostic(Enum):
    NO_ERROR = auto()
    ERROR = auto()


@final
@record
class Occurrence:
    symbol: str
    roles: int
    start: Position
    end: Position
    diagnostic: Diagnostic = Diagnostic.NO_ERROR

    @property
    def reports_error(self) -> bool:
        return self.diagnostic is Diagnostic.ERROR

    @property
    def is_definition(self) -> bool:
        return bool(self.roles & DEFINITION)

    @property
    def is_import(self) -> bool:
        return bool(self.roles & IMPORT_ROLE)

    @property
    def names_module(self) -> bool:
        return self.symbol.endswith(MODULE_SUFFIXES)


@final
@record
class Implementation:
    implementer: str
    implemented: str


ScipPath = NewType("ScipPath", str)


@final
@record
class Document:
    relative_path: ScipPath
    occurrences: FrozenList[Occurrence]
    implementations: FrozenList[Implementation]
    encoding: PositionEncoding = PositionEncoding.UNSPECIFIED

    def valid_positions(self, lines: Columns | None) -> bool:
        return lines is not None and (
            not lines
            or all(
                byte_position(at, lines=lines, encoding=self.encoding)
                is not None
                for item in self.occurrences
                for at in (item.start, item.end)
            )
        )

    def aligned(self, snapshot: Snapshot | None) -> Document:
        if snapshot is None:
            return self
        lines = snapshot.columns
        if lines is None:
            return replace(
                self, occurrences=FrozenList(), implementations=FrozenList()
            )
        if not lines:
            return self

        def aligned(found: Occurrence) -> Occurrence | None:
            start = byte_position(
                found.start, lines=lines, encoding=self.encoding
            )
            end = byte_position(found.end, lines=lines, encoding=self.encoding)
            if start is found.start and end is found.end:
                return found
            return (
                replace(found, start=start, end=end)
                if start is not None and end is not None
                else None
            )

        return replace(
            self,
            occurrences=FrozenList(
                filter(None, map(aligned, self.occurrences))
            ),
            encoding=PositionEncoding.UTF8,
        )

    @property
    def reports_error(self) -> bool:
        return any(found.reports_error for found in self.occurrences)


@final
@record
class Snapshot:
    path: RepoPath
    hash: str
    symbols: FrozenList[Symbol]
    imports: FrozenList[int]
    module_names: FrozenList[TypeRef]
    implicit: FrozenList[ImplicitCall]
    dispatch: Dispatch
    bodies: FrozenList[Span]
    columns: Columns | None


@final
@record
class IndexRevision:
    context: Digest
    interfaces: FrozenOrderedDict[str, Digest]
    settings: FrozenOrderedDict[str, Digest]


@final
@record
class IndexerPin:
    name: str
    version: str

    @override
    def __str__(self) -> str:
        return f"{self.name}@{self.version}"


@final
@record
class SnapshotRef:
    path: RepoPath
    hash: str
    digest: Digest


type IndexFile = Snapshot | SnapshotRef


@final
@record
class IndexMeta[T: IndexFile = Snapshot]:
    commit: str | None
    files: FrozenList[T]
    commands: FrozenList[str]
    syntax_errors: FrozenList[RepoPath] = FrozenList()
    revision: IndexRevision | None = None
    data: Digest | None = None
    indexers: FrozenList[IndexerPin] = FrozenList()

    def snapshots(self) -> OrderedMapping[str, T]:
        return FrozenOrderedDict((str(snap.path), snap) for snap in self.files)

    def with_files[V: IndexFile](
        self, files: OrderedSequence[V]
    ) -> IndexMeta[V]:
        return IndexMeta(
            commit=self.commit,
            files=FrozenList(files),
            commands=self.commands,
            syntax_errors=self.syntax_errors,
            revision=self.revision,
            data=self.data,
            indexers=self.indexers,
        )


type IndexManifest = IndexMeta[SnapshotRef]
type IndexInfo = IndexMeta | IndexManifest
type IndexUpdate = IndexMeta | IndexMeta[IndexFile]


@final
@record
class SymbolHashes:
    id: SymbolId
    signature: Digest
    body: Digest


class Ownership(Enum):
    EXACT = auto()
    ENCLOSING = auto()


@final
@record
class Target:
    id: SymbolId
    kind: EdgeKind
    owner: Ownership
    category: SymbolKind

    @classmethod
    def of(cls, symbol: Declaration | TopLevel, *, owner: Ownership) -> Target:
        return cls(
            id=symbol.id,
            kind=kind_for_target(symbol),
            owner=owner,
            category=kind_of(symbol),
        )

    @property
    def reference(self) -> EdgeKind:
        return self.kind if self.owner is Ownership.EXACT else EdgeKind.MEMBER


@final
@record
class DeclarationBlock:
    first: int
    last: int
    declarations: FrozenList[Declaration]


@final
@record
class Container:
    path: RepoPath
    blocks: FrozenList[DeclarationBlock]
    named: FrozenOrderedDict[Position, Declaration]
    toplevel: TopLevel
    snapshot: Snapshot

    def site(self, at: Position) -> Site:
        bodies = self.snapshot.bodies
        started = bisect_right(bodies, at, key=_starts)
        match bodies[started - 1 : started]:
            case [Span(end=end)] if at <= end:
                return Site.BODY
            case _:
                return Site.SIGNATURE

    def declarations_at(self, at: Position) -> OrderedSequence[Declaration]:
        return FrozenList(
            symbol
            for block in self.blocks
            if block.first <= at.line <= block.last
            for symbol in block.declarations
        )

    def owners(self, at: Position) -> OrderedSequence[SymbolId]:
        candidates = self.declarations_at(at)
        match innermost(candidates, position=at):
            case None:
                return FrozenList((self.toplevel.id,))
            case owner:
                return FrozenList(
                    symbol.id
                    for symbol in candidates
                    if symbol.span == owner.span
                )


def _starts(span: Span) -> Position:
    return span.start


def _then[T, U](
    decoded: Decoded[T], *, step: Callable[[T], Decoded[U]]
) -> Decoded[U]:
    match decoded:
        case Ok(value):
            return step(value)
        case failed:
            return Err(failed.error)


def _varint(buf: bytes, *, start: int) -> Read[int]:
    data = memoryview(buf)[start:]
    size = next(
        (offset + 1 for offset, byte in enumerate(data) if not byte & 0x80), 0
    )
    if not size:
        return Err(TruncatedVarintError())
    value = sum(
        (byte & 0x7F) << (7 * offset) for offset, byte in enumerate(data[:size])
    )
    return Ok((value, start + size))


def _bytes_field(
    buf: bytes, *, number: int, begin: int, size: int
) -> Read[Field]:
    end = begin + size
    if end > len(buf):
        return Err(InvalidFieldError())
    return Ok((Field(number=number, value=buf[begin:end]), end))


def _payload(buf: bytes, *, tagged: tuple[int, int]) -> Read[Field]:
    tag, start = tagged
    number = tag >> 3
    match tag & 7, _varint(buf, start=start):
        case Wire.VARINT, Ok((value, end)):
            return Ok((Field(number=number, value=value), end))
        case Wire.LENGTH, Ok((size, begin)):
            return _bytes_field(buf, number=number, begin=begin, size=size)
        case Wire.VARINT | Wire.LENGTH, Err(error):
            return Err(error)
        case wire, _ if (width := FIXED_WIDTHS.get(wire)) is not None:
            return _bytes_field(buf, number=number, begin=start, size=width)
        case wire, _:
            return Err(UnsupportedWireError(wire=wire))


def _field(buf: bytes, *, start: int) -> Read[Field]:
    def read_payload(tagged: tuple[int, int]) -> Read[Field]:
        return _payload(buf, tagged=tagged)

    return _then(
        _varint(buf, start=start),
        step=read_payload,
    )


def _after[T](
    read: Read[T] | None, *, reader: Callable[[int], Read[T]], size: int
) -> Read[T] | None:
    match read:
        case Ok((_, end)) if end < size:
            return reader(end)
        case _:
            return None


def _item[T](read: tuple[T, int]) -> Decoded[T]:
    item, _ = read
    return Ok(item)


def _repeated[T](
    reader: Callable[[int], Read[T]], *, size: int
) -> Decoded[FrozenList[T]]:
    def advance(read: Read[T] | None, _: int) -> Read[T] | None:
        return _after(read, reader=reader, size=size)

    reads = accumulate(
        range(size),
        advance,
        initial=reader(0) if size else None,
    )

    def has_read(read: Read[T] | None) -> bool:
        return read is not None

    return collected(
        _then(read, step=_item)
        for read in takewhile(has_read, reads)
        if read is not None
    )


def fields(buf: bytes) -> Decoded[FrozenList[Field]]:
    def read_field(start: int) -> Read[Field]:
        return _field(buf, start=start)

    return _repeated(read_field, size=len(buf))


def _int32(value: int) -> int:
    unsigned = value & 0xFFFFFFFF
    return unsigned - (1 << 32) if unsigned & 0x80000000 else unsigned


def _packed(buf: bytes) -> Decoded[FrozenList[int]]:
    def read_value(start: int) -> Read[int]:
        return _varint(buf, start=start)

    def signed(values: Iterable[int]) -> Decoded[FrozenList[int]]:
        return Ok(FrozenList(map(_int32, values)))

    return _then(
        _repeated(read_value, size=len(buf)),
        step=signed,
    )


def _blobs(
    found: OrderedSequence[Field], *, number: int
) -> OrderedSequence[bytes]:
    return FrozenList(
        field.value
        for field in found
        if field.number == number and isinstance(field.value, bytes)
    )


def _ints(
    found: OrderedSequence[Field], *, number: int
) -> OrderedSequence[int]:
    return FrozenList(
        _int32(field.value)
        for field in found
        if field.number == number and isinstance(field.value, int)
    )


def _text(found: OrderedSequence[Field], *, number: int) -> str:
    return next(reversed(_blobs(found, number=number)), b"").decode()


def _int(found: OrderedSequence[Field], *, number: int) -> int:
    return next(reversed(_ints(found, number=number)), 0)


def _span(values: OrderedSequence[int]) -> Span:
    match values:
        case [line, start, end]:
            return Span(
                start=Position(line=line + 1, column=start),
                end=Position(line=line + 1, column=end),
            )
        case [start_line, start, end_line, end]:
            return Span(
                start=Position(line=start_line + 1, column=start),
                end=Position(line=end_line + 1, column=end),
            )
        case _:
            return Span(
                start=Position(line=1, column=0), end=Position(line=1, column=0)
            )


def _numeric_range(found: OrderedSequence[Field]) -> Decoded[FrozenList[int]]:
    def joined(packed: Iterable[Iterable[int]]) -> Decoded[FrozenList[int]]:
        return Ok(
            FrozenList(
                chain(
                    chain.from_iterable(packed),
                    _ints(found, number=OCCURRENCE_RANGE),
                )
            )
        )

    return _then(
        collected(
            _packed(blob) for blob in _blobs(found, number=OCCURRENCE_RANGE)
        ),
        step=joined,
    )


def _numbered(
    blob: bytes, *, numbers: Iterable[int]
) -> Decoded[FrozenList[int]]:
    def numbered(inner: OrderedSequence[Field]) -> Decoded[FrozenList[int]]:
        return Ok(FrozenList(_int(inner, number=number) for number in numbers))

    return _then(
        fields(blob),
        step=numbered,
    )


def _typed_range(
    found: OrderedSequence[Field],
) -> Decoded[FrozenList[int]] | None:
    single = next(reversed(_blobs(found, number=OCCURRENCE_SINGLE_LINE)), None)
    multi = next(reversed(_blobs(found, number=OCCURRENCE_MULTI_LINE)), None)
    if multi is not None:
        return _numbered(multi, numbers=(1, 2, 3, 4))
    if single is not None:
        return _numbered(single, numbers=(1, 2, 3))
    return None


def _severity(diagnostic: bytes) -> Decoded[int]:
    def severity(found: OrderedSequence[Field]) -> Decoded[int]:
        return Ok(_int(found, number=DIAGNOSTIC_SEVERITY))

    return _then(
        fields(diagnostic),
        step=severity,
    )


def _diagnostic(found: OrderedSequence[Field]) -> Decoded[Diagnostic]:
    def has_error(severities: Iterable[int]) -> Decoded[Diagnostic]:
        return Ok(
            Diagnostic.ERROR
            if SEVERITY_ERROR in severities
            else Diagnostic.NO_ERROR
        )

    return _then(
        collected(
            _severity(diagnostic)
            for diagnostic in _blobs(found, number=OCCURRENCE_DIAGNOSTICS)
        ),
        step=has_error,
    )


def _occurrence(found: OrderedSequence[Field]) -> Decoded[Occurrence]:
    def with_range(values: OrderedSequence[int]) -> Decoded[Occurrence]:
        def with_error(error: Diagnostic) -> Decoded[Occurrence]:
            return Ok(
                Occurrence(
                    symbol=_text(found, number=OCCURRENCE_SYMBOL),
                    roles=_int(found, number=OCCURRENCE_ROLES),
                    start=_span(values).start,
                    end=_span(values).end,
                    diagnostic=error,
                )
            )

        return _then(
            _diagnostic(found),
            step=with_error,
        )

    return _then(
        _typed_range(found) or _numeric_range(found),
        step=with_range,
    )


def occurrence(buf: bytes) -> Decoded[Occurrence]:
    return _then(fields(buf), step=_occurrence)


def _target(found: OrderedSequence[Field]) -> str | None:
    target = _blobs(found, number=RELATIONSHIP_SYMBOL)
    if not _int(found, number=RELATIONSHIP_IS_IMPLEMENTATION) or not target:
        return None
    return _text(found, number=RELATIONSHIP_SYMBOL)


def _implemented(relationship: bytes) -> Decoded[str | None]:
    def target(found: OrderedSequence[Field]) -> Decoded[str | None]:
        return Ok(_target(found))

    return _then(fields(relationship), step=target)


def _implementations_in(
    found: OrderedSequence[Field],
) -> Decoded[FrozenList[Implementation]]:
    implementer = _text(found, number=INFO_SYMBOL)

    def with_targets(
        targets: Iterable[str | None],
    ) -> Decoded[FrozenList[Implementation]]:
        return Ok(
            FrozenList(
                Implementation(implementer=implementer, implemented=target)
                for target in targets
                if target is not None
            )
        )

    return _then(
        collected(
            _implemented(relationship)
            for relationship in _blobs(found, number=INFO_RELATIONSHIPS)
        ),
        step=with_targets,
    )


def _implementations(info: bytes) -> Decoded[FrozenList[Implementation]]:
    return _then(fields(info), step=_implementations_in)


def _document(found: OrderedSequence[Field]) -> Decoded[Document]:
    encoding = _int(found, number=DOCUMENT_POSITION_ENCODING)
    if encoding not in PositionEncoding:
        return Err(InvalidFieldError())

    def with_occurrences(
        occurrences: Iterable[Occurrence],
    ) -> Decoded[Document]:
        def with_implementations(
            implementations: Iterable[Iterable[Implementation]],
        ) -> Decoded[Document]:
            return Ok(
                Document(
                    relative_path=ScipPath(_text(found, number=DOCUMENT_PATH)),
                    encoding=PositionEncoding(encoding),
                    occurrences=FrozenList(occurrences),
                    implementations=FrozenList(
                        chain.from_iterable(implementations)
                    ),
                )
            )

        return _then(
            collected(
                _implementations(info)
                for info in _blobs(found, number=DOCUMENT_SYMBOLS)
            ),
            step=with_implementations,
        )

    return _then(
        collected(
            occurrence(blob)
            for blob in _blobs(found, number=DOCUMENT_OCCURRENCES)
        ),
        step=with_occurrences,
    )


def document(buf: bytes) -> Decoded[Document]:
    return _then(fields(buf), step=_document)


def document_blobs(data: bytes) -> Decoded[OrderedSequence[bytes]]:
    def blobs(found: OrderedSequence[Field]) -> Decoded[OrderedSequence[bytes]]:
        return Ok(_blobs(found, number=INDEX_DOCUMENTS))

    return _then(
        fields(data),
        step=blobs,
    )


@final
@record
class EncodedDocument:
    encoded: bytes
    path: bytes
    payload: bytes


type IndexField = EncodedDocument | bytes


def _encoded(payload: bytes, *, encoded: bytes) -> Decoded[EncodedDocument]:
    match _field(payload, start=0):
        case Ok((Field(number=number, value=bytes() as path), _)) if (
            number == DOCUMENT_PATH and path
        ):
            return Ok(
                EncodedDocument(encoded=encoded, path=path, payload=payload)
            )
        case _:
            return Err(InvalidFieldError())


def _index_field(data: bytes, *, start: int) -> Read[IndexField]:
    match read := _field(data, start=start):
        case Err(error):
            return Err(error)
        case Ok((field, end)):
            encoded = data[start:end]
            if field.number != INDEX_DOCUMENTS:
                return Ok((encoded, end))
            if isinstance(field.value, int):
                return Err(InvalidFieldError())
            match result := _encoded(field.value, encoded=encoded):
                case Ok(found):
                    return Ok((found, end))
                case Err(error):
                    return Err(error)
                case _:
                    assert_never(result)
        case _:
            assert_never(read)


def index_fields(data: bytes) -> Decoded[FrozenList[IndexField]]:
    def read(start: int) -> Read[IndexField]:
        return _index_field(data, start=start)

    return _repeated(read, size=len(data))


def decode_index(data: bytes) -> Decoded[FrozenList[Document]]:
    def documents(
        blobs: OrderedSequence[bytes],
    ) -> Decoded[FrozenList[Document]]:
        return collected(document(blob) for blob in blobs)

    return _then(
        document_blobs(data),
        step=documents,
    )


def snapshot(path: RepoPath, *, source: bytes) -> Snapshot:
    return Snapshot(
        path=path,
        hash=blob_id(source),
        symbols=FrozenList(extract(path, source=source).values()),
        imports=FrozenList(import_lines(path, source=source)),
        module_names=FrozenList(module_names(path, source=source)),
        implicit=FrozenList(implicit_calls(path, source=source)),
        dispatch=dispatch(path, source=source),
        bodies=FrozenList(body_spans(path, source=source)),
        columns=columns(source),
    )


def indexable(documents: OrderedSequence[Document]) -> OrderedSequence[str]:
    return FrozenList(
        doc.relative_path
        for doc in documents
        if spec_for(doc.relative_path) is not None
    )


def syntax_errors(
    documents: OrderedSequence[Document],
) -> OrderedSequence[RepoPath]:
    return FrozenList(
        path
        for doc in documents
        if doc.reports_error
        and isinstance(path := parse_path(doc.relative_path), RepoPath)
    )


def index_meta(
    commit: str | None,
    *,
    commands: OrderedSequence[str],
    sources: OrderedMapping[str, bytes],
    data: bytes | None = None,
) -> IndexMeta:
    return IndexMeta(
        commit=commit,
        files=FrozenList(
            snapshot(path, source=source)
            for text, source in sources.items()
            if isinstance(path := parse_path(text), RepoPath)
        ),
        commands=FrozenList(commands),
        data=content_digest(data) if data is not None else None,
    )


def unchanged(
    meta: IndexManifest,
    *,
    commands: OrderedSequence[str],
    sources: OrderedMapping[str, bytes],
) -> bool:
    return meta.commands == FrozenList(commands) and FrozenOrderedDict(
        (path, snap.hash) for path, snap in meta.snapshots().items()
    ) == FrozenOrderedDict(
        (text, blob_id(source))
        for text, source in sources.items()
        if isinstance(parse_path(text), RepoPath)
    )


def symbol_hashes(
    symbols: OrderedSequence[Symbol],
) -> OrderedSequence[SymbolHashes]:
    return FrozenList(
        SymbolHashes(
            id=symbol.id, signature=signature_of(symbol), body=body_of(symbol)
        )
        for symbol in symbols
    )


def indexed_hashes(meta: IndexMeta) -> OrderedSequence[SymbolHashes]:
    return symbol_hashes(
        FrozenList(chain.from_iterable(snap.symbols for snap in meta.files))
    )


def indexed_grammars(meta: IndexInfo) -> OrderedSet[Grammar]:
    return FrozenOrderedSet(
        spec.grammar
        for snap in meta.files
        if (spec := spec_for(str(snap.path))) is not None
    )


def links_by_name(path: RepoPath, *, indexed: OrderedSet[Grammar]) -> bool:
    spec = spec_for(str(path))
    return spec is not None and spec.grammar not in indexed


def exact_symbols(
    symbols: OrderedSequence[SymbolHashes],
    *,
    indexed: OrderedSequence[SymbolHashes],
) -> OrderedSequence[SymbolId]:
    known = FrozenOrderedSet(indexed)
    return FrozenList(symbol.id for symbol in symbols if symbol in known)


def container_for(snapshot: Snapshot | None) -> Container | None:
    if snapshot is None or spec_for(str(snapshot.path)) is None:
        return None
    return _container(snapshot)


def _blocks(
    symbols: OrderedSequence[Declaration],
) -> OrderedSequence[DeclarationBlock]:
    return FrozenList(
        DeclarationBlock(
            first=min(symbol.span.start.line for symbol in block),
            last=max(symbol.span.end.line for symbol in block),
            declarations=FrozenList(block),
        )
        for block in batched(symbols, DECLARATIONS_PER_BLOCK, strict=False)
    )


def _container(snap: Snapshot) -> Container | None:
    match _toplevel(snap.symbols):
        case TopLevel() as toplevel:
            symbols = declarations(snap.symbols)
            named = FrozenOrderedDict(
                (symbol.name_at, symbol) for symbol in symbols
            )
            return Container(
                path=snap.path,
                blocks=FrozenList(_blocks(symbols)),
                named=named,
                toplevel=toplevel,
                snapshot=snap,
            )
        case None:
            return None


def _as_toplevel(symbol: Symbol) -> TopLevel | None:
    match symbol:
        case TopLevel():
            return symbol
        case _:
            return None


def _toplevel(symbols: OrderedSequence[Symbol]) -> TopLevel | None:
    return next(filter(None, map(_as_toplevel, symbols)), None)


def _definition_target(container: Container, *, found: Occurrence) -> Target:
    if found.start == found.end:
        return Target.of(container.toplevel, owner=Ownership.EXACT)
    named = container.named.get(found.start)
    if named is not None:
        return Target.of(named, owner=Ownership.EXACT)
    owner = innermost(
        container.declarations_at(found.start), position=found.start
    )
    return Target.of(owner or container.toplevel, owner=Ownership.ENCLOSING)


def _is_named_definition(found: Occurrence) -> bool:
    return (
        found.is_definition
        and bool(found.symbol)
        and not found.symbol.startswith(LOCAL)
        and not found.names_module
    )


def _alias_at(container: Container, *, found: Occurrence) -> Alias | None:
    if not found.is_definition or not found.names_module:
        return None
    match container.named.get(found.start):
        case Alias() as alias:
            return alias
        case _:
            return None


@final
@record
class ModuleAlias:
    symbol: str
    target: Target


@final
@record
class Bindings:
    defined: FrozenOrderedDict[str, Target] = FrozenOrderedDict()
    aliases: FrozenList[ModuleAlias] = FrozenList()
    implementations: FrozenList[Implementation] = FrozenList()

    def structural(
        self, shared: OrderedSet[str]
    ) -> Iterator[tuple[str, Target]]:
        for key, target in self.defined.items():
            if (
                key in shared
                or target.category is SymbolKind.CLASS
                or METHOD.search(key)
                or RUST_TRAIT_IMPL.search(key)
            ):
                yield key, target


def bindings(doc: Document, *, container: Container | None) -> Bindings:
    return Bindings(
        defined=FrozenOrderedDict(
            (found.symbol, _definition_target(container, found=found))
            for found in doc.occurrences
            if container is not None and _is_named_definition(found)
        ),
        aliases=FrozenList(
            ModuleAlias(
                symbol=found.symbol,
                target=Target.of(alias, owner=Ownership.EXACT),
            )
            for found in doc.occurrences
            if container is not None
            and (alias := _alias_at(container, found=found)) is not None
        ),
        implementations=doc.implementations,
    )


def rust_implementations(
    symbols: OrderedSequence[str],
) -> Iterator[Implementation]:
    methods = group(
        FrozenList(
            (match.groups(), symbol)
            for symbol in symbols
            if (match := METHOD.search(symbol)) is not None
        )
    )
    return (
        Implementation(implementer=symbol, implemented=target)
        for symbol in symbols
        if (match := RUST_TRAIT_IMPL.search(symbol)) is not None
        for target in methods.get(match.groups(), ())
    )


def _implementation_edges(
    pairs: Iterable[Implementation],
    *,
    defined: OrderedMapping[str, Target],
) -> OrderedSequence[Edge]:
    return FrozenList(
        Edge(
            src=implementer.id,
            dst=implemented.id,
            kind=EdgeKind.IMPLEMENTS,
            path=implementer.id.path,
        )
        for pair in pairs
        if (implementer := defined.get(pair.implementer)) is not None
        and (implemented := defined.get(pair.implemented)) is not None
    )


@final
@record
class Reference:
    symbol: str
    alias: str | None


@final
@record
class Referable:
    classes: Classes
    aliases: FrozenOrderedDict[tuple[str, str], Target]
    implementations: FrozenList[Edge]

    @classmethod
    def of(cls, documents: OrderedSequence[Bindings]) -> Referable:
        defined = FrozenOrderedDict(
            pair for doc in documents for pair in doc.defined.items()
        )
        relationships = FrozenList(
            pair for doc in documents for pair in doc.implementations
        )
        return cls(
            classes=Classes(
                defined=defined,
                bases=FrozenOrderedDict.of(
                    group(
                        (pair.implementer, pair.implemented)
                        for pair in relationships
                    )
                ),
            ),
            aliases=FrozenOrderedDict(
                ((alias.symbol, alias.target.id.name), alias.target)
                for doc in documents
                for alias in doc.aliases
            ),
            implementations=FrozenList(
                _implementation_edges(
                    chain(
                        relationships, rust_implementations(FrozenList(defined))
                    ),
                    defined=defined,
                )
            ),
        )

    def target(self, ref: Reference) -> Target | None:
        if ref.alias is not None:
            return self.aliases.get((ref.symbol, ref.alias))
        return self.classes.defined.get(ref.symbol)


def _is_reference(found: Occurrence, *, imports: OrderedSet[int]) -> bool:
    return not (
        found.is_definition
        or found.is_import
        or found.start.line in imports
        or (found.symbol.startswith(LOCAL) and not found.names_module)
    )


def _references(
    doc: Document, *, container: Container
) -> OrderedSequence[Occurrence]:
    imports = FrozenOrderedSet(container.snapshot.imports)
    return FrozenList(
        found
        for found in doc.occurrences
        if _is_reference(found, imports=imports)
    )


def _direct(doc: Document, *, container: Container) -> Iterator[Use]:
    names = _spelled(container.snapshot)
    for found in _references(doc, container=container):
        alias = (
            names.get(Span(start=found.start, end=found.end))
            if found.names_module
            else None
        )
        if found.names_module and alias is None:
            continue
        yield _use(
            container,
            at=found.start,
            query=Reference(symbol=found.symbol, alias=alias),
        )


def _spelled(snap: Snapshot) -> OrderedMapping[Span, str]:
    return FrozenOrderedDict(
        (named.name, named.text) for named in snap.module_names
    )


def _dotted(names: Iterable[str]) -> str | None:
    parts = FrozenList(names)
    if not all(name.isidentifier() for name in parts):
        return None
    return ".".join(parts)


def qualified_class(symbol: str) -> str | None:
    match symbol.split(" ", SYMBOL_FIELDS):
        case [scheme, _, _, _, descriptor] if scheme == PYTHON_SCHEME:
            module, _, classes = descriptor.rpartition("/")
            if not classes.endswith(CLASS_SUFFIX):
                return None
            return _dotted((
                *module.strip("`").split("."),
                *classes.removesuffix(CLASS_SUFFIX).split(CLASS_SUFFIX),
            ))
        case _:
            return None


def module_name(symbol: str) -> str | None:
    match symbol.split(" ", SYMBOL_FIELDS):
        case [scheme, _, _, _, descriptor] if (
            scheme == PYTHON_SCHEME and descriptor.endswith(MODULE_SUFFIX)
        ):
            return _dotted(
                descriptor.removesuffix(MODULE_SUFFIX).strip("`").split(".")
            )
        case _:
            return None


def _reached(
    seen: OrderedSet[str],
    current: str,
    *,
    following: Callable[[str], Iterable[str]],
) -> FrozenOrderedSet[str]:
    return reduce(
        partial(_reached, following=following),
        () if current in seen else following(current),
        seen | FrozenOrderedSet((current,)),
    )


@final
@record
class Classes:
    defined: FrozenOrderedDict[str, Target]
    bases: FrozenOrderedDict[str, FrozenOrderedSet[str]]

    def lineage(self, cls: str) -> FrozenOrderedSet[str]:
        def bases(key: str) -> Iterable[str]:
            return self.bases.get(key, ())

        return reduce(
            partial(_reached, following=bases),
            (cls,),
            FrozenOrderedSet[str](),
        )

    def member(self, cls: str, *, descriptors: OrderedSequence[str]) -> Search:
        lineage = self.lineage(cls)
        keys = FrozenList(
            f"{ancestor}{descriptor}"
            for descriptor in descriptors
            for ancestor in lineage
        )
        target = next(
            (
                found
                for key in keys
                if (found := self.defined.get(key)) is not None
            ),
            None,
        )
        return Search(
            reads=FrozenOrderedSet(chain(lineage, keys)),
            targets=FrozenList((target,) if target is not None else ()),
        )

    def names(self) -> Iterator[str]:
        return (
            key for key in self.defined if self.constructed(key) is not None
        )

    def constructed(self, symbol: str) -> str | None:
        target = self.defined.get(symbol)
        if target is None or target.category is not SymbolKind.CLASS:
            return None
        return symbol


def scoped(found: Occurrence, *, path: str) -> str:
    if found.symbol.startswith(LOCAL):
        return f"{found.symbol} {path}"
    return found.symbol


class OccurrenceRole(Enum):
    DEFINITION = auto()
    REFERENCE = auto()


def _spans(doc: Document, *, role: OccurrenceRole) -> OrderedMapping[Span, str]:
    return FrozenOrderedDict(
        (
            Span(start=found.start, end=found.end),
            scoped(found, path=doc.relative_path),
        )
        for found in doc.occurrences
        if found.is_definition == (role is OccurrenceRole.DEFINITION)
    )


@final
@record
class Names:
    defined: FrozenOrderedDict[Span, str]
    referenced: FrozenOrderedDict[Span, str]

    def symbol_at(self, span: Span) -> str:
        return self.referenced.get(span, "")

    def named(self, span: Span) -> str:
        return self.referenced.get(span, self.defined.get(span, ""))


def names_of(doc: Document) -> Names:
    return Names(
        defined=FrozenOrderedDict.of(
            _spans(doc, role=OccurrenceRole.DEFINITION)
        ),
        referenced=FrozenOrderedDict.of(
            _spans(doc, role=OccurrenceRole.REFERENCE)
        ),
    )


class Part(StrEnum):
    DECLARED = auto()
    ELEMENT = auto()
    VALUE = auto()


@final
@record
class Of:
    part: Part
    of: Ref


type Ref = str | Of


@final
@record
class Resolved:
    members: FrozenList[Ref]
    elements: FrozenList[Resolved]
    values: FrozenList[Resolved]

    def part(self, part: Part) -> FrozenList[Resolved]:
        match part:
            case Part.ELEMENT:
                return self.elements
            case Part.VALUE:
                return self.values
            case Part.DECLARED:
                return FrozenList((self,))
            case _:
                assert_never(part)


UNDECLARED: Final = Resolved(
    members=FrozenList(), elements=FrozenList(), values=FrozenList()
)


def of_refs(*refs: Ref) -> Resolved:
    return Resolved(
        members=FrozenList(refs), elements=FrozenList(), values=FrozenList()
    )


@final
@stateful
class Walk:
    order: FrozenList[Resolved]
    seen: OrderedSet[Ref]


def _standing(ref: Ref, *, types: Types, seen: OrderedSet[Ref]) -> Walk:
    match ref:
        case str():
            return Walk(order=FrozenList((types.standing_for(ref),)), seen=seen)
        case Of(part=Part.DECLARED, of=str() as symbol):
            return Walk(
                order=FrozenList((types.declared.get(symbol, UNDECLARED),)),
                seen=seen,
            )
        case Of(part=Part.DECLARED):
            return Walk(order=FrozenList(), seen=seen)
        case Of(part=part, of=of):
            reached = _reach(of_refs(of), types=types, seen=seen)
            return Walk(
                order=FrozenList(
                    found for each in reached.order for found in each.part(part)
                ),
                seen=reached.seen,
            )
        case _:
            assert_never(ref)


def _expanded(walk: Walk, member: Ref, *, types: Types) -> Walk:
    if member in walk.seen:
        return walk
    standing = _standing(
        member, types=types, seen=walk.seen | FrozenOrderedSet((member,))
    )
    return Walk(order=standing.order + walk.order, seen=standing.seen)


def _visited(walk: Walk, child: Resolved, *, types: Types) -> Walk:
    reached = _reach(child, types=types, seen=walk.seen)
    return Walk(order=walk.order + reached.order, seen=reached.seen)


def _reach(start: Resolved, *, types: Types, seen: OrderedSet[Ref]) -> Walk:
    expanded = reduce(
        partial(_expanded, types=types),
        reversed(start.members),
        Walk(order=FrozenList(), seen=seen),
    )
    return reduce(
        partial(_visited, types=types),
        expanded.order,
        Walk(order=FrozenList((start,)), seen=expanded.seen),
    )


def _origin(ref: Ref) -> str:
    return ref if isinstance(ref, str) else _origin(ref.of)


@final
@record
class Receivers:
    names: FrozenOrderedSet[str]
    reads: FrozenOrderedSet[str]


@final
@record
class Types:
    declared: FrozenOrderedDict[str, Resolved]
    aliases: FrozenOrderedDict[str, Resolved]
    returns: FrozenOrderedDict[str, Resolved]

    def standing_for(self, key: str) -> Resolved:
        return self.aliases.get(key, self.returns.get(key, UNDECLARED))

    def classes(self, start: Resolved, *, classes: Classes) -> Receivers:
        walk = _reach(start, types=self, seen=FrozenOrderedSet())
        return Receivers(
            names=FrozenOrderedSet(
                cls
                for each in walk.order
                for member in each.members
                if isinstance(member, str)
                and (cls := classes.constructed(member)) is not None
            ),
            reads=FrozenOrderedSet(map(_origin, walk.seen)),
        )

    def classes_of(self, symbol: str, *, classes: Classes) -> Receivers:
        return self.classes(
            of_refs(Of(part=Part.DECLARED, of=symbol)), classes=classes
        )


def type_key(
    ref: TypeRef, *, names: Names, classes: OrderedSet[str]
) -> str | None:
    symbol = names.named(ref.name)
    if symbol in classes:
        return symbol
    return module_member(symbol, ref=ref)


def module_member(symbol: str, *, ref: TypeRef) -> str | None:
    module = module_name(symbol)
    return f"{module}.{ref.text}" if module is not None else None


def _type_keys(
    types: OrderedSequence[TypeRef], *, names: Names, classes: OrderedSet[str]
) -> OrderedSequence[str]:
    return FrozenList(
        key
        for ref in types
        if (key := type_key(ref, names=names, classes=classes)) is not None
    )


def _form(form: TypeRef, *, names: Names) -> str | None:
    return qualified_class(names.named(form.name))


def _holds_its_parameter(alias: TypeAlias, *, names: Names) -> bool:
    match alias.parameters:
        case [first, *_]:
            return any(
                _form(elements.form, names=names) in ITERABLE_FORMS
                and FrozenList(
                    ref.text
                    for argument in elements.arguments
                    for ref in argument.members
                )
                == FrozenList((first,))
                for elements in alias.aliased.elements
            )
        case _:
            return False


def holders(
    dispatches: OrderedSequence[tuple[Dispatch, Names]],
    *,
    classes: OrderedSet[str],
) -> OrderedSet[str]:
    return FrozenOrderedSet(
        key
        for each, names in dispatches
        for alias in each.aliases
        if _holds_its_parameter(alias, names=names)
        and (key := type_key(alias.alias, names=names, classes=classes))
        is not None
    )


def typed_ref(typed: Typed, *, names: Names) -> Ref | None:
    match typed:
        case Named(name=name):
            symbol = names.symbol_at(name)
            return Of(part=Part.DECLARED, of=symbol) if symbol else None
        case Construction(callee=callee):
            return names.symbol_at(callee) or None
        case Element(iterable=iterable):
            found = typed_ref(iterable, names=names)
            return (
                Of(part=Part.ELEMENT, of=found) if found is not None else None
            )
        case Lookup(mapping=mapping):
            found = typed_ref(mapping, names=names)
            return Of(part=Part.VALUE, of=found) if found is not None else None
        case _:
            assert_never(typed)


@final
@record
class Resolver:
    names: Names
    classes: FrozenOrderedSet[str]
    holding: FrozenOrderedSet[str]

    def _holds(self, elements: Elements) -> bool:
        return _form(elements.form, names=self.names) in ITERABLE_FORMS or (
            type_key(elements.form, names=self.names, classes=self.classes)
            in self.holding
        )

    def _element(self, elements: Elements) -> FrozenList[Resolved]:
        match elements.arguments:
            case [first, *_] if self._holds(elements):
                return FrozenList((self.resolved(first),))
            case _:
                return FrozenList()

    def _value(self, elements: Elements) -> FrozenList[Resolved]:
        match elements.arguments:
            case [_, second, *_] if (
                _form(elements.form, names=self.names) in MAPPING_FORMS
            ):
                return FrozenList((self.resolved(second),))
            case _:
                return FrozenList()

    def resolved(self, declared: DeclaredType) -> Resolved:
        return Resolved(
            members=FrozenList(
                chain(
                    _type_keys(
                        declared.members, names=self.names, classes=self.classes
                    ),
                    (
                        ref
                        for source in declared.sources
                        if (ref := typed_ref(source, names=self.names))
                        is not None
                    ),
                )
            ),
            elements=FrozenList(
                found
                for elements in declared.elements
                for found in self._element(elements)
            ),
            values=FrozenList(
                found
                for elements in declared.elements
                for found in self._value(elements)
            ),
        )


@final
@record
class Declarations:
    declared: FrozenOrderedDict[str, Resolved] = FrozenOrderedDict()
    iterated: FrozenOrderedDict[str, Resolved] = FrozenOrderedDict()
    aliases: FrozenOrderedDict[str, Resolved] = FrozenOrderedDict()
    returns: FrozenOrderedDict[str, Resolved] = FrozenOrderedDict()


def declarations_of(each: Dispatch, *, resolver: Resolver) -> Declarations:
    names = resolver.names
    return Declarations(
        declared=FrozenOrderedDict(
            (symbol, resolver.resolved(declared.declared))
            for declared in each.declared
            if (symbol := names.defined.get(declared.name)) is not None
        ),
        iterated=FrozenOrderedDict(
            (variable, of_refs(ref))
            for iteration in each.iterations
            if (variable := names.defined.get(iteration.variable)) is not None
            and (ref := typed_ref(iteration.element, names=names)) is not None
        ),
        aliases=FrozenOrderedDict(
            (key, resolver.resolved(alias.aliased))
            for alias in each.aliases
            if not alias.parameters
            and (
                key := type_key(
                    alias.alias, names=names, classes=resolver.classes
                )
            )
            is not None
        ),
        returns=FrozenOrderedDict(
            (symbol, resolver.resolved(returned.declared))
            for returned in each.returns
            if (symbol := names.defined.get(returned.name)) is not None
        ),
    )


def combined_types(documents: OrderedSequence[Declarations]) -> Types:
    return Types(
        declared=FrozenOrderedDict(
            chain(
                (pair for each in documents for pair in each.declared.items()),
                (pair for each in documents for pair in each.iterated.items()),
            )
        ),
        aliases=FrozenOrderedDict(
            pair for each in documents for pair in each.aliases.items()
        ),
        returns=FrozenOrderedDict(
            pair for each in documents for pair in each.returns.items()
        ),
    )


def declared_types(
    dispatches: OrderedSequence[tuple[Dispatch, Names]], *, classes: Classes
) -> Types:
    names_of_classes = FrozenOrderedSet(classes.names())
    holding = FrozenOrderedSet(holders(dispatches, classes=names_of_classes))
    return combined_types(
        FrozenList(
            declarations_of(
                each,
                resolver=Resolver(
                    names=names, classes=names_of_classes, holding=holding
                ),
            )
            for each, names in dispatches
        )
    )


@final
@record
class Construct:
    callee: str


@final
@record
class Render:
    receiver: Ref
    rendering: Rendering


@final
@record
class Attribute:
    member: str
    receiver: str


type Query = Reference | Construct | Render | Attribute


@final
@record
class Use:
    owners: FrozenList[SymbolId]
    site: Site
    query: Query

    def edges(self, targets: OrderedSequence[Target]) -> Iterator[Edge]:
        return (
            Edge(
                src=owner,
                dst=target.id,
                kind=target.reference
                if isinstance(self.query, Reference)
                else target.kind,
                path=owner.path,
                site=self.site,
            )
            for target in targets
            for owner in self.owners
        )


def _use(container: Container, *, at: Position, query: Query) -> Use:
    return Use(
        owners=FrozenList(container.owners(at)),
        site=container.site(at),
        query=query,
    )


def implicit_query(
    call: ImplicitCall, *, names: Names
) -> Construct | Render | None:
    match call:
        case Construction(callee=callee):
            return Construct(callee=names.symbol_at(callee))
        case Conversion(receiver=receiver, rendering=rendering):
            ref = typed_ref(receiver, names=names)
            return (
                Render(receiver=ref, rendering=rendering)
                if ref is not None
                else None
            )
        case _:
            assert_never(call)


def _typed(container: Container, *, names: Names) -> Iterator[Use]:
    for call in container.snapshot.implicit:
        if query := implicit_query(call, names=names):
            yield _use(container, at=call.at, query=query)
    for access in container.snapshot.dispatch.accesses:
        yield _use(
            container,
            at=access.member.start,
            query=Attribute(
                member=names.symbol_at(access.member),
                receiver=names.symbol_at(access.receiver),
            ),
        )


@final
@record
class Search:
    reads: FrozenOrderedSet[str]
    targets: FrozenList[Target]

    @classmethod
    def combined(
        cls, reads: OrderedSet[str], *, searches: Iterable[Search]
    ) -> Search:
        found = FrozenList(searches)
        return cls(
            reads=FrozenOrderedSet(
                chain(reads, (key for search in found for key in search.reads))
            ),
            targets=FrozenList(
                target for search in found for target in search.targets
            ),
        )


def implemented(
    query: Construct | Render, *, types: Types, classes: Classes
) -> Search:
    match query:
        case Construct(callee=callee):
            cls = classes.constructed(callee)
            return Search.combined(
                FrozenOrderedSet((callee,)),
                searches=(
                    classes.member(
                        cls, descriptors=FrozenList((dunder.descriptor,))
                    )
                    for dunder in CONSTRUCTION_DUNDERS
                    if cls is not None
                ),
            )
        case Render(receiver=receiver, rendering=rendering):
            receivers = types.classes(of_refs(receiver), classes=classes)
            descriptors = FrozenList(
                dunder.descriptor for dunder in rendering.lookup
            )
            return Search.combined(
                receivers.reads,
                searches=(
                    classes.member(name, descriptors=descriptors)
                    for name in receivers.names
                ),
            )
        case _:
            assert_never(query)


def dispatched(
    member: str, *, receivers: Receivers, classes: Classes
) -> Search:
    owner, _, descriptor = member.rpartition(CLASS_SUFFIX)
    if not owner or not descriptor:
        return Search(reads=FrozenOrderedSet(), targets=FrozenList())
    name = descriptor.removesuffix(METHOD_SUFFIX).removesuffix(FIELD_SUFFIX)
    spellings = FrozenList((
        descriptor,
        f"{name}{FIELD_SUFFIX}",
        f"{name}{METHOD_SUFFIX}",
    ))
    return Search.combined(
        receivers.reads,
        searches=(
            classes.member(cls, descriptors=spellings)
            for cls in receivers.names
        ),
    )


@final
@record
class Scope:
    symbols: Referable
    types: Types

    def lookup(self, query: Query) -> Search:
        classes = self.symbols.classes
        match query:
            case Reference():
                target = self.symbols.target(query)
                return Search(
                    reads=FrozenOrderedSet((query.symbol,)),
                    targets=FrozenList((target,) if target is not None else ()),
                )
            case Construct() | Render():
                return implemented(query, types=self.types, classes=classes)
            case Attribute(member=member, receiver=receiver):
                return dispatched(
                    member,
                    receivers=self.types.classes_of(receiver, classes=classes),
                    classes=classes,
                )
            case _:
                assert_never(query)


@final
@record
class Queries:
    direct: FrozenList[Use]
    typed: FrozenList[Use]


def queries(doc: Document, *, container: Container, names: Names) -> Queries:
    return Queries(
        direct=FrozenList(_direct(doc, container=container)),
        typed=FrozenList(_typed(container, names=names)),
    )


def _kept(edge: Edge) -> bool:
    return edge.src != edge.dst and not edge.src.encloses(edge.dst)


def resolved_edges(edges: Iterable[Edge]) -> Iterator[Edge]:
    found = FrozenOrderedSet(edge for edge in edges if _kept(edge))
    return (
        edge
        for edge in found
        if edge.site is Site.SIGNATURE
        or replace(edge, site=Site.SIGNATURE) not in found
    )


@final
@record
class IndexContents:
    edges: FrozenList[Edge]
    meta: IndexMeta


NO_CONTENTS: Final = IndexContents(
    edges=FrozenList(),
    meta=IndexMeta(commit=None, files=FrozenList(), commands=FrozenList()),
)


@final
@record
class _DocumentUses:
    dispatch: Dispatch
    names: Names
    queries: Queries


def _uses(doc: Document, *, container: Container) -> _DocumentUses:
    names = names_of(doc)
    return _DocumentUses(
        dispatch=container.snapshot.dispatch,
        names=names,
        queries=queries(doc, container=container, names=names),
    )


def scip_edges(
    documents: OrderedSequence[Document], *, meta: IndexMeta
) -> FrozenList[Edge]:
    snapshots = meta.snapshots()
    inputs = FrozenList(
        (
            doc.aligned(snap := snapshots.get(doc.relative_path)),
            container_for(snap),
        )
        for doc in documents
    )
    symbols = Referable.of(
        FrozenList(
            bindings(doc, container=container) for doc, container in inputs
        )
    )
    found = FrozenList(
        _uses(doc, container=container)
        for doc, container in inputs
        if container is not None
    )
    scope = Scope(
        symbols=symbols,
        types=declared_types(
            FrozenList((each.dispatch, each.names) for each in found),
            classes=symbols.classes,
        ),
    )
    uses = chain(
        (use for each in found for use in each.queries.direct),
        (use for each in found for use in each.queries.typed),
    )
    return FrozenList(
        resolved_edges(
            chain(
                symbols.implementations,
                (
                    edge
                    for use in uses
                    for edge in use.edges(scope.lookup(use.query).targets)
                ),
            )
        )
    )
