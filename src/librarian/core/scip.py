import re
from bisect import bisect_right
from enum import Enum, StrEnum, auto
from functools import partial, reduce
from itertools import chain
from operator import attrgetter
from typing import Final, NewType, assert_never, final, override
lazy from collections.abc import (
    Callable,
    Iterable,
    Iterator,
)

from std.codec import Protobuf
from std.codec.protobuf import Field, fields
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
    OrderedSet,
)
from std.consumers import related
from std.record import amend, record, stateful, to
from std.result import Err, Ok, Result, Steps, collected, do
from std.schema import Malformed

from librarian.core import scip_schema
from librarian.core.columns import (
    Columns,
    PositionEncoding,
    byte_position,
    columns,
)
from librarian.core.digests import Digest, blob_id, content_digest
from librarian.core.edges import Edge, EdgeKind, Evidence, Site, kind_for_target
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
    implicit_facts,
)
from librarian.core.languages import Grammar, parser_for, spec_for
from librarian.core.names import macro_sites
from librarian.core.symbols import (
    Alias,
    Declaration,
    DeclarationIndex,
    Position,
    Span,
    SymbolId,
    SymbolKind,
    TopLevel,
    body_of,
    body_spans,
    declarations,
    import_lines,
    kind_of,
    parsed_source,
    signature_of,
    whole_file,
)
from librarian.core.tree import InvalidPath, RepoPath, parse_path
lazy from librarian.core.symbols import ParsedSource, Symbol

DEFINITION: Final = 0x1
IMPORT_ROLE: Final = 0x2
DOCUMENT: Final = Protobuf(scip_schema.Document)
DOCUMENT_PATH: Final = Protobuf(scip_schema.DocumentPath)
INDEX_DOCUMENTS: Final = 2
LENGTH_DELIMITED: Final = 2
SEVERITY_ERROR: Final = 1
LOCAL: Final = "local "
MODULE_SUFFIXES: Final = ("/", "/__init__:")

RUST_TRAIT_IMPL: Final = re.compile(
    r"impl#\[[^\]]*\]\[([^\]]+)\]([^/#\[\]().]+)\(\)\.$"
)
METHOD: Final = re.compile(r"(?:^|[/ ])([^/# ]+)#([^/#().]+)\(\)\.$")
PYTHON_SCHEME: Final = "scip-python"
RUST_PREFIX: Final = "rust-analyzer cargo "
CRATE_ROOT: Final = " crate/"
SYMBOL_FIELDS: Final = 4
CLASS_SUFFIX: Final = "#"
MODULE_SUFFIX: Final = "/"
FIELD_SUFFIX: Final = "."
METHOD_SUFFIX: Final = "()."
ITERABLE_FORMS: Final = FrozenOrderedSet(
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
)
MAPPING_FORMS: Final = FrozenOrderedSet(
    "builtins.dict",
    "typing.Mapping",
    "typing.MutableMapping",
    "std.collections.FrozenOrderedDict",
    "std.collections.OrderedMapping",
)


type Decoded[T] = Result[T, Malformed]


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
    enclosure: Span | None = None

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

    @property
    def declares_crate(self) -> bool:
        return (
            self.is_definition
            and self.symbol.startswith(RUST_PREFIX)
            and self.symbol.endswith(CRATE_ROOT)
        )

    def definition_body(self) -> Span | None:
        span = self.enclosure
        if (
            span is not None
            and span.start.line > 0
            and span.start.column >= 0
            and span.end.column >= 0
            and span.start <= self.start < self.end <= span.end
        ):
            return span
        return None


