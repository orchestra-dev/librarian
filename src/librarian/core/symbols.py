from bisect import bisect_right
from enum import StrEnum, auto
from functools import lru_cache, total_ordering
from hashlib import sha256
from itertools import accumulate, chain, pairwise
from typing import Final, NewType, assert_never, final, override
lazy from collections.abc import Callable, Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.consumers import related
from std.record import amend, record, stateful, to
from std.result import Err, Ok, Result
from tree_sitter import Node
lazy from std.collections import OrderedSet

from librarian.core.digests import Digest
from librarian.core.languages import (
    PYTHON,
    RUST,
    LanguageSpec,
    Naming,
    Parsers,
    SyntaxSites,
    in_import,
    parser_for,
    preorder,
    spec_for,
    text,
)
from librarian.core.tree import (
    InvalidPath,
    Language,
    RepoPath,
    language_of,
    parse_path,
)

Name = NewType("Name", str)

RECENT_SYMBOLS: Final = 1 << 16
ID_SEPARATOR: Final = "::"
QUALIFIER: Final = "."
NO_NAME: Final = Name("")
NO_DIGEST: Final = Digest("")
BOUND_NAME: Final = "left"
BOUND_VALUE: Final = "right"
ANNOTATION: Final = "type"
LITERALS: Final = FrozenOrderedSet((
    "true",
    "false",
    "none",
    "ellipsis",
    "integer",
    "float",
))
SEQUENCES: Final = FrozenOrderedSet((
    "list",
    "tuple",
    "parenthesized_expression",
))
PATH_METHODS: Final = FrozenOrderedSet(("with_name", "with_suffix", "joinpath"))
NAME_WRAPPERS: Final = FrozenOrderedSet(("type", "generic_type"))
NAME_PATTERNS: Final = FrozenOrderedSet((
    "pattern_list",
    "tuple_pattern",
    "list_pattern",
    "list_splat_pattern",
))
WHOLE_MODULE_IMPORTS: Final = FrozenOrderedSet(("future_import_statement",))
WILDCARD_IMPORTS: Final = FrozenOrderedSet(("wildcard_import", "use_wildcard"))
RUST_TYPE_WRAPPERS: Final = FrozenOrderedSet((
    "generic_type",
    "scoped_type_identifier",
    "reference_type",
))


class SymbolKind(StrEnum):
    FUNCTION = auto()
    CLASS = auto()
    CONTRACT = auto()
    CONSTANT = auto()
    ALIAS = auto()
    TYPE_PARAMETER = auto()
    TOPLEVEL = auto()
    FILE = auto()


class IdFault(StrEnum):
    SEPARATOR = auto()
    NAME = auto()


@final
@total_ordering
@record
class QualName:
    parts: FrozenList[Name]

    def __lt__(self, other: QualName) -> bool:
        return self.parts < other.parts

    @override
    def __str__(self) -> str:
        return QUALIFIER.join(self.parts)

    @property
    def name(self) -> Name:
        return next(reversed(self.parts), NO_NAME)

    def child(self, name: Name) -> QualName:
        return QualName(parts=FrozenList((*self.parts, name)))

    def encloses(self, inner: QualName) -> bool:
        return (
            bool(self.parts)
            and inner.parts != self.parts
            and inner.parts[: len(self.parts)] == self.parts
        )


MODULE: Final = QualName(parts=FrozenList())
TOPLEVEL: Final = QualName(parts=FrozenList((Name("<toplevel>"),)))
WHOLE_FILE: Final = QualName(parts=FrozenList((Name("*"),)))


@final
@total_ordering
@record
class SymbolId:
    path: RepoPath
    qualname: QualName

    @classmethod
    def from_text(cls, text: str, /) -> Result[SymbolId, InvalidSymbolId]:
        match parse_symbol_id(text):
            case InvalidSymbolId() as failure:
                return Err(failure)
            case found:
                return Ok(found)

    def to_text(self) -> str:
        return str(self)

    def __lt__(self, other: SymbolId) -> bool:
        return (self.path, self.qualname) < (other.path, other.qualname)

    @override
    def __str__(self) -> str:
        return f"{self.path}{ID_SEPARATOR}{self.qualname}"

    @property
    def name(self) -> Name:
        return self.qualname.name

    @property
    def rust_macro(self) -> bool:
        return (
            self.name.endswith("!") and language_of(self.path) is Language.RUST
        )

    def encloses(self, inner: SymbolId) -> bool:
        return self.path == inner.path and self.qualname.encloses(
            inner.qualname
        )


@final
@record
class InvalidSymbolId:
    text: str
    fault: IdFault | InvalidPath

    @override
    def __str__(self) -> str:
        return f"{self.text!r} is not a symbol id ({self.fault})"


@final
@total_ordering
@record
class Position:
    line: int
    column: int

    def __lt__(self, other: Position) -> bool:
        return (self.line, self.column) < (other.line, other.column)


@final
@record
class Span:
    start: Position
    end: Position


