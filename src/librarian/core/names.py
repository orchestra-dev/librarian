from functools import partial
from typing import Final
lazy from collections.abc import Callable

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from tree_sitter import Node
lazy from std.collections import OrderedSet

from librarian.core.grouping import group
from librarian.core.languages import LanguageSpec, preorder, text
from librarian.core.symbols import (
    TOPLEVEL,
    SymbolId,
    declarations,
    innermost,
    start_of,
)
lazy from librarian.core.symbols import ParsedSource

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
    return text(found) if found is not None else None


type Owned = FrozenOrderedDict[SymbolId, FrozenOrderedSet[str]]


def _owned(
    parsed: ParsedSource,
    *,
    found: Callable[[Node], str | None],
) -> Owned:
    symbols = declarations(FrozenList(parsed.symbols.values()))
    toplevel = SymbolId(path=parsed.path, qualname=TOPLEVEL)
    return FrozenOrderedDict.of(
        group(
            FrozenList(
                (owner.id if owner else toplevel, value)
                for node in preorder(parsed.root)
                if (value := found(node))
                for owner in (innermost(symbols, position=start_of(node)),)
            )
        )
    )


def _called(node: Node, *, spec: LanguageSpec) -> str | None:
    if node.type not in spec.call_fields:
        return None
    return callee_name(node, spec=spec)


def references(parsed: ParsedSource) -> Owned:
    return _owned(parsed, found=partial(_called, spec=parsed.spec))


def _literal(node: Node, *, spec: LanguageSpec) -> str | None:
    if node.type not in spec.literal_types:
        return None
    kinds = FrozenOrderedSet(child.type for child in node.children)
    if not kinds.isdisjoint(SUBSTITUTIONS):
        return None
    found = "".join(
        text(child) for child in node.children if child.type in CONTENTS
    )
    return found if found.split() == [found] else None


def literals(parsed: ParsedSource) -> Owned:
    return _owned(parsed, found=partial(_literal, spec=parsed.spec))


def _position_source(node: Node, *, spec: LanguageSpec) -> str | None:
    if node.type not in spec.identifier_types:
        return None
    found = text(node)
    return found if found in POSITION_SOURCES else None


def position_readers(parsed: ParsedSource) -> OrderedSet[SymbolId]:
    toplevel = SymbolId(path=parsed.path, qualname=TOPLEVEL)
    found = _owned(parsed, found=partial(_position_source, spec=parsed.spec))
    return FrozenOrderedSet(src for src in found if src != toplevel)
