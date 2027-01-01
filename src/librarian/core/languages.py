from bisect import bisect_right
from enum import StrEnum, auto
from functools import cache
from pathlib import PurePosixPath
from typing import Final, assert_never, final
lazy from collections.abc import Callable, Iterator

import tree_sitter_python
import tree_sitter_rust
import tree_sitter_typescript
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import change, record, stateful, to
from tree_sitter import Language, Node, Parser, Query, QueryCursor, Tree
lazy from std.collections import OrderedSequence, OrderedSet
lazy from tree_sitter import TreeCursor


class Grammar(StrEnum):
    PYTHON = auto()
    TYPESCRIPT = auto()
    TSX = auto()
    RUST = auto()


class Naming(StrEnum):
    NAME_FIELD = auto()
    RUST_IMPL = auto()


NO_TYPES: Final = FrozenOrderedSet[str]()
NAMED_PARAMETERS: Final = FrozenOrderedSet((
    "default_parameter",
    "typed_default_parameter",
))
NO_FIELDS: Final = FrozenOrderedDict[str, str]()
IDENTIFIERS: Final = FrozenOrderedSet[str](("identifier",))
COMMENTS: Final = FrozenOrderedSet[str](("comment",))


@final
@record
class LanguageSpec:
    grammar: Grammar
    extensions: FrozenOrderedSet[str]
    function_types: FrozenOrderedSet[str]
    class_types: FrozenOrderedSet[str]
    contract_types: FrozenOrderedSet[str] = NO_TYPES
    constant_types: FrozenOrderedSet[str] = NO_TYPES
    alias_types: FrozenOrderedSet[str] = NO_TYPES
    wrapper_fields: FrozenOrderedDict[str, str] = NO_FIELDS
    leading_types: FrozenOrderedSet[str] = NO_TYPES
    var_decl_types: FrozenOrderedSet[str] = NO_TYPES
    declarator_types: FrozenOrderedSet[str] = NO_TYPES
    fn_value_types: FrozenOrderedSet[str] = NO_TYPES
    call_fields: FrozenOrderedDict[str, str] = NO_FIELDS
    member_fields: FrozenOrderedDict[str, str] = NO_FIELDS
    identifier_types: FrozenOrderedSet[str] = IDENTIFIERS
    import_types: FrozenOrderedSet[str] = NO_TYPES
    import_modifiers: FrozenOrderedSet[str] = NO_TYPES
    literal_types: FrozenOrderedSet[str] = NO_TYPES
    comment_types: FrozenOrderedSet[str] = COMMENTS
    naming: Naming = Naming.NAME_FIELD
    body_field: str = "body"
    name_field: str = "name"
    value_field: str = "value"
    name_suffixes: FrozenOrderedDict[str, str] = NO_FIELDS

    def symbol_name(self, node: Node, *, owner: Node) -> str:
        return text(node) + self.name_suffixes.get(owner.type, "")


PYTHON: Final = LanguageSpec(
    grammar=Grammar.PYTHON,
    extensions=FrozenOrderedSet((".py", ".pyi")),
    function_types=FrozenOrderedSet(("function_definition",)),
    class_types=FrozenOrderedSet(("class_definition",)),
    constant_types=FrozenOrderedSet(("assignment",)),
    alias_types=FrozenOrderedSet(("type_alias_statement",)),
    wrapper_fields=FrozenOrderedDict((
        ("decorated_definition", "definition"),
        ("expression_statement", ""),
    )),
    call_fields=FrozenOrderedDict((("call", "function"),)),
    member_fields=FrozenOrderedDict((("attribute", "attribute"),)),
    import_types=FrozenOrderedSet((
        "import_statement",
        "import_from_statement",
        "future_import_statement",
    )),
    import_modifiers=FrozenOrderedSet(("lazy",)),
    literal_types=FrozenOrderedSet(("string",)),
)