@final
@record
class Function:
    id: SymbolId
    parent: SymbolId | None
    span: Span
    name_at: Position
    signature: Digest
    body: Digest


@final
@record
class Class:
    id: SymbolId
    parent: SymbolId | None
    span: Span
    name_at: Position
    signature: Digest
    body: Digest


@final
@record
class Contract:
    id: SymbolId
    parent: SymbolId | None
    span: Span
    name_at: Position
    signature: Digest


@final
@record
class Constant:
    id: SymbolId
    span: Span
    name_at: Position
    signature: Digest
    body: Digest


@final
@record
class Alias:
    id: SymbolId
    span: Span
    name_at: Position
    signature: Digest


@final
@record
class TopLevel:
    path: RepoPath
    span: Span
    body: Digest
    initializers: FrozenList[SymbolId] = FrozenList()

    @property
    def id(self) -> SymbolId:
        return SymbolId(path=self.path, qualname=TOPLEVEL)


@final
@record
class File:
    path: RepoPath
    content: Digest

    @property
    def id(self) -> SymbolId:
        return SymbolId(path=self.path, qualname=WHOLE_FILE)


type Declaration = Function | Class | Contract | Constant | Alias
type Symbol = Declaration | TopLevel | File


@final
@record
class Scope:
    path: RepoPath
    prefix: QualName
    parent: SymbolId | None

    def qualify(self, name: Name) -> QualName:
        return self.prefix.child(name)


type Build = Callable[[Declaring], FrozenList[Symbol]]


@final
@stateful
class DeclarationSyntax:
    name: Name
    child_prefix: Name
    build: Build
    node: Node
    body: Node | None
    name_node: Node | None


@final
@stateful
class Declaring:
    scope: Scope
    syntax: DeclarationSyntax
    id: SymbolId
    span: Span
    name_at: Position
    start: Node
    spec: LanguageSpec
    source: bytes


@final
@stateful
class Run:
    lead: FrozenList[Node]
    node: Node


@final
@record
class Found:
    symbols: FrozenList[Symbol]
    loose: FrozenList[bytes]
    initializers: FrozenList[SymbolId] = FrozenList()


def module_id(path: RepoPath) -> SymbolId:
    return SymbolId(path=path, qualname=MODULE)


def parse_qualname(text: str) -> QualName | IdFault:
    if not text:
        return MODULE
    parts = text.split(QUALIFIER)
    if not all(parts):
        return IdFault.NAME
    return QualName(parts=FrozenList(Name(part) for part in parts))


def _qualified(
    text: str,
    *,
    path: RepoPath,
    qualname: QualName | IdFault,
) -> SymbolId | InvalidSymbolId:
    match qualname:
        case QualName():
            return SymbolId(path=path, qualname=qualname)
        case _:
            return InvalidSymbolId(text=text, fault=qualname)


@lru_cache(maxsize=RECENT_SYMBOLS)
def parse_symbol_id(text: str) -> SymbolId | InvalidSymbolId:
    path, separator, qualname = text.partition(ID_SEPARATOR)
    if not separator:
        return InvalidSymbolId(text=text, fault=IdFault.SEPARATOR)
    match parse_path(path):
        case InvalidPath() as invalid:
            return InvalidSymbolId(text=text, fault=invalid)
        case found:
            return _qualified(
                text, path=found, qualname=parse_qualname(qualname)
            )


def _declared_kind(declaration: Declaration) -> SymbolKind:
    match declaration:
        case Function():
            return SymbolKind.FUNCTION
        case Class():
            return SymbolKind.CLASS
        case Contract():
            return SymbolKind.CONTRACT
        case Constant():
            return SymbolKind.CONSTANT
        case Alias():
            return SymbolKind.ALIAS
        case _:
            assert_never(declaration)


def kind_of(symbol: Symbol) -> SymbolKind:
    match symbol:
        case TopLevel():
            return SymbolKind.TOPLEVEL
        case File():
            return SymbolKind.FILE
        case _:
            return _declared_kind(symbol)


def signature_of(symbol: Symbol) -> Digest:
    match symbol:
        case (
            Function(signature=signature)
            | Class(signature=signature)
            | Contract(signature=signature)
            | Constant(signature=signature)
            | Alias(signature=signature)
        ):
            return signature
        case TopLevel() | File():
            return NO_DIGEST
        case _:
            assert_never(symbol)


def body_of(symbol: Symbol) -> Digest:
    match symbol:
        case (
            Function(body=body)
            | Class(body=body)
            | Constant(body=body)
            | TopLevel(body=body)
        ):
            return body
        case File(content=content):
            return content
        case Contract() | Alias():
            return NO_DIGEST
        case _:
            assert_never(symbol)


def scope_of(symbol: Symbol) -> SymbolId:
    match symbol:
        case (
            Function(parent=SymbolId() as parent)
            | Class(parent=SymbolId() as parent)
            | Contract(parent=SymbolId() as parent)
        ):
            return parent
        case _:
            return module_id(symbol.id.path)