def _aligned_enclosure(
    span: Span | None,
    *,
    lines: Columns,
    encoding: PositionEncoding,
) -> Span | None:
    if span is None:
        return None
    start = byte_position(span.start, lines=lines, encoding=encoding)
    end = byte_position(span.end, lines=lines, encoding=encoding)
    match start, end:
        case Position(), Position():
            if start is span.start and end is span.end:
                return span
            return Span(start=start, end=end)
        case _:
            return Span(start=span.start, end=span.start)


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
            return amend(
                self,
                to(
                    Document,
                    occurrences=FrozenList(),
                    implementations=FrozenList(),
                ),
            )
        if not lines:
            return self

        def aligned(found: Occurrence) -> Occurrence | None:
            start = byte_position(
                found.start, lines=lines, encoding=self.encoding
            )
            end = byte_position(found.end, lines=lines, encoding=self.encoding)
            enclosure = _aligned_enclosure(
                found.enclosure, lines=lines, encoding=self.encoding
            )
            if (
                start is found.start
                and end is found.end
                and enclosure is found.enclosure
            ):
                return found
            return (
                amend(
                    found,
                    to(Occurrence, start=start, end=end, enclosure=enclosure),
                )
                if start is not None and end is not None
                else None
            )

        matching = filter(None, map(aligned, self.occurrences))
        occurrences = FrozenList.of(matching)
        return amend(
            self,
            to(
                Document,
                occurrences=occurrences,
                encoding=PositionEncoding.UTF8,
            ),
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
    macro_sites: FrozenList[Position]
    implicit: FrozenList[ImplicitCall]
    dispatch: Dispatch
    bodies: FrozenList[Span]
    columns: Columns | None


@final
@record
class IndexContext:
    digest: Digest
    parser: Digest | None
    scripts: FrozenList[str]
    isolated: FrozenOrderedSet[str]


@final
@record
class IndexOutput:
    size: int
    complete: Digest | None


@final
@record
class PythonIndexInput:
    interface: Digest
    bindings: Digest | None


@final
@record
class IndexRevision:
    context: IndexContext
    sources: FrozenOrderedDict[str, Digest]
    python: FrozenOrderedDict[str, PythonIndexInput]
    settings: FrozenOrderedDict[str, Digest]
    outputs: FrozenList[IndexOutput]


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
    resolution: Digest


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
        return FrozenOrderedDict.of_pairs(
            (str(snap.path), snap) for snap in self.files
        )

    def with_files[V: IndexFile](
        self,
        files: OrderedSequence[V],
    ) -> IndexMeta[V]:
        return IndexMeta(
            commit=self.commit,
            files=FrozenList.of(files),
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

    @property
    def named_definition(self) -> bool:
        return (
            self.owner is Ownership.EXACT
            and self.category is not SymbolKind.TOPLEVEL
            and not self.id.rust_macro
        )


@final
@record
class Container:
    path: RepoPath
    declared: DeclarationIndex
    sharing: FrozenOrderedDict[Span, FrozenOrderedSet[SymbolId]]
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

    def owners(self, at: Position) -> FrozenList[SymbolId]:
        match self.declared.innermost(at):
            case None:
                return FrozenList(self.toplevel.id)
            case owner:
                return FrozenList.of(self.sharing.get(owner.span, ()))


def _starts(span: Span) -> Position:
    return span.start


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


def _range(found: scip_schema.Occurrence) -> Span:
    if found.HasField("multi_line_range"):
        multi = found.multi_line_range
        return Span(
            start=Position(
                line=multi.start_line + 1, column=multi.start_character
            ),
            end=Position(line=multi.end_line + 1, column=multi.end_character),
        )
    if found.HasField("single_line_range"):
        single = found.single_line_range
        line = single.line + 1
        return Span(
            start=Position(line=line, column=single.start_character),
            end=Position(line=line, column=single.end_character),
        )
    return _span(FrozenList.of(found.range))


def _occurrence(found: scip_schema.Occurrence) -> Occurrence:
    span = _range(found)
    enclosure = (
        _span(FrozenList.of(found.enclosing_range))
        if found.enclosing_range and found.symbol.startswith(RUST_PREFIX)
        else None
    )
    return Occurrence(
        symbol=found.symbol,
        roles=found.symbol_roles,
        start=span.start,
        end=span.end,
        enclosure=enclosure,
        diagnostic=Diagnostic.ERROR
        if any(item.severity == SEVERITY_ERROR for item in found.diagnostics)
        else Diagnostic.NO_ERROR,
    )


def _implementations(found: scip_schema.Document) -> Iterator[Implementation]:
    return (
        Implementation(implementer=info.symbol, implemented=link.symbol)
        for info in found.symbols
        for link in info.relationships
        if link.is_implementation and link.HasField("symbol")
    )


def document(buf: bytes) -> Decoded[Document]:
    parsed = DOCUMENT.parse(buf)
    match parsed:
        case Err():
            return Err(parsed.error)
        case _:
            pass
    found = parsed.value
    if found.position_encoding not in PositionEncoding:
        return Err(
            Malformed(
                message=f"Unknown SCIP position encoding {found.position_encoding}"
            )
        )
    occurrences = FrozenList.of(map(_occurrence, found.occurrences))
    implementations = FrozenList.of(_implementations(found))
    return Ok(
        Document(
            relative_path=ScipPath(found.relative_path),
            encoding=PositionEncoding(found.position_encoding),
            occurrences=occurrences,
            implementations=implementations,
        )
    )


def _index_fields(data: bytes) -> Decoded[FrozenList[Field]]:
    found = fields(data)
    match found:
        case Ok() if any(
            item.number == INDEX_DOCUMENTS and item.wire != LENGTH_DELIMITED
            for item in found.value
        ):
            return Err(Malformed(message="Invalid SCIP document field"))
        case _:
            pass
    return found


@do
def document_blobs(data: bytes) -> Steps[FrozenList[bytes], Malformed]:
    items = yield from _index_fields(data)
    return FrozenList.of(
        data[item.payload : item.end]
        for item in items
        if item.number == INDEX_DOCUMENTS
    )


@final
@record
class EncodedDocument:
    encoded: bytes
    path: ScipPath
    payload: bytes


type IndexField = EncodedDocument | bytes


def _index_field(item: Field, *, data: bytes) -> Decoded[IndexField]:
    encoded = data[item.start : item.end]
    if item.number != INDEX_DOCUMENTS:
        return Ok(encoded)
    payload = data[item.payload : item.end]
    parsed = DOCUMENT_PATH.parse(payload)
    match parsed:
        case Err():
            return Err(parsed.error)
        case _:
            pass
    if not parsed.value.relative_path:
        return Err(Malformed(message="Missing SCIP document path"))
    return Ok(
        EncodedDocument(
            encoded=encoded,
            path=ScipPath(parsed.value.relative_path),
            payload=payload,
        )
    )


@do
def index_fields(data: bytes) -> Steps[FrozenList[IndexField], Malformed]:
    items = yield from _index_fields(data)
    fields = yield from collected(
        _index_field(item, data=data) for item in items
    )
    return fields


@final
@record
class DecodedDocument:
    digest: Digest
    document: Document


@do
def decoded_document(blob: bytes) -> Steps[DecodedDocument, Malformed]:
    decoded = yield from document(blob)
    return DecodedDocument(digest=content_digest(blob), document=decoded)


@do
def decoded_documents(
    data: bytes,
) -> Steps[FrozenList[DecodedDocument], Malformed]:
    blobs = yield from document_blobs(data)
    documents = yield from collected(map(decoded_document, blobs))
    return documents


@do
def decode_index(data: bytes) -> Steps[FrozenList[Document], Malformed]:
    decoded = yield from decoded_documents(data)
    return FrozenList.of(item.document for item in decoded)


def _snapshot(
    path: RepoPath,
    *,
    source: bytes,
    parsed: ParsedSource | None,
) -> Snapshot:
    facts = implicit_facts(parsed)
    symbols = (
        FrozenList.of(parsed.symbols.values())
        if parsed is not None
        else FrozenList(whole_file(path, source=source))
    )
    return Snapshot(
        path=path,
        hash=blob_id(source),
        symbols=symbols,
        imports=FrozenList.of(import_lines(parsed)),
        module_names=facts.module_names,
        macro_sites=macro_sites(parsed),
        implicit=facts.calls,
        dispatch=facts.dispatch,
        bodies=FrozenList.of(body_spans(parsed)),
        columns=columns(source),
    )


@final
@stateful
class ScannedSource:
    snapshot: Snapshot
    parsed: ParsedSource | None

    @classmethod
    def of(cls, path: RepoPath, *, data: bytes) -> ScannedSource:
        parsed = parsed_source(path, source=data, parsers=parser_for)
        return cls(
            snapshot=_snapshot(path, source=data, parsed=parsed),
            parsed=parsed,
        )


def source_paths(
    sources: OrderedMapping[str, bytes],
) -> Iterator[tuple[RepoPath, bytes]]:
    for name, data in sources.items():
        match parse_path(name):
            case InvalidPath():
                continue
            case path:
                yield path, data


def indexable(documents: OrderedSequence[Document]) -> OrderedSequence[str]:
    return FrozenList.of(
        doc.relative_path
        for doc in documents
        if spec_for(doc.relative_path) is not None
    )


def syntax_errors(
    documents: OrderedSequence[Document],
) -> OrderedSequence[RepoPath]:
    return FrozenList.of(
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
        files=FrozenList.of(
            ScannedSource.of(path, data=data).snapshot
            for path, data in source_paths(sources)
        ),
        commands=FrozenList.of(commands),
        data=content_digest(data) if data is not None else None,
    )


def unchanged(
    meta: IndexManifest,
    *,
    commands: OrderedSequence[str],
    sources: OrderedMapping[str, bytes],
) -> bool:
    return meta.commands == FrozenList.of(
        commands
    ) and FrozenOrderedDict.of_pairs(
        (path, snap.hash) for path, snap in meta.snapshots().items()
    ) == FrozenOrderedDict.of_pairs(
        (text, blob_id(source))
        for text, source in sources.items()
        if isinstance(parse_path(text), RepoPath)
    )


def symbol_hashes(
    symbols: OrderedSequence[Symbol],
) -> OrderedSequence[SymbolHashes]:
    return FrozenList.of(
        SymbolHashes(
            id=symbol.id, signature=signature_of(symbol), body=body_of(symbol)
        )
        for symbol in symbols
    )


def indexed_hashes(meta: IndexMeta) -> OrderedSequence[SymbolHashes]:
    items = FrozenList.of(
        chain.from_iterable(snap.symbols for snap in meta.files)
    )
    return symbol_hashes(items)


def indexed_grammars(meta: IndexInfo) -> OrderedSet[Grammar]:
    return FrozenOrderedSet.of(
        spec.grammar
        for snap in meta.files
        if (spec := spec_for(str(snap.path))) is not None
    )


def links_by_name(path: RepoPath, *, indexed: OrderedSet[Grammar]) -> bool:
    spec = spec_for(str(path))
    return spec is not None and (
        spec.grammar is Grammar.RUST or spec.grammar not in indexed
    )


def container_for(snapshot: Snapshot | None) -> Container | None:
    if snapshot is None or spec_for(str(snapshot.path)) is None:
        return None
    return _container(snapshot)


def _container(snap: Snapshot) -> Container | None:
    match _toplevel(snap.symbols):
        case TopLevel() as toplevel:
            symbols = declarations(snap.symbols)
            named = FrozenOrderedDict.of_pairs(
                (symbol.name_at, symbol) for symbol in symbols
            )
            return Container(
                path=snap.path,
                declared=DeclarationIndex.of(symbols, toplevel=toplevel.id),
                sharing=FrozenOrderedDict.of(
                    ((symbol.span, symbol.id) for symbol in symbols) ^ related()
                ),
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
    matching = filter(None, map(_as_toplevel, symbols))
    return next(matching, None)


def _definition_target(container: Container, *, found: Occurrence) -> Target:
    if found.start == found.end:
        return Target.of(container.toplevel, owner=Ownership.EXACT)
    named = container.named.get(found.start)
    if named is not None:
        return Target.of(named, owner=Ownership.EXACT)
    owner = container.declared.innermost(found.start)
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
    defined: FrozenList[tuple[str, Target]] = FrozenList()
    crates: FrozenOrderedSet[str] = FrozenOrderedSet()
    aliases: FrozenList[ModuleAlias] = FrozenList()
    implementations: FrozenList[Implementation] = FrozenList()

    def structural(
        self,
        shared: OrderedSet[str],
    ) -> Iterator[tuple[str, Target]]:
        for key, target in self.defined:
            if (
                key in shared
                or target.category is SymbolKind.CLASS
                or METHOD.search(key)
                or RUST_TRAIT_IMPL.search(key)
            ):
                yield key, target


def bindings(doc: Document, *, container: Container | None) -> Bindings:
    return Bindings(
        defined=FrozenList.of(
            (found.symbol, _definition_target(container, found=found))
            for found in doc.occurrences
            if container is not None and _is_named_definition(found)
        ),
        crates=FrozenOrderedSet.of(
            found.symbol for found in doc.occurrences if found.declares_crate
        ),
        aliases=FrozenList.of(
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
    methods = (
        FrozenList.of(
            (match.groups(), symbol)
            for symbol in symbols
            if (match := METHOD.search(symbol)) is not None
        )
        ^ related()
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
    return FrozenList.of(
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
class Enclosed:
    targets: FrozenList[Target]


MISSING_ENCLOSURE: Final = Enclosed(targets=FrozenList())


def _candidates(values: OrderedSet[Target]) -> FrozenList[Target]:
    if len(values) <= 1:
        return FrozenList.of(values)
    by_id = attrgetter("id")
    return FrozenList.of(sorted(values, key=by_id))


def _names_self_by_impl_block(symbol: str) -> bool:
    return (
        symbol.endswith("]")
        and symbol.startswith(RUST_PREFIX)
        and "impl#[" in symbol
    )


def _rust_crate(symbol: str) -> str | None:
    if not symbol.startswith(RUST_PREFIX):
        return None
    match symbol.split(" ", SYMBOL_FIELDS):
        case [_, _, package, version, _]:
            return f"{RUST_PREFIX}{package} {version}{CRATE_ROOT}"
        case _:
            return None


@final
@record
class Referable:
    classes: Classes
    aliases: FrozenOrderedDict[tuple[str, str], Target]
    implementations: FrozenList[Edge]
    competing: FrozenOrderedDict[str, FrozenList[Target]]
    crates: FrozenOrderedSet[str]

    @classmethod
    def of(cls, documents: OrderedSequence[Bindings]) -> Referable:
        selected = FrozenOrderedDict.of_pairs(
            pair for doc in documents for pair in doc.defined
        )
        ambiguous = (
            FrozenOrderedSet.of(
                key
                for doc in documents
                for key, target in doc.defined
                if key.startswith(RUST_PREFIX) and target != selected.get(key)
            )
            if sum(len(doc.defined) for doc in documents) != len(selected)
            else FrozenOrderedSet[str]()
        )
        alternatives = (
            (key, target)
            for doc in documents
            if ambiguous
            for key, target in doc.defined
            if key in ambiguous
        ) ^ related()
        defined = (
            FrozenOrderedDict.of_pairs(
                (key, target)
                for key, target in selected.items()
                if key not in ambiguous
            )
            if ambiguous
            else selected
        )
        competing = FrozenOrderedDict.of_pairs(
            (key, _candidates(values)) for key, values in alternatives.items()
        )
        relationships = FrozenList.of(
            pair for doc in documents for pair in doc.implementations
        )
        bases = FrozenOrderedDict.of(
            ((pair.implementer, pair.implemented) for pair in relationships)
            ^ related()
        )
        input_rust_implementations = rust_implementations(
            FrozenList.of(defined)
        )
        combined_relationships = chain(
            relationships, input_rust_implementations
        )
        implementations = FrozenList.of(
            _implementation_edges(
                combined_relationships,
                defined=defined,
            )
        )
        return cls(
            competing=competing,
            crates=FrozenOrderedSet.of(
                crate for doc in documents for crate in doc.crates
            ),
            classes=Classes(
                defined=defined,
                bases=bases,
            ),
            aliases=FrozenOrderedDict.of_pairs(
                ((alias.symbol, alias.target.id.name), alias.target)
                for doc in documents
                for alias in doc.aliases
            ),
            implementations=implementations,
        )

    def lookup(self, ref: Reference) -> Search:
        reads = FrozenOrderedSet(ref.symbol)
        if ref.alias is not None:
            target = self.aliases.get((ref.symbol, ref.alias))
        elif candidates := self.competing.get(ref.symbol):
            return Search(
                reads=reads, targets=candidates, evidence=Evidence.NAME
            )
        else:
            target = self.classes.defined.get(ref.symbol)
        if target is not None:
            return Search(reads=reads, targets=FrozenList(target))
        crate = _rust_crate(ref.symbol)
        if (
            crate is None
            or ref.alias is not None
            or _names_self_by_impl_block(ref.symbol)
        ):
            return Search(reads=reads, targets=FrozenList())
        return Search(
            reads=FrozenOrderedSet(ref.symbol, crate),
            targets=FrozenList(),
            evidence=Evidence.NAME if crate in self.crates else Evidence.SCIP,
        )


def _is_reference(found: Occurrence, *, imports: OrderedSet[int]) -> bool:
    return not (
        found.is_definition
        or found.is_import
        or found.start.line in imports
        or (found.symbol.startswith(LOCAL) and not found.names_module)
    )


def _references(
    doc: Document,
    *,
    container: Container,
) -> OrderedSequence[Occurrence]:
    imports = FrozenOrderedSet.of(container.snapshot.imports)
    macros = FrozenOrderedSet.of(container.snapshot.macro_sites)
    return FrozenList.of(
        found
        for found in doc.occurrences
        if _is_reference(found, imports=imports)
        and not (found.start in macros and found.symbol.endswith(METHOD_SUFFIX))
    )


def _enclosed(
    doc: Document,
    *,
    container: Container,
) -> OrderedMapping[tuple[str, Span], Enclosed]:
    spec = spec_for(doc.relative_path)
    if spec is None or spec.grammar is not Grammar.RUST:
        return FrozenOrderedDict()
    grouped = (
        ((found.symbol, span), _definition_target(container, found=found))
        for found in doc.occurrences
        if _is_named_definition(found)
        and (span := found.definition_body()) is not None
    ) ^ related()
    return FrozenOrderedDict.of_pairs(
        (key, Enclosed(targets=_candidates(values)))
        for key, values in grouped.items()
    )


def _reference(
    found: Occurrence,
    *,
    names: OrderedMapping[Span, str],
    local: OrderedMapping[tuple[str, Span], Enclosed],
) -> Reference | Enclosed | None:
    if found.names_module:
        alias = names.get(Span(start=found.start, end=found.end))
        return (
            Reference(symbol=found.symbol, alias=alias)
            if alias is not None
            else None
        )
    if found.enclosure is not None:
        matched = local.get((found.symbol, found.enclosure))
        if matched is None and _names_self_by_impl_block(found.symbol):
            return None
        return matched or MISSING_ENCLOSURE
    return Reference(symbol=found.symbol, alias=None)


def _direct(doc: Document, *, container: Container) -> Iterator[Use]:
    names = _spelled(container.snapshot)
    local = _enclosed(doc, container=container)
    for found in _references(doc, container=container):
        query = _reference(found, names=names, local=local)
        if query is not None:
            yield _use(container, at=found.start, query=query)


def _spelled(snap: Snapshot) -> OrderedMapping[Span, str]:
    return FrozenOrderedDict.of_pairs(
        (named.name, named.text) for named in snap.module_names
    )


def _dotted(names: Iterable[str]) -> str | None:
    parts = FrozenList.of(names)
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
        seen | FrozenOrderedSet(current),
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
        keys = FrozenList.of(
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
            reads=FrozenOrderedSet.of(chain(lineage, keys)),
            targets=FrozenList.of((target,) if target is not None else ()),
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


def scoped(found: Occurrence, *, file_name: str) -> str:
    if found.symbol.startswith(LOCAL):
        return f"{found.symbol} {file_name}"
    return found.symbol


class OccurrenceRole(Enum):
    DEFINITION = auto()
    REFERENCE = auto()


def _spans(doc: Document, *, role: OccurrenceRole) -> OrderedMapping[Span, str]:
    return FrozenOrderedDict.of_pairs(
        (
            Span(start=found.start, end=found.end),
            scoped(found, file_name=doc.relative_path),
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
                return FrozenList(self)
            case _:
                assert_never(part)


UNDECLARED: Final = Resolved(
    members=FrozenList(), elements=FrozenList(), values=FrozenList()
)


def of_refs(*refs: Ref) -> Resolved:
    return Resolved(
        members=FrozenList.of(refs), elements=FrozenList(), values=FrozenList()
    )


@final
@stateful
class Walk:
    order: FrozenList[Resolved]
    seen: OrderedSet[Ref]


def _standing(ref: Ref, *, types: Types, seen: OrderedSet[Ref]) -> Walk:
    match ref:
        case str():
            return Walk(order=FrozenList(types.standing_for(ref)), seen=seen)
        case Of(part=Part.DECLARED, of=str() as symbol):
            return Walk(
                order=FrozenList(types.declared.get(symbol, UNDECLARED)),
                seen=seen,
            )
        case Of(part=Part.DECLARED):
            return Walk(order=FrozenList(), seen=seen)
        case Of(part=part, of=of):
            reached = _reach(of_refs(of), types=types, seen=seen)
            return Walk(
                order=FrozenList.of(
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
        member, types=types, seen=walk.seen | FrozenOrderedSet(member)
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
        Walk(order=FrozenList(start), seen=expanded.seen),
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
            names=FrozenOrderedSet.of(
                cls
                for each in walk.order
                for member in each.members
                if isinstance(member, str)
                and (cls := classes.constructed(member)) is not None
            ),
            reads=FrozenOrderedSet.of(map(_origin, walk.seen)),
        )

    def classes_of(self, symbol: str, *, classes: Classes) -> Receivers:
        return self.classes(
            of_refs(Of(part=Part.DECLARED, of=symbol)), classes=classes
        )


def type_key(
    ref: TypeRef,
    *,
    names: Names,
    classes: OrderedSet[str],
) -> str | None:
    symbol = names.named(ref.name)
    if symbol in classes:
        return symbol
    return module_member(symbol, ref=ref)


def module_member(symbol: str, *, ref: TypeRef) -> str | None:
    module = module_name(symbol)
    return f"{module}.{ref.text}" if module is not None else None


def _type_keys(
    types: OrderedSequence[TypeRef],
    *,
    names: Names,
    classes: OrderedSet[str],
) -> OrderedSequence[str]:
    return FrozenList.of(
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
                and FrozenList.of(
                    ref.text
                    for argument in elements.arguments
                    for ref in argument.members
                )
                == FrozenList(first)
                for elements in alias.aliased.elements
            )
        case _:
            return False


def holders(
    dispatches: OrderedSequence[tuple[Dispatch, Names]],
    *,
    classes: OrderedSet[str],
) -> OrderedSet[str]:
    return FrozenOrderedSet.of(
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
                return FrozenList(self.resolved(first))
            case _:
                return FrozenList()

    def _value(self, elements: Elements) -> FrozenList[Resolved]:
        match elements.arguments:
            case [_, second, *_] if (
                _form(elements.form, names=self.names) in MAPPING_FORMS
            ):
                return FrozenList(self.resolved(second))
            case _:
                return FrozenList()

    def resolved(self, declared: DeclaredType) -> Resolved:
        members = _type_keys(
            declared.members, names=self.names, classes=self.classes
        )
        return Resolved(
            members=FrozenList.of(
                chain(
                    members,
                    (
                        ref
                        for source in declared.sources
                        if (ref := typed_ref(source, names=self.names))
                        is not None
                    ),
                )
            ),
            elements=FrozenList.of(
                found
                for elements in declared.elements
                for found in self._element(elements)
            ),
            values=FrozenList.of(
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
        declared=FrozenOrderedDict.of_pairs(
            (symbol, resolver.resolved(declared.declared))
            for declared in each.declared
            if (symbol := names.defined.get(declared.name)) is not None
        ),
        iterated=FrozenOrderedDict.of_pairs(
            (variable, of_refs(ref))
            for iteration in each.iterations
            if (variable := names.defined.get(iteration.variable)) is not None
            and (ref := typed_ref(iteration.element, names=names)) is not None
        ),
        aliases=FrozenOrderedDict.of_pairs(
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
        returns=FrozenOrderedDict.of_pairs(
            (symbol, resolver.resolved(returned.declared))
            for returned in each.returns
            if (symbol := names.defined.get(returned.name)) is not None
        ),
    )


def combined_types(documents: OrderedSequence[Declarations]) -> Types:
    return Types(
        declared=FrozenOrderedDict.of_pairs(
            chain(
                (pair for each in documents for pair in each.declared.items()),
                (pair for each in documents for pair in each.iterated.items()),
            )
        ),
        aliases=FrozenOrderedDict.of_pairs(
            pair for each in documents for pair in each.aliases.items()
        ),
        returns=FrozenOrderedDict.of_pairs(
            pair for each in documents for pair in each.returns.items()
        ),
    )


def declared_types(
    dispatches: OrderedSequence[tuple[Dispatch, Names]],
    *,
    classes: Classes,
) -> Types:
    names_of_classes = FrozenOrderedSet.of(classes.names())
    holding = FrozenOrderedSet.of(holders(dispatches, classes=names_of_classes))
    return combined_types(
        FrozenList.of(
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


type Query = Reference | Enclosed | Construct | Render | Attribute


@final
@record
class Use:
    owners: FrozenList[SymbolId]
    site: Site
    query: Query

    def edges(self, targets: OrderedSequence[Target]) -> Iterator[Edge]:
        direct = isinstance(self.query, Reference | Enclosed)
        ambiguous = direct and len(targets) > 1
        return (
            Edge(
                src=owner,
                dst=target.id,
                kind=target.reference if direct else target.kind,
                evidence=Evidence.NAME if ambiguous else Evidence.SCIP,
                path=owner.path,
                site=self.site,
            )
            for target in targets
            for owner in self.owners
        )


def _use(container: Container, *, at: Position, query: Query) -> Use:
    return Use(
        owners=container.owners(at),
        site=container.site(at),
        query=query,
    )


def implicit_query(
    call: ImplicitCall,
    *,
    names: Names,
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
    evidence: Evidence = Evidence.SCIP

    @classmethod
    def combined(
        cls,
        reads: OrderedSet[str],
        *,
        searches: Iterable[Search],
    ) -> Search:
        found = FrozenList.of(searches)
        new_reads = FrozenOrderedSet.of(
            chain(reads, (key for search in found for key in search.reads))
        )
        return cls(
            reads=new_reads,
            targets=FrozenList.of(
                target for search in found for target in search.targets
            ),
        )


def implemented(
    query: Construct | Render,
    *,
    types: Types,
    classes: Classes,
) -> Search:
    match query:
        case Construct(callee=callee):
            cls = classes.constructed(callee)
            return Search.combined(
                FrozenOrderedSet(callee),
                searches=(
                    classes.member(
                        cls, descriptors=FrozenList(dunder.descriptor)
                    )
                    for dunder in CONSTRUCTION_DUNDERS
                    if cls is not None
                ),
            )
        case Render(receiver=receiver, rendering=rendering):
            receivers = types.classes(of_refs(receiver), classes=classes)
            descriptors = FrozenList.of(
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
    member: str,
    *,
    receivers: Receivers,
    classes: Classes,
) -> Search:
    owner, _, descriptor = member.rpartition(CLASS_SUFFIX)
    if not owner or not descriptor:
        return Search(reads=FrozenOrderedSet(), targets=FrozenList())
    name = descriptor.removesuffix(METHOD_SUFFIX).removesuffix(FIELD_SUFFIX)
    spellings = FrozenList(
        descriptor, f"{name}{FIELD_SUFFIX}", f"{name}{METHOD_SUFFIX}"
    )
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
                return self.symbols.lookup(query)
            case Enclosed(targets=targets):
                return Search(
                    reads=FrozenOrderedSet(),
                    targets=targets,
                    evidence=Evidence.SCIP
                    if len(targets) == 1
                    else Evidence.NAME,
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
        direct=FrozenList.of(_direct(doc, container=container)),
        typed=FrozenList.of(_typed(container, names=names)),
    )


def _kept(edge: Edge) -> bool:
    return edge.src != edge.dst and not edge.src.encloses(edge.dst)


def resolved_edges(edges: Iterable[Edge]) -> Iterator[Edge]:
    found = FrozenOrderedSet.of(edge for edge in edges if _kept(edge))
    return (
        edge
        for edge in found
        if edge.site is Site.SIGNATURE
        or amend(edge, to(Edge, site=Site.SIGNATURE)) not in found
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
    documents: OrderedSequence[Document],
    *,
    meta: IndexMeta,
) -> FrozenList[Edge]:
    snapshots = meta.snapshots()
    inputs = FrozenList.of(
        (
            doc.aligned(snap := snapshots.get(doc.relative_path)),
            container_for(snap),
        )
        for doc in documents
    )
    symbols = Referable.of(
        FrozenList.of(
            bindings(doc, container=container) for doc, container in inputs
        )
    )
    found = FrozenList.of(
        _uses(doc, container=container)
        for doc, container in inputs
        if container is not None
    )
    scope = Scope(
        symbols=symbols,
        types=declared_types(
            FrozenList.of((each.dispatch, each.names) for each in found),
            classes=symbols.classes,
        ),
    )
    uses = chain(
        (use for each in found for use in each.queries.direct),
        (use for each in found for use in each.queries.typed),
    )
    input_resolved_edges = resolved_edges(
        chain(
            symbols.implementations,
            (
                edge
                for use in uses
                for edge in use.edges(scope.lookup(use.query).targets)
            ),
        )
    )
    return FrozenList.of(input_resolved_edges)