TYPESCRIPT: Final = LanguageSpec(
    grammar=Grammar.TYPESCRIPT,
    extensions=FrozenOrderedSet((".ts", ".mts", ".cts")),
    function_types=FrozenOrderedSet((
        "function_declaration",
        "generator_function_declaration",
        "function_signature",
        "method_definition",
        "abstract_method_signature",
    )),
    class_types=FrozenOrderedSet((
        "class_declaration",
        "abstract_class_declaration",
        "internal_module",
    )),
    contract_types=FrozenOrderedSet((
        "interface_declaration",
        "type_alias_declaration",
        "enum_declaration",
    )),
    wrapper_fields=FrozenOrderedDict((
        ("export_statement", "declaration"),
        ("expression_statement", ""),
    )),
    leading_types=FrozenOrderedSet(("decorator",)),
    var_decl_types=FrozenOrderedSet((
        "lexical_declaration",
        "variable_declaration",
    )),
    declarator_types=FrozenOrderedSet((
        "variable_declarator",
        "public_field_definition",
    )),
    fn_value_types=FrozenOrderedSet((
        "arrow_function",
        "function_expression",
        "function",
        "generator_function",
    )),
    call_fields=FrozenOrderedDict((
        ("call_expression", "function"),
        ("new_expression", "constructor"),
    )),
    member_fields=FrozenOrderedDict((("member_expression", "property"),)),
    identifier_types=FrozenOrderedSet((
        "identifier",
        "property_identifier",
        "type_identifier",
    )),
    import_types=FrozenOrderedSet(("import_statement",)),
    literal_types=FrozenOrderedSet(("string", "template_string")),
)

TSX: Final = change(
    TYPESCRIPT,
    to(
        LanguageSpec,
        grammar=Grammar.TSX,
        extensions=FrozenOrderedSet((".tsx", ".js", ".jsx", ".mjs", ".cjs")),
    ),
)

RUST: Final = LanguageSpec(
    grammar=Grammar.RUST,
    extensions=FrozenOrderedSet((".rs",)),
    function_types=FrozenOrderedSet((
        "function_item",
        "function_signature_item",
    )),
    class_types=FrozenOrderedSet(("impl_item", "trait_item", "mod_item")),
    contract_types=FrozenOrderedSet((
        "struct_item",
        "enum_item",
        "union_item",
        "type_item",
        "macro_definition",
    )),
    name_suffixes=FrozenOrderedDict((
        ("macro_definition", "!"),
        ("macro_invocation", "!"),
    )),
    leading_types=FrozenOrderedSet(("attribute_item",)),
    call_fields=FrozenOrderedDict((
        ("call_expression", "function"),
        ("struct_expression", "name"),
        ("macro_invocation", "macro"),
    )),
    member_fields=FrozenOrderedDict((
        ("field_expression", "field"),
        ("scoped_identifier", "name"),
        ("generic_function", "function"),
    )),
    identifier_types=FrozenOrderedSet((
        "identifier",
        "field_identifier",
        "type_identifier",
    )),
    import_types=FrozenOrderedSet((
        "use_declaration",
        "extern_crate_declaration",
    )),
    literal_types=FrozenOrderedSet((
        "string_literal",
        "raw_string_literal",
        "char_literal",
    )),
    comment_types=FrozenOrderedSet(("line_comment", "block_comment")),
    naming=Naming.RUST_IMPL,
)

REGISTRY: Final = FrozenList((PYTHON, TYPESCRIPT, TSX, RUST))


def spec_for(file_name: str) -> LanguageSpec | None:
    suffix = PurePosixPath(file_name).suffix
    return next((spec for spec in REGISTRY if suffix in spec.extensions), None)


@cache
def _language(grammar: Grammar) -> Language:
    match grammar:
        case Grammar.PYTHON:
            language = tree_sitter_python.language()
        case Grammar.TYPESCRIPT:
            language = tree_sitter_typescript.language_typescript()
        case Grammar.TSX:
            language = tree_sitter_typescript.language_tsx()
        case Grammar.RUST:
            language = tree_sitter_rust.language()
        case _:
            assert_never(grammar)
    return Language(language)


def parser_for(grammar: Grammar) -> Parser:
    return Parser(_language(grammar))


@cache
def _site_query(spec: LanguageSpec) -> Query:
    groups = FrozenOrderedDict.of({
        "identifier": spec.identifier_types,
        "import": spec.import_types,
        "call": spec.call_fields.keys(),
        "literal": spec.literal_types,
        "function": spec.function_types,
        "class": spec.class_types,
    })
    patterns = (
        f"({kind}) @{name}" for name, kinds in groups.items() for kind in kinds
    )
    return Query(_language(spec.grammar), "\n".join(patterns))