def start_of(node: Node) -> Position:
    return Position(
        line=node.start_point.row + 1, column=node.start_point.column
    )


def end_of(node: Node) -> Position:
    return Position(line=node.end_point.row + 1, column=node.end_point.column)


def _hash(data: bytes) -> Digest:
    return Digest(sha256(data).hexdigest()[:16])


NO_CODE: Final = _hash(b"")


def _bytes(node: Node, *, source: bytes) -> bytes:
    return source[node.start_byte : node.end_byte]


def _tokens(
    node: Node,
    *,
    start: int,
    end: int,
    spec: LanguageSpec,
) -> Iterator[Node]:
    if node.end_byte <= start or node.start_byte >= end:
        return
    if node.type in spec.literal_types or not node.children:
        yield node
        return
    for child in node.children:
        yield from _tokens(child, start=start, end=end, spec=spec)


def _enclosing(node: Node, *, start: int) -> Node:
    match node.parent:
        case Node() as parent if node.start_byte > start:
            return _enclosing(parent, start=start)
        case _:
            return node


def _normalized(
    node: Node,
    *,
    start: int,
    end: int,
    spec: LanguageSpec,
    source: bytes,
) -> bytes:
    return b" ".join(
        source[max(token.start_byte, start) : min(token.end_byte, end)]
        for token in _tokens(
            _enclosing(node, start=start), start=start, end=end, spec=spec
        )
    )


def _joined(digests: Iterable[Digest]) -> Digest:
    return _hash("\n".join(digests).encode())


def _spanning(
    definitions: OrderedSequence[Symbol],
    *,
    last: Declaration,
) -> Span:
    return Span(
        start=next(
            (found.span.start for found in declarations(definitions)),
            last.span.start,
        ),
        end=last.span.end,
    )


def _folded(definitions: OrderedSequence[Symbol]) -> Symbol:
    *earlier, last = definitions
    if not earlier:
        return last
    items = FrozenList(map(signature_of, definitions))
    signature = _joined(items)
    selected_items = FrozenList(map(body_of, definitions))
    body = _joined(selected_items)
    changed: Symbol
    match last:
        case Function():
            changed = amend(
                last,
                to(
                    Function,
                    span=_spanning(definitions, last=last),
                    signature=signature,
                    body=body,
                ),
            )
        case Class():
            changed = amend(
                last,
                to(
                    Class,
                    span=_spanning(definitions, last=last),
                    signature=signature,
                    body=body,
                ),
            )
        case Constant():
            changed = amend(
                last,
                to(
                    Constant,
                    span=_spanning(definitions, last=last),
                    signature=signature,
                    body=body,
                ),
            )
        case Contract():
            changed = amend(
                last,
                to(
                    Contract,
                    span=_spanning(definitions, last=last),
                    signature=_joined((signature, body)),
                ),
            )
        case Alias():
            changed = amend(
                last,
                to(
                    Alias,
                    span=_spanning(definitions, last=last),
                    signature=_joined((signature, body)),
                ),
            )
        case TopLevel():
            changed = amend(last, to(TopLevel, body=body))
        case File():
            changed = amend(last, to(File, content=body))
        case _:
            assert_never(last)
    return changed


def keyed(symbols: Iterable[Symbol]) -> OrderedMapping[SymbolId, Symbol]:
    return FrozenOrderedDict(
        (sid, _folded(FrozenList(definitions)))
        for sid, definitions in (
            FrozenList((symbol.id, symbol) for symbol in symbols) ^ related()
        ).items()
    )


@final
@record
class _Boundary:
    at: Position
    ranks: FrozenOrderedSet[int]

    def crossed(self, change: _Boundary) -> _Boundary:
        return _Boundary(at=change.at, ranks=self.ranks ^ change.ranks)


@final
@record
class _Region:
    start: Position
    declaration: Declaration | None


def _starts(region: _Region) -> Position:
    return region.start


def _endpoints(span: Span) -> Iterator[Position]:
    if span.end < span.start:
        return
    yield span.start
    yield Position(line=span.end.line, column=span.end.column + 1)


def _boundaries(
    ranked: OrderedMapping[int, Declaration],
) -> Iterator[_Boundary]:
    changes = (
        (at, rank)
        for rank, symbol in ranked.items()
        for at in _endpoints(symbol.span)
    ) ^ related()
    yield from (
        _Boundary(at=at, ranks=ranks) for at, ranks in sorted(changes.items())
    )


