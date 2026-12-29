from typing import Final, final
lazy from collections.abc import Iterable

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
from tree_sitter import Node

from librarian.core.grouping import group
from librarian.core.languages import (
    RUST,
    LanguageSpec,
    preorder,
    rust_macro_invocations,
    text,
)
from librarian.core.symbols import Position, start_of
lazy from librarian.core.symbols import ParsedSource, SymbolId

CONTENTS: Final = FrozenOrderedSet(("string_content", "string_fragment"))
POSITION_SOURCES: Final = FrozenOrderedSet((
    "inspect",
    "traceback",
    "warnings",
    "logging",
    "_getframe",
    "__code__",
    "co_firstlineno",
    "f_lineno",
))
SUBSTITUTIONS: Final = FrozenOrderedSet((
    "interpolation",
    "template_substitution",
))


def _final(node: Node | None, *, spec: LanguageSpec) -> Node | None:
    match node:
        case Node(type=kind) if kind in spec.member_fields:
            field = spec.member_fields.get(kind, "")
            return _final(node.child_by_field_name(field), spec=spec)
        case _:
            return node


def callee(call: Node, *, spec: LanguageSpec) -> Node | None:
    field = spec.call_fields.get(call.type, "")
    found = _final(call.child_by_field_name(field), spec=spec)
    if found is None or found.type not in spec.identifier_types:
        return None
    return found


def callee_name(call: Node, *, spec: LanguageSpec) -> str | None:
    found = callee(call, spec=spec)
    return spec.symbol_name(found, owner=call) if found is not None else None


def macro_sites(source: ParsedSource | None) -> FrozenList[Position]:
    if source is None or source.spec is not RUST:
        return FrozenList()
    return FrozenList(
        sorted(
            start_of(name)
            for call in rust_macro_invocations(source.root)
            if (name := callee(call, spec=RUST)) is not None
        )
    )


type Owned = FrozenOrderedDict[SymbolId, FrozenOrderedSet[str]]


def _calls(nodes: Iterable[Node], *, source: ParsedSource) -> Owned:
    spec = source.spec
    pairs = (
        (source.owners.owner(node), name)
        for node in nodes
        if node.type in spec.call_fields
        and (name := callee_name(node, spec=spec))
    )
    return FrozenOrderedDict.of(group(pairs))


def references(parsed: ParsedSource) -> Owned:
    return _calls(preorder(parsed.root), source=parsed)


def _literal(node: Node) -> str | None:
    if any(child.type in SUBSTITUTIONS for child in node.children):
        return None
    found = "".join(
        text(child) for child in node.children if child.type in CONTENTS
    )
    return found if found.split() == [found] else None


@final
@record
class NameFacts:
    references: Owned
    literals: Owned
    position_readers: FrozenOrderedSet[SymbolId]


def _reads_position(node: Node, *, spec: LanguageSpec) -> bool:
    return node.type in spec.identifier_types and text(node) in POSITION_SOURCES


def name_facts(parsed: ParsedSource) -> NameFacts:
    spec = parsed.spec
    kinds = spec.identifier_types | spec.literal_types | spec.call_fields.keys()
    nodes = FrozenList(
        node for node in preorder(parsed.root) if node.type in kinds
    )
    literals = group(
        (parsed.owners.owner(node), value)
        for node in nodes
        if node.type in spec.literal_types and (value := _literal(node))
    )
    readers = FrozenOrderedSet(
        owner
        for node in nodes
        if _reads_position(node, spec=spec)
        and (owner := parsed.owners.owner(node)) != parsed.owners.toplevel
    )
    return NameFacts(
        references=_calls(nodes, source=parsed),
        literals=FrozenOrderedDict.of(literals),
        position_readers=readers,
    )
