import re
from typing import Final
lazy from collections.abc import Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedSet,
)
from std.consumers import grouped
from std.record import record
lazy from tree_sitter import Node

from librarian.core.digests import chunks_digest, source_chunks
from librarian.core.languages import (
    PYTHON,
    captured,
    preorder,
    query,
    text,
)
from librarian.core.symbols import lazy_import
lazy from librarian.core.digests import Digest

WHOLE: Final = "*"
WORD: Final = re.compile(r"[^\W\d]\w*")
STORED: Final = query(
    PYTHON.grammar,
    """
    (assignment left: (_) @stored)
    (augmented_assignment left: (_) @stored)
    (for_statement left: (_) @stored)
    (as_pattern_target) @stored
    (global_statement) @shared
    (yield) @produced
    """,
)


@record
class Rows:
    first: int
    last: int

    def __contains__(self, row: int) -> bool:
        return self.first <= row <= self.last


@record
class Anchor:
    name: str
    row: int


@record
class Definition:
    name: str
    anchor: Anchor | None
    rows: Rows
    hidden: Rows | None
    chunks: FrozenList[bytes]

    def surface(self) -> Iterator[int]:
        return (
            row
            for row in range(self.rows.first, self.rows.last + 1)
            if self.hidden is None or row not in self.hidden
        )


def _typed(parameter: Node) -> bool:
    return parameter.type in {
        "typed_parameter",
        "typed_default_parameter",
        "keyword_separator",
        "positional_separator",
        "comment",
    }


def _unwrapped(statement: Node) -> Node:
    return (
        statement.child_by_field_name("definition") or statement
        if statement.type == "decorated_definition"
        else statement
    )


def _annotated(function: Node) -> bool:
    parameters = function.child_by_field_name("parameters")
    if (
        parameters is None
        or function.child_by_field_name("return_type") is None
    ):
        return False
    match parameters.named_children:
        case [receiver, *others] if text(receiver) in {"self", "cls"}:
            return all(map(_typed, others))
        case given:
            return all(map(_typed, given))


def _shares(body: Node) -> bool:
    return any(
        part.type == "attribute"
        for target in captured(body, found=STORED, name="stored")
        for part in preorder(target)
    )


def _generates(function: Node, *, body: Node) -> bool:
    return any(part.type == "async" for part in function.children) and bool(
        captured(body, found=STORED, name="produced")
    )


def _private(function: Node, *, body: Node) -> bool:
    return not (
        _shares(body)
        or captured(body, found=STORED, name="shared")
        or _generates(function, body=body)
    )


def _hidden(statement: Node) -> Node | None:
    function = _unwrapped(statement)
    if function.type not in PYTHON.function_types or not _annotated(function):
        return None
    body = function.child_by_field_name(PYTHON.body_field)
    if body is None or not _private(function, body=body):
        return None
    return body


def _imported(statement: Node) -> Iterator[str]:
    for child in statement.children_by_field_name("name"):
        alias = child.child_by_field_name("alias")
        first, _, _ = text(child).partition(".")
        yield text(alias) if alias is not None else first
    if any(child.type == "wildcard_import" for child in statement.children):
        yield WHOLE


def _assigned(statement: Node) -> Iterator[str]:
    for child in statement.named_children:
        match child.type:
            case "assignment" | "augmented_assignment":
                left = child.child_by_field_name("left")
                if left is not None:
                    yield from WORD.findall(text(left))
                right = child.child_by_field_name("right")
                if right is not None and right.type == "assignment":
                    yield WHOLE
            case "string" | "comment":
                pass
            case _:
                yield WHOLE


def _bound(statement: Node) -> Iterator[str]:
    match statement.type:
        case "function_definition" | "class_definition":
            name = statement.child_by_field_name(PYTHON.name_field)
            yield text(name) if name is not None else WHOLE
        case "decorated_definition":
            inner = statement.child_by_field_name("definition")
            if inner is not None:
                yield from _bound(inner)
        case "type_alias_statement":
            left = statement.child_by_field_name("left")
            found = WORD.search(text(left)) if left is not None else None
            yield found.group() if found is not None else WHOLE
        case "import_statement" | "import_from_statement":
            yield from _imported(statement)
        case "future_import_statement" | "comment":
            pass
        case "expression_statement":
            yield from _assigned(statement)
        case _:
            yield WHOLE


def _rows(node: Node) -> Rows:
    return Rows(first=node.start_point.row + 1, last=node.end_point.row + 1)


def _hidden_rows(body: Node) -> Rows:
    opened = body.prev_sibling
    rows = _rows(body)
    if opened is not None and opened.end_point.row + 1 == rows.first:
        return Rows(first=rows.first + 1, last=rows.last)
    return rows