@final
@record
class DeclarationIndex:
    toplevel: SymbolId
    regions: FrozenList[_Region]

    @classmethod
    def of(
        cls,
        declared: OrderedSequence[Declaration],
        *,
        toplevel: SymbolId,
    ) -> DeclarationIndex:
        by_size = sorted(declared, key=_size)
        ranked = FrozenOrderedDict(enumerate(by_size))
        boundaries = _boundaries(ranked)
        regions = FrozenList(
            _Region(
                start=boundary.at,
                declaration=ranked.get(min(boundary.ranks))
                if boundary.ranks
                else None,
            )
            for boundary in accumulate(boundaries, _Boundary.crossed)
        )
        return cls(toplevel=toplevel, regions=regions)

    def innermost(self, at: Position) -> Declaration | None:
        started = bisect_right(self.regions, at, key=_starts)
        match self.regions[started - 1 : started]:
            case [region]:
                return region.declaration
            case _:
                return None

    def owner(self, node: Node) -> SymbolId:
        found = self.innermost(start_of(node))
        return found.id if found is not None else self.toplevel


@final
@stateful
class ParsedSource:
    path: RepoPath
    spec: LanguageSpec
    root: Node
    sites: SyntaxSites
    symbols: FrozenOrderedDict[SymbolId, Symbol]
    owners: DeclarationIndex


def parsed_source(
    path: RepoPath,
    *,
    source: bytes,
    parsers: Parsers,
) -> ParsedSource | None:
    spec = spec_for(str(path))
    if spec is None:
        return None
    root = parsers(spec.grammar).parse(source).root_node
    found = _scope(
        Scope(path=path, prefix=MODULE, parent=None),
        children=FrozenList(root.children),
        spec=spec,
        source=source,
    )
    end = Position(line=source.count(b"\n") + 1, column=0)
    toplevel = TopLevel(
        path=path,
        span=Span(start=Position(line=1, column=0), end=end),
        body=_hash(b"\n".join(found.loose)),
        initializers=FrozenList(_initializers(found, root=root, spec=spec)),
    )
    symbols = keyed((*found.symbols, toplevel))
    items = FrozenList(symbols.values())
    owners = DeclarationIndex.of(declarations(items), toplevel=toplevel.id)
    sites = SyntaxSites.of(root, spec=spec)
    bound = _bound(
        symbols,
        binds=_bindings_of(
            root, sites=sites, symbols=symbols, owners=owners, spec=spec
        ),
    )
    return ParsedSource(
        path=path,
        spec=spec,
        root=root,
        sites=sites,
        symbols=FrozenOrderedDict.of(bound),
        owners=owners,
    )


def _imports(root: Node, *, spec: LanguageSpec) -> OrderedSequence[Node]:
    return FrozenList(
        child for child in root.children if child.type in spec.import_types
    )


def _binds_all(node: Node) -> bool:
    return node.type in WHOLE_MODULE_IMPORTS or any(
        each.type in WILDCARD_IMPORTS for each in preorder(node)
    )


def bound_name(name: Node) -> str:
    match name.type:
        case "aliased_import":
            return text(name.child_by_field_name("alias") or name)
        case _:
            head, _, _ = text(name).partition(".")
            return head


def _import_bindings(
    node: Node,
    *,
    spec: LanguageSpec,
) -> OrderedSequence[tuple[str, bytes]]:
    module = node.child_by_field_name("module_name")
    source = (module.text or b"") if module is not None else b""
    match node.children_by_field_name("name"):
        case []:
            return FrozenList(
                (text(each), node.text or b"")
                for each in preorder(node)
                if each.type in spec.identifier_types
            )
        case names:
            return FrozenList(
                (bound_name(name), b" ".join((source, name.text or b"")))
                for name in names
            )


def _imported_names(
    imports: OrderedSequence[Node],
    *,
    spec: LanguageSpec,
) -> OrderedMapping[str, FrozenOrderedSet[bytes]]:
    return (
        FrozenList(
            binding
            for node in imports
            for binding in _import_bindings(node, spec=spec)
        )
        ^ related()
    )


def _binds(
    used: OrderedSet[bytes],
    *,
    everywhere: OrderedSequence[bytes],
) -> Digest:
    return _hash(b"\n".join((*sorted(used), *everywhere)))


def _bindings_of(
    root: Node,
    *,
    sites: SyntaxSites,
    symbols: OrderedMapping[SymbolId, Symbol],
    owners: DeclarationIndex,
    spec: LanguageSpec,
) -> OrderedMapping[SymbolId, Digest]:
    imports = _imports(root, spec=spec)
    if not imports:
        return FrozenOrderedDict()
    names = _imported_names(imports, spec=spec)
    used = (
        FrozenList(
            (owners.owner(node), binding)
            for node in sites.identifiers
            if (matches := names.get(text(node)))
            and not in_import(node, imports=imports)
            for binding in matches
        )
        ^ related()
    )
    everywhere = FrozenList(
        node.text or b"" for node in imports if _binds_all(node)
    )
    return FrozenOrderedDict(
        (symbol_id, _binds(bindings, everywhere=everywhere))
        for symbol_id in symbols
        if (bindings := used.get(symbol_id, FrozenOrderedSet())) or everywhere
    )


def _bound(
    symbols: OrderedMapping[SymbolId, Symbol],
    *,
    binds: OrderedMapping[SymbolId, Digest],
) -> OrderedMapping[SymbolId, Symbol]:
    if not binds:
        return symbols
    return FrozenOrderedDict(
        (symbol_id, _with_binds(symbol, binds=binds.get(symbol_id)))
        for symbol_id, symbol in symbols.items()
    )