@cache
def query(grammar: Grammar, text: str) -> Query:
    return Query(_language(grammar), text)


def captured(root: Node, *, found: Query, name: str) -> FrozenList[Node]:
    nodes = QueryCursor(found).captures(root).get(name, ())
    distinct = FrozenOrderedDict((node.id, node) for node in nodes)
    ordered = sorted(distinct.values(), key=_outer_first)
    return FrozenList(ordered)


def _outer_first(node: Node) -> tuple[int, int]:
    return node.start_byte, -node.end_byte


def _start(node: Node) -> int:
    return node.start_byte


def in_import(node: Node, *, imports: OrderedSequence[Node]) -> bool:
    offset = node.start_byte
    after = bisect_right(imports, offset, key=_start)
    match imports[after - 1 : after]:
        case [statement]:
            return offset < statement.end_byte
        case _:
            return False


@final
@stateful
class SyntaxSites:
    identifiers: FrozenList[Node]
    imports: FrozenList[Node]
    calls: FrozenList[Node]
    literals: FrozenList[Node]
    functions: FrozenList[Node]
    classes: FrozenList[Node]

    @classmethod
    def of(cls, root: Node, *, spec: LanguageSpec) -> SyntaxSites:
        captures = QueryCursor(_site_query(spec)).captures(root)

        def ordered(name: str) -> FrozenList[Node]:
            nodes = captures.get(name, ())
            return FrozenList(sorted(nodes, key=_outer_first))

        return cls(
            identifiers=ordered("identifier"),
            imports=ordered("import"),
            calls=ordered("call"),
            literals=ordered("literal"),
            functions=ordered("function"),
            classes=ordered("class"),
        )


type Parsers = Callable[[Grammar], Parser]


def parse(spec: LanguageSpec, *, source: bytes) -> Tree:
    return parser_for(spec.grammar).parse(source)


def text(node: Node) -> str:
    return (node.text or b"").decode()


def _parameter_name(parameter: Node) -> str | None:
    match parameter:
        case Node(type="identifier"):
            return text(parameter)
        case Node(type=kind) if kind in NAMED_PARAMETERS:
            name = parameter.child_by_field_name("name")
            return text(name) if name is not None else None
        case Node(type="typed_parameter", named_children=[first, *_]) if (
            first.type == "identifier"
        ):
            return text(first)
        case _:
            return None


def python_parameters(function: Node) -> Iterator[str]:
    parameters = function.child_by_field_name("parameters")
    if parameters is None:
        return
    yield from (
        name
        for parameter in parameters.named_children
        if (name := _parameter_name(parameter)) is not None
    )


def _beside(cursor: TreeCursor) -> bool:
    return cursor.goto_next_sibling() or any(
        cursor.goto_parent() and cursor.goto_next_sibling()
        for _ in range(cursor.depth)
    )


def _advance(cursor: TreeCursor) -> bool:
    return cursor.goto_first_child() or _beside(cursor)


def preorder(node: Node) -> Iterator[Node]:
    cursor = node.walk()
    for _ in range(node.descendant_count):
        current = cursor.node
        if current is None:
            return
        yield current
        if not _advance(cursor):
            return


def _whole(node: Node, *, atoms: OrderedSet[str]) -> bool:
    return not node.child_count or node.type in atoms


def _onward(cursor: TreeCursor, *, atoms: OrderedSet[str]) -> bool:
    current = cursor.node
    if current is None:
        return False
    if _whole(current, atoms=atoms):
        return _beside(cursor)
    return cursor.goto_first_child()


def _atoms(node: Node, *, atoms: OrderedSet[str]) -> Iterator[Node]:
    cursor = node.walk()
    for _ in range(node.descendant_count):
        current = cursor.node
        if current is not None and _whole(current, atoms=atoms):
            yield current
        if not _onward(cursor, atoms=atoms):
            return


def tokens(node: Node, *, spec: LanguageSpec) -> Iterator[Node]:
    atoms = spec.literal_types | spec.comment_types
    return (
        found
        for found in _atoms(node, atoms=atoms)
        if found.type not in spec.comment_types
    )
