from itertools import chain, pairwise
from keyword import iskeyword, issoftkeyword
from operator import attrgetter
from typing import Final, final
lazy from collections.abc import Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
)
from std.consumers import grouped
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet
lazy from tree_sitter import Node

from librarian.core.digests import chunks_digest, content_digest, source_chunks
from librarian.core.languages import PYTHON, parse, preorder, text
from librarian.core.scip import DEFINITION, LOCAL, PythonIndexInput
from librarian.core.symbols import end_of, lazy_import, start_of
lazy from librarian.core.digests import Digest
lazy from librarian.core.scip import Document, Occurrence
lazy from librarian.core.symbols import Position

LOCAL_EXPRESSIONS: Final = FrozenOrderedSet[str](
    "return_statement",
    "identifier",
    "attribute",
    "binary_operator",
    "unary_operator",
    "parenthesized_expression",
    "boolean_operator",
    "comparison_operator",
    "integer",
    "float",
    "true",
    "false",
    "none",
)
ARGUMENT_EXPRESSIONS: Final = LOCAL_EXPRESSIONS | FrozenOrderedSet[str](
    "argument_list",
    "call",
    "generator_expression",
    "for_in_clause",
    "if_clause",
    "string",
    "string_start",
    "string_content",
    "string_end",
    "escape_sequence",
    "interpolation",
)


def _ordinary_function(node: Node) -> bool:
    name = node.child_by_field_name(PYTHON.name_field)
    return (
        node.type in PYTHON.function_types
        and not node.has_error
        and node.child_by_field_name("return_type") is not None
        and name is not None
        and not (name.text or b"").startswith(b"__")
    )


def _local_expression(node: Node, *, allowed: OrderedSet[str]) -> bool:
    return all(part.type in allowed for part in preorder(node) if part.is_named)


def _binding(node: Node) -> bool:
    return node.type == "identifier" and not (node.text or b"").startswith(
        b"__"
    )


def _assignment_targets(
    statement: Node,
    *,
    allowed: OrderedSet[str],
) -> FrozenList[Node]:
    if statement.type != "expression_statement":
        return FrozenList()
    match statement.named_children:
        case [assignment] if assignment.type == "assignment":
            left = assignment.child_by_field_name("left")
            right = assignment.child_by_field_name("right")
            if (
                left is not None
                and right is not None
                and assignment.child_by_field_name("type") is None
                and _local_expression(right, allowed=allowed)
            ):
                if _binding(left):
                    return FrozenList(left)
                if left.type == "pattern_list" and all(
                    map(_binding, left.named_children)
                ):
                    return FrozenList.of(left.named_children)
        case _:
            pass
    return FrozenList()


def _bindings(body: Node, *, function: Node) -> Iterator[Node]:
    statements = FrozenList.of(
        _assignment_targets(statement, allowed=LOCAL_EXPRESSIONS)
        for statement in body.named_children[:-1]
    )
    if not statements or not all(statements):
        return
    targets = FrozenList.of(chain.from_iterable(statements))
    names = FrozenOrderedSet.of(target.text for target in targets)
    if len(names) == len(targets) and not any(
        part.text in names
        for child in function.named_children
        if child.type in {"parameters", "type_parameter"}
        for part in preorder(child)
        if part.type == "identifier"
    ):
        yield from targets


def _local_edits(node: Node) -> Iterator[Node]:
    body = node.child_by_field_name(PYTHON.body_field)
    if (
        body is None
        or not (last := next(reversed(body.named_children), None))
        or last.type != "return_statement"
        or last.start_point.row != last.end_point.row
    ):
        return
    if _local_expression(last, allowed=LOCAL_EXPRESSIONS):
        yield from _bindings(body, function=node)
        yield last
        return
    match last.named_children:
        case [call] if (
            call.type == "call"
            and (arguments := call.child_by_field_name("arguments"))
            and _local_expression(arguments, allowed=ARGUMENT_EXPRESSIONS)
        ):
            yield arguments
        case _:
            pass


def _surface(source: bytes, *, root: Node) -> bytes:
    bodies = (
        (body.start_byte, body.end_byte)
        for node in root.named_children
        if _ordinary_function(node)
        for body in _local_edits(node)
    )
    boundaries = chain(((0, 0),), bodies, ((len(source), len(source)),))
    return b"".join(
        chunk
        for (_, left), (right, _) in pairwise(boundaries)
        for chunk in source_chunks("", data=source[left:right])
    )


EXPRESSIONS: Final = LOCAL_EXPRESSIONS | FrozenOrderedSet[str](
    "argument_list",
    "call",
    "keyword_argument",
    "not_operator",
    "tuple",
    "subscript",
)
STATEMENTS: Final = EXPRESSIONS | FrozenOrderedSet[str](
    "block",
    "expression_statement",
    "assignment",
    "pattern_list",
    "if_statement",
    "elif_clause",
    "else_clause",
    "match_statement",
    "case_clause",
    "case_pattern",
    "class_pattern",
    "dotted_name",
    "as_pattern",
)
READ_ACCESS: Final = 8