def _with_binds(symbol: Symbol, *, binds: Digest | None) -> Symbol:
    if binds is None:
        return symbol
    changed: Symbol
    match symbol:
        case Function(body=body):
            changed = amend(symbol, to(Function, body=_joined((body, binds))))
        case Class(body=body):
            changed = amend(symbol, to(Class, body=_joined((body, binds))))
        case Constant(body=body):
            changed = amend(symbol, to(Constant, body=_joined((body, binds))))
        case Contract(signature=signature):
            changed = amend(
                symbol, to(Contract, signature=_joined((signature, binds)))
            )
        case Alias(signature=signature):
            changed = amend(
                symbol, to(Alias, signature=_joined((signature, binds)))
            )
        case TopLevel(body=body):
            changed = amend(symbol, to(TopLevel, body=_joined((body, binds))))
        case File():
            changed = symbol
        case _:
            assert_never(symbol)
    return changed


def whole_file(path: RepoPath, *, source: bytes) -> File:
    return File(path=path, content=_hash(source))


def extract(
    path: RepoPath,
    *,
    source: bytes,
) -> FrozenOrderedDict[SymbolId, Symbol]:
    match parsed_source(path, source=source, parsers=parser_for):
        case ParsedSource(symbols=symbols):
            return symbols
        case None:
            return FrozenOrderedDict.of(
                keyed((whole_file(path, source=source),))
            )


def _size(declaration: Declaration) -> Position:
    start, end = declaration.span.start, declaration.span.end
    return Position(
        line=end.line - start.line, column=end.column - start.column
    )


def _declaration(symbol: Symbol) -> Declaration | None:
    match symbol:
        case Function() | Class() | Contract() | Constant() | Alias():
            return symbol
        case TopLevel() | File():
            return None
        case _:
            assert_never(symbol)


def declarations(
    symbols: OrderedSequence[Symbol],
) -> OrderedSequence[Declaration]:
    return FrozenList(
        declaration
        for symbol in symbols
        if (declaration := _declaration(symbol)) is not None
    )


def _holds_line(declaration: Declaration, *, line: int) -> bool:
    return declaration.span.start.line <= line <= declaration.span.end.line


def owner_of(symbols: OrderedSequence[Symbol], *, line: int) -> Symbol | None:
    match min(
        (
            found
            for found in declarations(symbols)
            if _holds_line(found, line=line)
        ),
        key=_size,
        default=None,
    ):
        case None:
            return next(
                (
                    symbol
                    for symbol in symbols
                    if isinstance(symbol, TopLevel | File)
                ),
                None,
            )
        case declaration:
            return declaration


def _body(node: Node, *, spec: LanguageSpec) -> Node | None:
    if node.type in spec.function_types or node.type in spec.fn_value_types:
        return node.child_by_field_name(spec.body_field)
    if node.type in spec.constant_types:
        return node.child_by_field_name(BOUND_VALUE)
    return None


def _bodies(node: Node, *, spec: LanguageSpec) -> Iterator[Node]:
    match _body(node, spec=spec):
        case None:
            for child in node.children:
                yield from _bodies(child, spec=spec)
        case body:
            yield body


def body_spans(source: ParsedSource | None) -> OrderedSequence[Span]:
    if source is None:
        return FrozenList()
    return FrozenList(
        Span(start=start_of(body), end=end_of(body))
        for body in _bodies(source.root, spec=source.spec)
    )


def import_lines(source: ParsedSource | None) -> OrderedSet[int]:
    if source is None:
        return FrozenOrderedSet()
    return FrozenOrderedSet(
        line
        for child in source.root.children
        if child.type in source.spec.import_types
        for line in range(child.start_point.row + 1, child.end_point.row + 2)
    )


def _run_of(segment: Iterable[Node]) -> Run:
    *lead, node = segment
    return Run(lead=FrozenList(lead), node=node)


def _runs(
    children: OrderedSequence[Node],
    *,
    spec: LanguageSpec,
) -> tuple[FrozenList[Run], FrozenList[Node]]:
    ends = FrozenList(
        index + 1
        for index, child in enumerate(children)
        if child.type not in spec.leading_types
    )
    return FrozenList(
        _run_of(children[start:end]) for start, end in pairwise((0, *ends))
    ), FrozenList(children[next(reversed(ends), 0) :])


def _rust_item(run: Run, *, source: bytes) -> bytes:
    node = run.node
    if node.type == "macro_definition":
        first = next(iter(run.lead), node)
        return source[first.start_byte : node.end_byte]
    if name := node.child_by_field_name(RUST.name_field):
        return _bytes(name, source=source)
    return node.type.encode()


def _textual_scope(
    runs: OrderedSequence[Run],
    *,
    spec: LanguageSpec,
    source: bytes,
) -> Iterator[bytes]:
    if spec is not RUST or not any(
        run.node.type == "macro_definition" for run in runs
    ):
        return
    yield from (_rust_item(run, source=source) for run in runs)


