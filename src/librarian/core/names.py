from typing import Final, final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.consumers import related
from std.record import record
from tree_sitter import Node

from librarian.core.languages import (
    RUST,
    LanguageSpec,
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
            for call in source.sites.calls
            if call.type == "macro_invocation"
            if (name := callee(call, spec=RUST)) is not None
        )
    )


type Owned = FrozenOrderedDict[SymbolId, FrozenOrderedSet[str]]


def references(parsed: ParsedSource) -> Owned:
    pairs = (
        (parsed.owners.owner(node), name)
        for node in parsed.sites.calls
        if (name := callee_name(node, spec=parsed.spec))
    )
    return FrozenOrderedDict.of(pairs ^ related())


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


def name_facts(parsed: ParsedSource) -> NameFacts:
    literals = (
        (parsed.owners.owner(node), value)
        for node in parsed.sites.literals
        if (value := _literal(node))
    ) ^ related()
    readers = FrozenOrderedSet(
        owner
        for node in parsed.sites.identifiers
        if text(node) in POSITION_SOURCES
        and (owner := parsed.owners.owner(node)) != parsed.owners.toplevel
    )
    return NameFacts(
        references=references(parsed),
        literals=FrozenOrderedDict.of(literals),
        position_readers=readers,
    )
