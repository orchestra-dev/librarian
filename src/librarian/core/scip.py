import re
from bisect import bisect_left, bisect_right
from dataclasses import replace
from enum import IntEnum, StrEnum, auto
from functools import partial, reduce
from itertools import accumulate, chain, takewhile
from typing import Final, assert_never, final, override
lazy from collections.abc import (
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSet,
)
from std.record import error, record
from std.result import Err, Ok, Result, collected

from librarian.core.digests import Digest, blob_id
from librarian.core.edges import Edge, EdgeKind, Site, kind_for_target
from librarian.core.grouping import group
from librarian.core.implicit import (
    CONSTRUCTION_DUNDERS,
    Construction,
    Conversion,
    DeclaredType,
    Dispatch,
    Dunder,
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
    Class,
    Declaration,
    Position,
    Span,
    SymbolId,
    TopLevel,
    body_of,
    body_spans,
    declarations,
    extract,
    import_lines,
    innermost,
    signature_of,
)
from librarian.core.tree import RepoPath, parse_path
lazy from librarian.core.symbols import Symbol

DEFINITION: Final = 0x1
IMPORT_ROLE: Final = 0x2
INDEX_DOCUMENTS: Final = 2
DOCUMENT_PATH: Final = 1
DOCUMENT_OCCURRENCES: Final = 2
DOCUMENT_SYMBOLS: Final = 3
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
))
MAPPING_FORMS: Final = FrozenOrderedSet((
    "builtins.dict",
    "typing.Mapping",
    "typing.MutableMapping",
    "std.collections.FrozenOrderedDict",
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


type DecodeError = TruncatedVarintError | UnsupportedWireError
type Decoded[T] = Result[T, DecodeError]
type Read[T] = Decoded[tuple[T, int]]


@final
@record
class Field:
    number: int
    value: int | bytes


@final
@record
class Occurrence:
    symbol: str
    roles: int
    start: Position
    end: Position
    reports_error: bool = False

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


@final
@record
class Document:
    relative_path: str
    occurrences: FrozenList[Occurrence]
    implementations: FrozenList[Implementation]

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


@final
@record
class IndexMeta:
    commit: str | None
    files: FrozenList[Snapshot]
    commands: FrozenList[str]
    syntax_errors: FrozenList[RepoPath] = FrozenList()

    def snapshots(self) -> FrozenOrderedDict[str, Snapshot]:
        return FrozenOrderedDict((str(snap.path), snap) for snap in self.files)


@final
@record
class SymbolHashes:
    id: SymbolId
    signature: Digest
    body: Digest


@final
@record
class Target:
    symbol: Declaration | TopLevel
    own: bool

    @property
    def id(self) -> SymbolId:
        return self.symbol.id

    @property
    def is_class(self) -> bool:
        match self.symbol:
            case Class():
                return True
            case _:
                return False


@final
@record
class Region:
    line: int
    declarations: FrozenList[Declaration]


def _line(region: Region) -> int:
    return region.line


@final
@record
class Container:
    path: RepoPath
    regions: FrozenList[Region]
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

    def declarations_at(self, at: Position) -> FrozenList[Declaration]:
        stop = bisect_right(self.regions, at.line, key=_line)
        match self.regions[stop - 1 : stop]:
            case [Region(declarations=found)]:
                return found
            case _:
                return FrozenList()

    def owners(self, at: Position) -> FrozenList[SymbolId]:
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


def _payload(buf: bytes, *, tagged: tuple[int, int]) -> Read[Field]:
    tag, start = tagged
    number = tag >> 3
    match tag & 7, _varint(buf, start=start):
        case Wire.VARINT, Ok((value, end)):
            return Ok((Field(number=number, value=value), end))
        case Wire.LENGTH, Ok((size, begin)):
            end = begin + size
            return Ok((Field(number=number, value=buf[begin:end]), end))
        case Wire.VARINT | Wire.LENGTH, Err(error):
            return Err(error)
        case wire, _ if (width := FIXED_WIDTHS.get(wire)) is not None:
            end = start + width
            return Ok((Field(number=number, value=buf[start:end]), end))
        case wire, _:
            return Err(UnsupportedWireError(wire=wire))


def _field(buf: bytes, *, start: int) -> Read[Field]:
    return _then(
        _varint(buf, start=start),
        step=lambda tagged: _payload(buf, tagged=tagged),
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
    reads = accumulate(
        range(size),
        lambda read, _: _after(read, reader=reader, size=size),
        initial=reader(0) if size else None,
    )
    return collected(
        _then(read, step=_item)
        for read in takewhile(lambda read: read is not None, reads)
        if read is not None
    )


def fields(buf: bytes) -> Decoded[FrozenList[Field]]:
    return _repeated(lambda start: _field(buf, start=start), size=len(buf))


def _int32(value: int) -> int:
    unsigned = value & 0xFFFFFFFF
    return unsigned - (1 << 32) if unsigned & 0x80000000 else unsigned


def _packed(buf: bytes) -> Decoded[FrozenList[int]]:
    return _then(
        _repeated(lambda start: _varint(buf, start=start), size=len(buf)),
        step=lambda values: Ok(FrozenList(map(_int32, values))),
    )


def _blobs(found: Sequence[Field], *, number: int) -> FrozenList[bytes]:
    return FrozenList(
        field.value
        for field in found
        if field.number == number and isinstance(field.value, bytes)
    )


def _ints(found: Sequence[Field], *, number: int) -> FrozenList[int]:
    return FrozenList(
        _int32(field.value)
        for field in found
        if field.number == number and isinstance(field.value, int)
    )


def _text(found: Sequence[Field], *, number: int) -> str:
    return next(reversed(_blobs(found, number=number)), b"").decode()


def _int(found: Sequence[Field], *, number: int) -> int:
    return next(reversed(_ints(found, number=number)), 0)


def _span(values: Sequence[int]) -> Span:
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


def _legacy_range(found: Sequence[Field]) -> Decoded[FrozenList[int]]:
    return _then(
        collected(
            _packed(blob) for blob in _blobs(found, number=OCCURRENCE_RANGE)
        ),
        step=lambda packed: Ok(
            FrozenList(
                chain(
                    chain.from_iterable(packed),
                    _ints(found, number=OCCURRENCE_RANGE),
                )
            )
        ),
    )


def _numbered(
    blob: bytes, *, numbers: Sequence[int]
) -> Decoded[FrozenList[int]]:
    return _then(
        fields(blob),
        step=lambda inner: Ok(
            FrozenList(_int(inner, number=number) for number in numbers)
        ),
    )


def _typed_range(found: Sequence[Field]) -> Decoded[FrozenList[int]] | None:
    single = next(reversed(_blobs(found, number=OCCURRENCE_SINGLE_LINE)), None)
    multi = next(reversed(_blobs(found, number=OCCURRENCE_MULTI_LINE)), None)
    if multi is not None:
        return _numbered(multi, numbers=(1, 2, 3, 4))
    if single is not None:
        return _numbered(single, numbers=(1, 2, 3))
    return None


def _severity(diagnostic: bytes) -> Decoded[int]:
    return _then(
        fields(diagnostic),
        step=lambda found: Ok(_int(found, number=DIAGNOSTIC_SEVERITY)),
    )


def _reports_error(found: Sequence[Field]) -> Decoded[bool]:
    return _then(
        collected(
            _severity(diagnostic)
            for diagnostic in _blobs(found, number=OCCURRENCE_DIAGNOSTICS)
        ),
        step=lambda severities: Ok(SEVERITY_ERROR in severities),
    )


def _occurrence(found: Sequence[Field]) -> Decoded[Occurrence]:
    return _then(
        _typed_range(found) or _legacy_range(found),
        step=lambda values: _then(
            _reports_error(found),
            step=lambda error: Ok(
                Occurrence(
                    symbol=_text(found, number=OCCURRENCE_SYMBOL),
                    roles=_int(found, number=OCCURRENCE_ROLES),
                    start=_span(values).start,
                    end=_span(values).end,
                    reports_error=error,
                )
            ),
        ),
    )


def occurrence(buf: bytes) -> Decoded[Occurrence]:
    return _then(fields(buf), step=_occurrence)


def _target(found: Sequence[Field]) -> str | None:
    target = _blobs(found, number=RELATIONSHIP_SYMBOL)
    if not _int(found, number=RELATIONSHIP_IS_IMPLEMENTATION) or not target:
        return None
    return _text(found, number=RELATIONSHIP_SYMBOL)


def _implemented(relationship: bytes) -> Decoded[str | None]:
    return _then(fields(relationship), step=lambda found: Ok(_target(found)))


def _implementations_in(
    found: Sequence[Field],
) -> Decoded[FrozenList[Implementation]]:
    implementer = _text(found, number=INFO_SYMBOL)
    return _then(
        collected(
            _implemented(relationship)
            for relationship in _blobs(found, number=INFO_RELATIONSHIPS)
        ),
        step=lambda targets: Ok(
            FrozenList(
                Implementation(implementer=implementer, implemented=target)
                for target in targets
                if target is not None
            )
        ),
    )


def _implementations(info: bytes) -> Decoded[FrozenList[Implementation]]:
    return _then(fields(info), step=_implementations_in)


def _document(found: Sequence[Field]) -> Decoded[Document]:
    return _then(
        collected(
            occurrence(blob)
            for blob in _blobs(found, number=DOCUMENT_OCCURRENCES)
        ),
        step=lambda occurrences: _then(
            collected(
                _implementations(info)
                for info in _blobs(found, number=DOCUMENT_SYMBOLS)
            ),
            step=lambda implementations: Ok(
                Document(
                    relative_path=_text(found, number=DOCUMENT_PATH),
                    occurrences=occurrences,
                    implementations=FrozenList(
                        chain.from_iterable(implementations)
                    ),
                )
            ),
        ),
    )


def document(buf: bytes) -> Decoded[Document]:
    return _then(fields(buf), step=_document)


def document_blobs(data: bytes) -> Decoded[FrozenList[bytes]]:
    return _then(
        fields(data),
        step=lambda found: Ok(_blobs(found, number=INDEX_DOCUMENTS)),
    )


def decode_index(data: bytes) -> Decoded[FrozenList[Document]]:
    return _then(
        document_blobs(data),
        step=lambda blobs: collected(document(blob) for blob in blobs),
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
        bodies=body_spans(path, source=source),
    )


def indexable(documents: Sequence[Document]) -> FrozenList[str]:
    return FrozenList(
        doc.relative_path
        for doc in documents
        if spec_for(doc.relative_path) is not None
    )


def syntax_errors(documents: Sequence[Document]) -> FrozenList[RepoPath]:
    return FrozenList(
        path
        for doc in documents
        if doc.reports_error
        and isinstance(path := parse_path(doc.relative_path), RepoPath)
    )


def index_meta(
    commit: str | None,
    *,
    commands: Sequence[str],
    sources: Mapping[str, bytes],
    errors: Sequence[RepoPath] = (),
) -> IndexMeta:
    return IndexMeta(
        commit=commit,
        files=FrozenList(
            snapshot(path, source=source)
            for text, source in sources.items()
            if isinstance(path := parse_path(text), RepoPath)
        ),
        commands=FrozenList(commands),
        syntax_errors=FrozenList(errors),
    )


def unchanged(
    meta: IndexMeta, *, commands: Sequence[str], sources: Mapping[str, bytes]
) -> bool:
    return meta.commands == FrozenList(commands) and FrozenOrderedDict(
        (path, snap.hash) for path, snap in meta.snapshots().items()
    ) == FrozenOrderedDict(
        (text, blob_id(source))
        for text, source in sources.items()
        if isinstance(parse_path(text), RepoPath)
    )


def symbol_hashes(symbols: Sequence[Symbol]) -> FrozenList[SymbolHashes]:
    return FrozenList(
        SymbolHashes(
            id=symbol.id, signature=signature_of(symbol), body=body_of(symbol)
        )
        for symbol in symbols
    )


def indexed_hashes(meta: IndexMeta) -> FrozenList[SymbolHashes]:
    return symbol_hashes(
        FrozenList(chain.from_iterable(snap.symbols for snap in meta.files))
    )


def indexed_grammars(meta: IndexMeta) -> FrozenOrderedSet[Grammar]:
    return FrozenOrderedSet(
        spec.grammar
        for snap in meta.files
        if (spec := spec_for(str(snap.path))) is not None
    )


def links_by_name(path: RepoPath, *, indexed: OrderedSet[Grammar]) -> bool:
    spec = spec_for(str(path))
    return spec is not None and spec.grammar not in indexed


def exact_symbols(
    symbols: Sequence[SymbolHashes], *, indexed: Sequence[SymbolHashes]
) -> FrozenList[SymbolId]:
    known = FrozenOrderedSet(indexed)
    return FrozenList(symbol.id for symbol in symbols if symbol in known)


def _containers(
    documents: Sequence[Document], *, snapshots: Mapping[str, Snapshot]
) -> FrozenOrderedDict[str, Container]:
    return FrozenOrderedDict(
        (doc.relative_path, container)
        for doc in documents
        if (snap := _indexed(doc.relative_path, snapshots=snapshots))
        is not None
        and (container := _container(snap)) is not None
    )


def _indexed(
    path: str, *, snapshots: Mapping[str, Snapshot]
) -> Snapshot | None:
    return snapshots.get(path) if spec_for(path) is not None else None


def _regions(symbols: Sequence[Declaration]) -> FrozenList[Region]:
    lines = sorted(
        FrozenOrderedSet(
            line
            for symbol in symbols
            for line in (symbol.span.start.line, symbol.span.end.line + 1)
        )
    )
    covering = group(
        FrozenList(
            (line, (index, symbol))
            for index, symbol in enumerate(symbols)
            for line in lines[
                bisect_left(lines, symbol.span.start.line) : bisect_right(
                    lines, symbol.span.end.line
                )
            ]
        )
    )
    return FrozenList(
        Region(
            line=line,
            declarations=FrozenList(
                symbol for _, symbol in covering.get(line, ())
            ),
        )
        for line in lines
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
                regions=_regions(symbols),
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


def _toplevel(symbols: Sequence[Symbol]) -> TopLevel | None:
    return next(filter(None, map(_as_toplevel, symbols)), None)


def _definition_target(container: Container, *, found: Occurrence) -> Target:
    if found.start == found.end:
        return Target(symbol=container.toplevel, own=True)
    named = container.named.get(found.start)
    if named is not None:
        return Target(symbol=named, own=True)
    owner = innermost(
        container.declarations_at(found.start), position=found.start
    )
    return Target(symbol=owner or container.toplevel, own=False)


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


def _aliases(
    documents: Sequence[Document], *, containers: Mapping[str, Container]
) -> FrozenOrderedDict[tuple[str, str], Target]:
    return FrozenOrderedDict(
        ((found.symbol, alias.id.name), Target(symbol=alias, own=True))
        for doc in documents
        if (container := containers.get(doc.relative_path)) is not None
        for found in doc.occurrences
        if (alias := _alias_at(container, found=found)) is not None
    )


def _defined(
    documents: Sequence[Document], *, containers: Mapping[str, Container]
) -> FrozenOrderedDict[str, Target]:
    return FrozenOrderedDict(
        (found.symbol, _definition_target(container, found=found))
        for doc in documents
        if (container := containers.get(doc.relative_path)) is not None
        for found in doc.occurrences
        if _is_named_definition(found)
    )


def _declared_implementations(
    documents: Sequence[Document], *, defined: Mapping[str, Target]
) -> FrozenList[tuple[Target, Target]]:
    return FrozenList(
        (implementer, implemented)
        for doc in documents
        for pair in doc.implementations
        if (implementer := defined.get(pair.implementer)) is not None
        and (implemented := defined.get(pair.implemented)) is not None
    )


def _rust_implementations(
    defined: Mapping[str, Target],
) -> FrozenList[tuple[Target, Target]]:
    methods = group(
        FrozenList(
            (match.groups(), symbol)
            for symbol in defined
            if (match := METHOD.search(symbol)) is not None
        )
    )
    return FrozenList(
        (implementer, implemented)
        for symbol, implementer in defined.items()
        if (match := RUST_TRAIT_IMPL.search(symbol)) is not None
        for target in methods.get(match.groups(), ())
        if (implemented := defined.get(target)) is not None
    )


def _implementation_edges(
    pairs: Sequence[tuple[Target, Target]],
) -> FrozenList[Edge]:
    return FrozenList(
        Edge(
            src=implementer.id,
            dst=implemented.id,
            kind=EdgeKind.IMPLEMENTS,
            path=implementer.id.path,
        )
        for implementer, implemented in pairs
    )


def _reference_kind(target: Target) -> EdgeKind:
    if not target.own:
        return EdgeKind.MEMBER
    return kind_for_target(target.symbol)


@final
@record
class Referable:
    defined: FrozenOrderedDict[str, Target]
    aliases: FrozenOrderedDict[tuple[str, str], Target]

    def target(
        self, found: Occurrence, *, names: Mapping[Span, str]
    ) -> Target | None:
        if not found.names_module:
            return self.defined.get(found.symbol)
        match names.get(Span(start=found.start, end=found.end)):
            case None:
                return None
            case name:
                return self.aliases.get((found.symbol, name))


def _is_reference(found: Occurrence, *, imports: OrderedSet[int]) -> bool:
    return not (
        found.is_definition or found.is_import or found.start.line in imports
    )


def _references(
    doc: Document, *, container: Container
) -> FrozenList[Occurrence]:
    imports = FrozenOrderedSet(container.snapshot.imports)
    return FrozenList(
        found
        for found in doc.occurrences
        if _is_reference(found, imports=imports)
    )


def _reference_edges(
    documents: Sequence[Document],
    *,
    containers: Mapping[str, Container],
    referable: Referable,
) -> FrozenList[Edge]:
    return FrozenList(
        chain.from_iterable(
            _document_reference_edges(
                doc, container=container, referable=referable
            )
            for doc in documents
            if (container := containers.get(doc.relative_path)) is not None
        )
    )


def _document_reference_edges(
    doc: Document, *, container: Container, referable: Referable
) -> FrozenList[Edge]:
    names = _spelled(container.snapshot)
    return FrozenList(
        Edge(
            src=owner,
            dst=target.id,
            kind=_reference_kind(target),
            path=container.path,
            site=container.site(found.start),
        )
        for found in _references(doc, container=container)
        if (target := referable.target(found, names=names)) is not None
        for owner in container.owners(found.start)
    )


def _spelled(snap: Snapshot) -> FrozenOrderedDict[Span, str]:
    return FrozenOrderedDict(
        (named.name, named.text) for named in snap.module_names
    )


def _dotted(names: Sequence[str]) -> str | None:
    if not all(name.isidentifier() for name in names):
        return None
    return ".".join(names)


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
        return reduce(
            partial(_reached, following=lambda key: self.bases.get(key, ())),
            (cls,),
            FrozenOrderedSet[str](),
        )

    def member(self, cls: str, *, descriptor: str) -> Target | None:
        return next(
            (
                target
                for ancestor in self.lineage(cls)
                if (target := self.defined.get(f"{ancestor}{descriptor}"))
                is not None
            ),
            None,
        )

    def implementation(self, cls: str, *, dunder: Dunder) -> Target | None:
        return self.member(cls, descriptor=dunder.descriptor)

    def rendering(self, cls: str, *, rendering: Rendering) -> Target | None:
        return next(
            (
                target
                for dunder in rendering.lookup
                if (target := self.implementation(cls, dunder=dunder))
                is not None
            ),
            None,
        )

    def constructed(self, symbol: str) -> str | None:
        target = self.defined.get(symbol)
        if target is None or not target.is_class:
            return None
        return symbol


def _classes(
    documents: Sequence[Document], *, defined: Mapping[str, Target]
) -> Classes:
    return Classes(
        defined=FrozenOrderedDict.of(defined),
        bases=group(
            FrozenList(
                (pair.implementer, pair.implemented)
                for doc in documents
                for pair in doc.implementations
            )
        ),
    )


def _scoped(found: Occurrence, *, path: str) -> str:
    if found.symbol.startswith(LOCAL):
        return f"{found.symbol} {path}"
    return found.symbol


def _spans(doc: Document, *, definitions: bool) -> FrozenOrderedDict[Span, str]:
    return FrozenOrderedDict(
        (
            Span(start=found.start, end=found.end),
            _scoped(found, path=doc.relative_path),
        )
        for found in doc.occurrences
        if found.is_definition is definitions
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
        defined=_spans(doc, definitions=True),
        referenced=_spans(doc, definitions=False),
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
@record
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


@final
@record
class Types:
    declared: FrozenOrderedDict[str, Resolved]
    aliases: FrozenOrderedDict[str, Resolved]
    returns: FrozenOrderedDict[str, Resolved]

    def standing_for(self, key: str) -> Resolved:
        return self.aliases.get(key, self.returns.get(key, UNDECLARED))

    def classes(
        self, start: Resolved, *, classes: Classes
    ) -> FrozenOrderedSet[str]:
        return FrozenOrderedSet(
            cls
            for each in _reach(start, types=self, seen=FrozenOrderedSet()).order
            for member in each.members
            if isinstance(member, str)
            and (cls := classes.constructed(member)) is not None
        )

    def classes_of(
        self, symbol: str, *, classes: Classes
    ) -> FrozenOrderedSet[str]:
        return self.classes(
            of_refs(Of(part=Part.DECLARED, of=symbol)), classes=classes
        )


def type_key(ref: TypeRef, *, names: Names, classes: Classes) -> str | None:
    symbol = names.named(ref.name)
    cls = classes.constructed(symbol)
    if cls is not None:
        return cls
    module = module_name(symbol)
    return f"{module}.{ref.text}" if module is not None else None


def _type_keys(
    types: Sequence[TypeRef], *, names: Names, classes: Classes
) -> FrozenList[str]:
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
    dispatches: Sequence[tuple[Dispatch, Names]], *, classes: Classes
) -> FrozenOrderedSet[str]:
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
    classes: Classes
    holding: OrderedSet[str]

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


def declared_types(
    dispatches: Sequence[tuple[Dispatch, Names]], *, classes: Classes
) -> Types:
    holding = holders(dispatches, classes=classes)
    resolvers = FrozenList(
        (each, Resolver(names=names, classes=classes, holding=holding))
        for each, names in dispatches
    )
    declared: Iterator[tuple[str, Resolved]] = (
        (symbol, resolver.resolved(declared.declared))
        for each, resolver in resolvers
        for declared in each.declared
        if (symbol := resolver.names.defined.get(declared.name)) is not None
    )
    iterated: Iterator[tuple[str, Resolved]] = (
        (variable, of_refs(ref))
        for each, resolver in resolvers
        for iteration in each.iterations
        if (variable := resolver.names.defined.get(iteration.variable))
        is not None
        and (ref := typed_ref(iteration.element, names=resolver.names))
        is not None
    )
    aliases: Iterator[tuple[str, Resolved]] = (
        (key, resolver.resolved(alias.aliased))
        for each, resolver in resolvers
        for alias in each.aliases
        if not alias.parameters
        and (
            key := type_key(alias.alias, names=resolver.names, classes=classes)
        )
        is not None
    )
    returns: Iterator[tuple[str, Resolved]] = (
        (symbol, resolver.resolved(returned.declared))
        for each, resolver in resolvers
        for returned in each.returns
        if (symbol := resolver.names.defined.get(returned.name)) is not None
    )
    return Types(
        declared=FrozenOrderedDict(chain(declared, iterated)),
        aliases=FrozenOrderedDict(aliases),
        returns=FrozenOrderedDict(returns),
    )


def _constructed(
    found: Construction, *, names: Names, classes: Classes
) -> FrozenOrderedSet[str]:
    cls = classes.constructed(names.symbol_at(found.callee))
    return FrozenOrderedSet((cls,) if cls is not None else ())


def _receiver_classes(
    receiver: Typed, *, names: Names, types: Types, classes: Classes
) -> FrozenOrderedSet[str]:
    ref = typed_ref(receiver, names=names)
    if ref is None:
        return FrozenOrderedSet()
    return types.classes(of_refs(ref), classes=classes)


def implemented(
    call: ImplicitCall, *, names: Names, types: Types, classes: Classes
) -> FrozenList[Target]:
    match call:
        case Construction():
            return FrozenList(
                target
                for cls in _constructed(call, names=names, classes=classes)
                for dunder in CONSTRUCTION_DUNDERS
                if (target := classes.implementation(cls, dunder=dunder))
                is not None
            )
        case Conversion():
            return FrozenList(
                target
                for cls in _receiver_classes(
                    call.receiver, names=names, types=types, classes=classes
                )
                if (target := classes.rendering(cls, rendering=call.rendering))
                is not None
            )
        case _:
            assert_never(call)


def dispatched(
    member: str, *, receivers: OrderedSet[str], classes: Classes
) -> FrozenList[Target]:
    owner, _, descriptor = member.rpartition(CLASS_SUFFIX)
    if not owner or not descriptor:
        return FrozenList()
    return FrozenList(
        target
        for cls in receivers
        if (target := _accessed(cls, descriptor=descriptor, classes=classes))
        is not None
    )


def _accessed(cls: str, *, descriptor: str, classes: Classes) -> Target | None:
    name = descriptor.removesuffix(METHOD_SUFFIX).removesuffix(FIELD_SUFFIX)
    spellings = (descriptor, f"{name}{FIELD_SUFFIX}", f"{name}{METHOD_SUFFIX}")
    return next(
        (
            target
            for spelling in spellings
            if (target := classes.member(cls, descriptor=spelling)) is not None
        ),
        None,
    )


def _typed_edges(
    documents: Sequence[Document],
    *,
    containers: Mapping[str, Container],
    classes: Classes,
) -> FrozenList[Edge]:
    found = FrozenList(
        (container, names_of(doc))
        for doc in documents
        if (container := containers.get(doc.relative_path)) is not None
    )
    types = declared_types(
        FrozenList(
            (container.snapshot.dispatch, names) for container, names in found
        ),
        classes=classes,
    )
    return FrozenList(
        chain.from_iterable(
            _document_typed_edges(
                container, names=names, types=types, classes=classes
            )
            for container, names in found
        )
    )


def _document_typed_edges(
    container: Container, *, names: Names, types: Types, classes: Classes
) -> FrozenList[Edge]:
    implicit = (
        (call.at, target)
        for call in container.snapshot.implicit
        for target in implemented(
            call, names=names, types=types, classes=classes
        )
    )
    accesses = (
        (access.member.start, target)
        for access in container.snapshot.dispatch.accesses
        for target in dispatched(
            names.symbol_at(access.member),
            receivers=types.classes_of(
                names.symbol_at(access.receiver), classes=classes
            ),
            classes=classes,
        )
    )
    return FrozenList(
        Edge(
            src=owner,
            dst=target.id,
            kind=kind_for_target(target.symbol),
            path=container.path,
            site=container.site(at),
        )
        for at, target in chain(implicit, accesses)
        for owner in container.owners(at)
    )


def _kept(edge: Edge) -> bool:
    return edge.src != edge.dst and not edge.src.encloses(edge.dst)


def _signature_first(edges: Iterable[Edge]) -> FrozenList[Edge]:
    found = FrozenOrderedSet(edges)
    return FrozenList(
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


def scip_edges(
    documents: Sequence[Document], *, meta: IndexMeta
) -> FrozenList[Edge]:
    containers = _containers(documents, snapshots=meta.snapshots())
    defined = _defined(documents, containers=containers)
    classes = _classes(documents, defined=defined)
    referable = Referable(
        defined=defined, aliases=_aliases(documents, containers=containers)
    )
    edges = chain(
        _implementation_edges(
            _declared_implementations(documents, defined=defined)
        ),
        _implementation_edges(_rust_implementations(defined)),
        _reference_edges(documents, containers=containers, referable=referable),
        _typed_edges(documents, containers=containers, classes=classes),
    )
    return _signature_first(edge for edge in edges if _kept(edge))
