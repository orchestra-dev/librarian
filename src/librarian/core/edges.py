from enum import StrEnum, auto
from operator import attrgetter
from typing import Final, assert_never, final

from std.collections import FrozenList, FrozenOrderedSet, OrderedSequence
from std.record import record

from librarian.core.symbols import (
    Alias,
    Class,
    Constant,
    Contract,
    File,
    Function,
    TopLevel,
)
lazy from librarian.core.symbols import Symbol, SymbolId
lazy from librarian.core.tree import RepoPath


class EdgeKind(StrEnum):
    CALL = auto()
    TYPE = auto()
    MEMBER = auto()
    IMPLEMENTS = auto()
    REF = auto()

    @property
    def identifies_target(self) -> bool:
        return self is not EdgeKind.MEMBER


ALL_KINDS: Final = FrozenOrderedSet.of(EdgeKind)


class Site(StrEnum):
    SIGNATURE = auto()
    BODY = auto()


ALL_SITES: Final = FrozenOrderedSet.of(Site)


class Evidence(StrEnum):
    SCIP = auto()
    NAME = auto()
    FIXTURE = auto()


@final
@record
class Edge:
    src: SymbolId
    dst: SymbolId
    kind: EdgeKind
    path: RepoPath
    evidence: Evidence = Evidence.SCIP
    site: Site = Site.SIGNATURE


def kind_for_target(target: Symbol | None) -> EdgeKind:
    match target:
        case Function():
            return EdgeKind.CALL
        case Contract(id=key) if key.rust_macro:
            return EdgeKind.CALL
        case Class() | Contract() | Alias():
            return EdgeKind.TYPE
        case Constant() | TopLevel() | File() | None:
            return EdgeKind.REF
        case _:
            assert_never(target)


def of_kinds(
    edges: OrderedSequence[Edge],
    *,
    kinds: OrderedSequence[EdgeKind] | None,
) -> FrozenList[Edge]:
    wanted = FrozenOrderedSet.of(kinds) if kinds is not None else None
    ordered = sorted(
        (edge for edge in edges if wanted is None or edge.kind in wanted),
        key=attrgetter("src", "dst", "kind"),
    )
    return FrozenList.of(ordered)