def _scope(
    scope: Scope,
    *,
    children: OrderedSequence[Node],
    spec: LanguageSpec,
    source: bytes,
) -> Found:
    runs, trailing = _runs(children, spec=spec)
    found = FrozenList(
        _run(scope, run=run, spec=spec, source=source) for run in runs
    )
    return Found(
        symbols=FrozenList(chain.from_iterable(part.symbols for part in found)),
        initializers=FrozenList(
            chain.from_iterable(part.initializers for part in found)
        ),
        loose=FrozenList((
            *chain.from_iterable(part.loose for part in found),
            *(_bytes(node, source=source) for node in trailing),
            *_textual_scope(runs, spec=spec, source=source),
        )),
    )


def lazy_import(node: Node, *, spec: LanguageSpec) -> bool:
    preceding = node.prev_sibling
    return (
        node.type in spec.import_types
        and preceding is not None
        and preceding.is_error
        and preceding.end_point.row == node.start_point.row
        and text(preceding) in spec.import_modifiers
    )


def _importing(node: Node, *, spec: LanguageSpec) -> bool:
    following = node.next_sibling
    return node.type in spec.import_types or (
        following is not None and lazy_import(following, spec=spec)
    )


def _literal(node: Node) -> bool:
    match node.type:
        case "string":
            return all(
                part.type != "interpolation" for part in node.named_children
            )
        case kind if kind in SEQUENCES:
            return all(map(_literal, node.named_children))
        case _:
            return node.type in LITERALS


def _evaluated(declaration: DeclarationSyntax, *, spec: LanguageSpec) -> bool:
    if spec is not PYTHON or declaration.node.type not in spec.constant_types:
        return False
    value = declaration.node.child_by_field_name(BOUND_VALUE)
    left = declaration.node.child_by_field_name(BOUND_NAME)
    return value is not None and (
        left is None or left.type != "identifier" or not _literal(value)
    )


def _path_argument(node: Node) -> bool:
    return _literal(node) or (
        node.type == "identifier" and text(node) == "__file__"
    )


def _path_expression(node: Node, *, builders: OrderedSet[str]) -> bool:
    match node:
        case Node(type="call", named_children=[callee, args]) if all(
            map(_path_argument, args.named_children)
        ):
            match callee:
                case Node(type="identifier"):
                    return text(callee) in builders
                case Node(type="attribute", named_children=[base, method]):
                    return text(method) in PATH_METHODS and _path_expression(
                        base, builders=builders
                    )
                case _:
                    return False
        case _:
            return False


def _path_import(node: Node) -> OrderedSequence[str]:
    module = node.child_by_field_name("module_name")
    if module is None or text(module) != "pathlib":
        return FrozenList()
    return FrozenList(
        bound_name(each)
        for each in node.children_by_field_name("name")
        if text(each.child_by_field_name("name") or each) == "Path"
    )


def _path_builders(root: Node, *, found: Found) -> OrderedSet[str]:
    imports = _imports(root, spec=PYTHON)
    candidates = FrozenOrderedSet(
        name for each in imports for name in _path_import(each)
    )
    if not candidates or any(
        _binds_all(node)
        for node in imports
        if node.type == "import_from_statement"
    ):
        return FrozenOrderedSet()
    names = _imported_names(imports, spec=PYTHON)
    defined = FrozenOrderedSet(
        str(symbol.id.qualname) for symbol in found.symbols
    )
    return FrozenOrderedSet(
        name
        for name in candidates
        if name not in defined and len(names.get(name, ())) == 1
    )


def _constructed_path(child: Node, *, builders: OrderedSet[str]) -> str | None:
    node = _definition(child, spec=PYTHON)
    if node.type != "assignment":
        return None
    left = node.child_by_field_name(BOUND_NAME)
    value = node.child_by_field_name(BOUND_VALUE)
    if left is None or left.type != "identifier" or value is None:
        return None
    return text(left) if _path_expression(value, builders=builders) else None


def _initializers(
    found: Found,
    *,
    root: Node,
    spec: LanguageSpec,
) -> Iterator[SymbolId]:
    if spec is not PYTHON or not found.initializers:
        return iter(found.initializers)
    builders = _path_builders(root, found=found)
    if not builders:
        return iter(found.initializers)
    paths = FrozenOrderedSet(
        path
        for child in root.named_children
        if (path := _constructed_path(child, builders=builders)) is not None
    )
    return (
        symbol
        for symbol in found.initializers
        if str(symbol.qualname) not in paths
        or found.initializers.count(symbol) > 1
    )