def _valid_module(root: Node) -> bool:
    return not root.has_error or all(
        not child.has_error
        or (
            child.is_error
            and child.next_sibling is not None
            and lazy_import(child.next_sibling, spec=PYTHON)
        )
        for child in root.children
    )


def _values(body: Node) -> Iterator[Node]:
    for node in preorder(body):
        match node.type:
            case "return_statement":
                yield node
            case "if_statement" | "elif_clause":
                if (
                    condition := node.child_by_field_name("condition")
                ) is not None:
                    yield condition
            case "match_statement":
                if (subject := node.child_by_field_name("subject")) is not None:
                    yield subject
            case _:
                pass


def _read(node: Node) -> bool:
    return (
        node.type == "identifier"
        and (parent := node.parent) is not None
        and parent.child_by_field_name("attribute") != node
        and parent.child_by_field_name("name") != node
        and parent.child_by_field_name("function") != node
    )


def _reads(body: Node) -> OrderedSet[int]:
    return FrozenOrderedSet.of(
        node.start_byte
        for expression in _values(body)
        for node in preorder(expression)
        if _read(node)
    )


def _spelling(name: str) -> bool:
    return (
        name[:1].islower() and not iskeyword(name) and not issoftkeyword(name)
    )


@final
@record
class _Locals:
    positions: FrozenOrderedDict[Position, FrozenList[Occurrence]]
    symbols: FrozenOrderedDict[str, FrozenList[Occurrence]]

    @classmethod
    def of(cls, doc: Document) -> _Locals:
        positions = doc.occurrences ^ grouped(by=attrgetter("start"))
        symbols = doc.occurrences ^ grouped(by=attrgetter("symbol"))
        return cls(positions=positions, symbols=symbols)

    def _symbol(self, node: Node, *, role: int) -> str | None:
        match self.positions.get(start_of(node)):
            case [item] if (
                item.end == end_of(node)
                and item.roles == role
                and item.symbol.startswith(LOCAL)
                and item.symbol.removeprefix(LOCAL).isdecimal()
            ):
                return item.symbol
            case _:
                return None

    def binding(
        self,
        target: Node,
        *,
        occurrences: OrderedSequence[Node],
        values: OrderedSet[int],
    ) -> str | None:
        symbol = self._symbol(target, role=DEFINITION)
        if symbol is None or len(occurrences) != len(
            self.symbols.get(symbol, ())
        ):
            return None
        match occurrences:
            case [first, *reads] if (
                first == target
                and reads
                and all(
                    node.start_byte in values
                    and self._symbol(node, role=READ_ACCESS) == symbol
                    for node in reads
                )
            ):
                return symbol
            case _:
                return None

    def function(self, function: Node) -> Iterator[tuple[int, tuple[int, str]]]:
        body = function.child_by_field_name(PYTHON.body_field)
        if body is None or not _local_expression(body, allowed=STATEMENTS):
            return
        identifiers = FrozenList.of(
            node for node in preorder(function) if node.type == "identifier"
        )
        names = identifiers ^ grouped(by=text)
        values = _reads(body)
        targets = (
            target
            for statement in body.named_children
            for target in _assignment_targets(statement, allowed=EXPRESSIONS)
        )
        for target in targets:
            name = text(target)
            if not _spelling(name):
                continue
            occurrences = names.get(name, FrozenList[Node]())
            if (
                symbol := self.binding(
                    target, occurrences=occurrences, values=values
                )
            ) is None:
                continue
            yield from (
                (node.start_byte, (node.end_byte, symbol))
                for node in occurrences
            )


def _projected(
    source: bytes,
    *,
    root: Node,
    doc: Document,
) -> Digest | None:
    if doc.reports_error or not source.isascii() or not _valid_module(root):
        return None
    local = _Locals.of(doc)
    bindings = FrozenOrderedDict.of_pairs(
        entry
        for node in root.named_children
        if _ordinary_function(node)
        for entry in local.function(node)
    )
    if not bindings:
        return None
    return chunks_digest(_chunks(source, bindings=bindings))


def _chunks(
    source: bytes,
    *,
    bindings: OrderedMapping[int, tuple[int, str]],
) -> Iterator[bytes]:
    boundary = len(source)
    ordered = sorted(bindings.items())
    spans = chain(((0, (0, "")),), ordered, ((boundary, (boundary, "")),))
    for (_, (offset, _)), (start, (end, symbol)) in pairwise(spans):
        yield from source_chunks("", data=source[offset:start])
        if symbol:
            yield from source_chunks(symbol, data=str(end - start).encode())


def python_input(
    name: str,
    *,
    source: bytes,
    doc: Document | None,
) -> PythonIndexInput:
    if not name.endswith(".py"):
        return PythonIndexInput(interface=content_digest(source), bindings=None)
    root = parse(PYTHON, source=source).root_node
    return PythonIndexInput(
        interface=content_digest(_surface(source, root=root)),
        bindings=_projected(source, root=root, doc=doc)
        if doc is not None
        else None,
    )