def _special(name: str) -> bool:
    return name.startswith("__")


def _class(statement: Node) -> Node | None:
    inner = _unwrapped(statement)
    return inner if inner.type == "class_definition" else None


def _identifier(statement: Node) -> Node | None:
    match statement.type:
        case "decorated_definition":
            inner = statement.child_by_field_name("definition")
            return _identifier(inner) if inner is not None else None
        case "expression_statement":
            inner = next(iter(statement.named_children), None)
            return (
                inner.child_by_field_name("left") if inner is not None else None
            )
        case _:
            return statement.child_by_field_name(PYTHON.name_field)


def _anchor(statement: Node, *, owner: str) -> Anchor | None:
    name = _identifier(statement)
    if name is None or name.type != "identifier":
        return None
    spelled = f"{owner}.{text(name)}" if owner else text(name)
    return Anchor(name=spelled, row=name.start_point.row + 1)


@record
class _Extent:
    first: int
    last: int
    rows: Rows


def _part(
    source: bytes,
    *,
    names: Iterable[str],
    anchor: Anchor | None,
    extent: _Extent,
    body: Node | None,
) -> Iterator[Definition]:
    opened = body.start_byte if body is not None else extent.last
    closed = body.end_byte if body is not None else extent.last
    chunks = FrozenList(
        source[extent.first : opened], source[closed : extent.last]
    )
    hidden = _hidden_rows(body) if body is not None else None
    for name in names:
        yield Definition(
            name=name,
            anchor=anchor,
            rows=extent.rows,
            hidden=hidden,
            chunks=chunks,
        )


def _whole(
    source: bytes,
    *,
    names: Iterable[str],
    statement: Node,
    owner: str = "",
) -> Iterator[Definition]:
    return _part(
        source,
        names=names,
        anchor=_anchor(statement, owner=owner),
        extent=_Extent(
            first=statement.start_byte,
            last=statement.end_byte,
            rows=_rows(statement),
        ),
        body=_hidden(statement),
    )


def _method(member: Node, *, owner: str) -> Iterator[str]:
    function = _unwrapped(member)
    name = function.child_by_field_name(PYTHON.name_field)
    if (
        function.type not in PYTHON.function_types
        or name is None
        or _special(text(name))
    ):
        yield owner
        return
    yield f"{owner}.{text(name)}"
    body = function.child_by_field_name(PYTHON.body_field)
    if body is not None and _shares(body):
        yield owner


def _members(
    source: bytes,
    *,
    statement: Node,
    block: Node,
    owner: str,
) -> Iterator[Definition]:
    yield from _part(
        source,
        names=(owner,),
        anchor=_anchor(statement, owner=""),
        extent=_Extent(
            first=statement.start_byte,
            last=block.start_byte,
            rows=Rows(
                first=statement.start_point.row + 1,
                last=block.start_point.row + 1,
            ),
        ),
        body=None,
    )
    for member in block.named_children:
        if member.type != "comment":
            yield from _whole(
                source,
                names=_method(member, owner=owner),
                statement=member,
                owner=owner,
            )


def _kept_whole(statement: Node) -> bool:
    return statement.has_error or bool(
        captured(statement, found=STORED, name="shared")
    )


def _name(bound: str) -> str:
    return WHOLE if _special(bound) else bound


def _defined(source: bytes, *, statement: Node) -> Iterator[Definition]:
    if _kept_whole(statement):
        yield from _whole(source, names=(WHOLE,), statement=statement)
        return
    defined = _class(statement)
    block = (
        defined.child_by_field_name(PYTHON.body_field)
        if defined is not None
        else None
    )
    if block is None:
        bound = _bound(statement)
        names = FrozenOrderedSet.of(map(_name, bound))
        yield from _whole(source, names=names, statement=statement)
        return
    for owner in _bound(statement):
        yield from _members(
            source, statement=statement, block=block, owner=owner
        )


def definitions(source: bytes, *, root: Node) -> Iterator[Definition]:
    for statement in root.named_children:
        following = statement.next_sibling
        if not (
            statement.is_error
            and following is not None
            and lazy_import(following, spec=PYTHON)
        ):
            yield from _defined(source, statement=statement)


def _chunks(found: Iterable[Definition]) -> Iterator[bytes]:
    for definition in found:
        for chunk in definition.chunks:
            yield from source_chunks(definition.name, data=chunk)


def _named(definition: Definition) -> str:
    return definition.name


def definition_digests(
    source: bytes,
    *,
    root: Node,
) -> Iterator[tuple[str, Digest]]:
    parts = definitions(source, root=root) ^ grouped(by=_named)
    for name, found in parts.items():
        yield name, chunks_digest(_chunks(found))