def _run(scope: Scope, *, run: Run, spec: LanguageSpec, source: bytes) -> Found:
    found = _declarations(scope, child=run.node, spec=spec, source=source)
    if not found:
        return Found(
            symbols=FrozenList(),
            loose=FrozenList(
                _bytes(node, source=source)
                for node in (*run.lead, run.node)
                if scope.parent is not None or not _importing(node, spec=spec)
            ),
        )
    first = next(iter(run.lead), run.node)
    executed = FrozenList(
        SymbolId(path=scope.path, qualname=scope.qualify(syntax.name))
        for syntax in found
        if _evaluated(syntax, spec=spec)
    )
    return Found(
        symbols=FrozenList(
            chain.from_iterable(
                _declared(
                    scope,
                    syntax=syntax,
                    span=(first, run.node) if index == 0 else None,
                    spec=spec,
                    source=source,
                )
                for index, syntax in enumerate(found)
            )
        ),
        loose=FrozenList((_bytes(run.node, source=source),))
        if executed
        else FrozenList(),
        initializers=executed,
    )


def _declared(
    scope: Scope,
    *,
    syntax: DeclarationSyntax,
    span: tuple[Node, Node] | None,
    spec: LanguageSpec,
    source: bytes,
) -> FrozenList[Symbol]:
    start, end = span or (syntax.node, syntax.node)
    return syntax.build(
        Declaring(
            scope=scope,
            syntax=syntax,
            id=SymbolId(path=scope.path, qualname=scope.qualify(syntax.name)),
            span=Span(start=start_of(start), end=end_of(end)),
            name_at=start_of(syntax.name_node or syntax.node),
            start=start,
            spec=spec,
            source=source,
        )
    )


def _signature(declaring: Declaring, *, end: int) -> Digest:
    if declaring.id.rust_macro:
        return _hash(declaring.source[declaring.start.start_byte : end])
    return _hash(
        _normalized(
            declaring.syntax.node,
            start=declaring.start.start_byte,
            end=end,
            spec=declaring.spec,
            source=declaring.source,
        )
    )


def _header_end(syntax: DeclarationSyntax) -> int:
    body = syntax.body
    return body.start_byte if body is not None else syntax.node.end_byte


def _function(declaring: Declaring) -> FrozenList[Symbol]:
    body = declaring.syntax.body
    return FrozenList((
        Function(
            id=declaring.id,
            parent=declaring.scope.parent,
            span=declaring.span,
            name_at=declaring.name_at,
            signature=_signature(declaring, end=_header_end(declaring.syntax)),
            body=_hash(
                _bytes(body, source=declaring.source)
                if body is not None
                else b""
            ),
        ),
    ))


def _members(declaring: Declaring) -> Found:
    body = declaring.syntax.body
    if body is None:
        return Found(symbols=FrozenList(), loose=FrozenList())
    scope = declaring.scope
    nested = Scope(
        path=scope.path,
        prefix=scope.qualify(declaring.syntax.child_prefix),
        parent=declaring.id,
    )
    return _scope(
        nested,
        children=FrozenList(body.children),
        spec=declaring.spec,
        source=declaring.source,
    )


def _class(declaring: Declaring) -> FrozenList[Symbol]:
    members = _members(declaring)
    return FrozenList((
        *members.symbols,
        Class(
            id=declaring.id,
            parent=declaring.scope.parent,
            span=declaring.span,
            name_at=declaring.name_at,
            signature=_signature(declaring, end=_header_end(declaring.syntax)),
            body=_hash(b"\n".join(members.loose)),
        ),
    ))


def _contract(declaring: Declaring) -> FrozenList[Symbol]:
    return FrozenList((
        Contract(
            id=declaring.id,
            parent=declaring.scope.parent,
            span=declaring.span,
            name_at=declaring.name_at,
            signature=_signature(declaring, end=declaring.syntax.node.end_byte),
        ),
    ))


def _constant(declaring: Declaring) -> FrozenList[Symbol]:
    syntax, source = declaring.syntax, declaring.source
    declared = (syntax.name_node, syntax.node.child_by_field_name(ANNOTATION))
    value = syntax.node.child_by_field_name(BOUND_VALUE)
    return FrozenList((
        Constant(
            id=declaring.id,
            span=declaring.span,
            name_at=declaring.name_at,
            signature=_hash(
                b":".join(
                    _normalized(
                        node,
                        start=node.start_byte,
                        end=node.end_byte,
                        spec=declaring.spec,
                        source=source,
                    )
                    for node in declared
                    if node is not None
                )
            ),
            body=_hash(
                _bytes(value, source=source) if value is not None else b""
            ),
        ),
    ))


def _alias(declaring: Declaring) -> FrozenList[Symbol]:
    return FrozenList((
        Alias(
            id=declaring.id,
            span=declaring.span,
            name_at=declaring.name_at,
            signature=_signature(declaring, end=declaring.syntax.node.end_byte),
        ),
    ))


def _bound_names(
    node: Node | None,
    *,
    spec: LanguageSpec,
) -> OrderedSequence[Node]:
    match node:
        case Node(type=kind) if kind in spec.identifier_types:
            return FrozenList((node,))
        case Node(type=kind, named_children=[first, *_]) if (
            kind in NAME_WRAPPERS
        ):
            return _bound_names(first, spec=spec)
        case Node(type=kind) if kind in NAME_PATTERNS:
            return FrozenList(
                name
                for child in node.named_children
                for name in _bound_names(child, spec=spec)
            )
        case _:
            return FrozenList()


def _name_nodes(
    definition: Node,
    *,
    spec: LanguageSpec,
) -> FrozenList[Node | None]:
    named = definition.child_by_field_name(spec.name_field)
    bound = _bound_names(definition.child_by_field_name(BOUND_NAME), spec=spec)
    if named is not None or not bound:
        return FrozenList((named,))
    return FrozenList(bound)


def _only_named_child(node: Node) -> Node | None:
    match node.named_children:
        case [only]:
            return only
        case _:
            return None


def _definition(child: Node, *, spec: LanguageSpec) -> Node:
    match spec.wrapper_fields.get(child.type):
        case None:
            return child
        case "":
            return _only_named_child(child) or child
        case field:
            return child.child_by_field_name(field) or child


def _bindings(
    scope: Scope,
    *,
    spec: LanguageSpec,
) -> FrozenList[tuple[Build, FrozenOrderedSet[str]]]:
    if scope.parent is not None:
        return FrozenList()
    return FrozenList((
        (_constant, spec.constant_types),
        (_alias, spec.alias_types),
    ))


def _builder(node: Node, *, spec: LanguageSpec, scope: Scope) -> Build | None:
    builders = FrozenList[tuple[Build, FrozenOrderedSet[str]]]((
        (_function, spec.function_types),
        (_class, spec.class_types),
        (_contract, spec.contract_types),
        *_bindings(scope, spec=spec),
    ))
    return next(
        (build for build, types in builders if node.type in types), None
    )


def _declarations(
    scope: Scope,
    *,
    child: Node,
    spec: LanguageSpec,
    source: bytes,
) -> OrderedSequence[DeclarationSyntax]:
    definition = _definition(child, spec=spec)
    build = _builder(definition, spec=spec, scope=scope)
    if build is None:
        return _bound_functions(definition, spec=spec, source=source)
    return FrozenList(
        named
        for name_node in _name_nodes(definition, spec=spec)
        if (
            named := _named(
                definition, build=build, spec=spec, name_node=name_node
            )
        )
        is not None
    )


def _named(
    definition: Node,
    *,
    build: Build,
    spec: LanguageSpec,
    name_node: Node | None,
) -> DeclarationSyntax | None:
    names = _custom_names(definition, spec=spec)
    if names is not None:
        name, child_prefix = names
    elif name_node is None:
        return None
    else:
        name = spec.symbol_name(name_node, owner=definition)
        child_prefix = name
    return DeclarationSyntax(
        name=Name(name),
        child_prefix=Name(child_prefix),
        build=build,
        node=definition,
        body=definition.child_by_field_name(spec.body_field),
        name_node=name_node,
    )


def _custom_names(node: Node, *, spec: LanguageSpec) -> tuple[str, str] | None:
    if spec.naming is not Naming.RUST_IMPL or node.type != "impl_item":
        return None
    implemented = _rust_type_name(node.child_by_field_name("type"))
    trait = node.child_by_field_name("trait")
    if trait is None:
        return f"impl {implemented}", implemented
    name = _rust_type_name(trait)
    return f"impl {name} for {implemented}", f"{implemented} as {name}"


def _rust_type_name(node: Node | None) -> str:
    if node is None:
        return "?"
    if node.type not in RUST_TYPE_WRAPPERS:
        return text(node)
    inner = "name" if node.type == "scoped_type_identifier" else "type"
    return _rust_type_name(node.child_by_field_name(inner))


def _declarators(node: Node, *, spec: LanguageSpec) -> OrderedSequence[Node]:
    if node.type in spec.var_decl_types:
        return FrozenList(
            child
            for child in node.named_children
            if child.type in spec.declarator_types
        )
    if node.type in spec.declarator_types:
        return FrozenList((node,))
    return FrozenList()


def _bound_functions(
    node: Node,
    *,
    spec: LanguageSpec,
    source: bytes,
) -> OrderedSequence[DeclarationSyntax]:
    return FrozenList(
        found
        for declarator in _declarators(node, spec=spec)
        if (found := _bound_function(declarator, spec=spec, source=source))
        is not None
    )


def _bound_function(
    declarator: Node,
    *,
    spec: LanguageSpec,
    source: bytes,
) -> DeclarationSyntax | None:
    match (
        declarator.child_by_field_name(spec.value_field),
        declarator.child_by_field_name(spec.name_field),
    ):
        case Node() as value, Node() as name_node if (
            value.type in spec.fn_value_types
        ):
            name = Name(_bytes(name_node, source=source).decode())
            return DeclarationSyntax(
                name=name,
                child_prefix=name,
                build=_function,
                node=declarator,
                body=value.child_by_field_name(spec.body_field),
                name_node=name_node,
            )
        case _:
            return None
