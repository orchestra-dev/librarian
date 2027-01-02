from json import dumps
from operator import attrgetter
from typing import final
lazy from collections.abc import Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
)
from std.consumers import grouped
from std.record import record
lazy from std.collections import OrderedSequence

from librarian.core.components import merkle
from librarian.core.digests import content_digest
from librarian.core.symbols import body_of, kind_of, signature_of
lazy from librarian.core.digests import Digest
lazy from librarian.core.edges import Edge
lazy from librarian.core.selection import Graph
lazy from librarian.core.symbols import Symbol, SymbolId


@final
@record
class Definition:
    version: Digest
    declarations: FrozenList[Symbol]
    references: FrozenList[Edge]

    @property
    def name(self) -> SymbolId:
        return next(iter(self.declarations)).id


def _name(symbol: Symbol) -> SymbolId:
    return symbol.id


def _local(
    name: SymbolId,
    *,
    declarations: OrderedSequence[Symbol],
    references: OrderedSequence[Edge],
) -> str:
    return dumps(
        (
            str(name),
            FrozenList.of(
                (kind_of(s), signature_of(s), body_of(s)) for s in declarations
            ),
            FrozenList.of(
                (str(e.dst), e.kind, e.site, e.evidence, str(e.path))
                for e in references
            ),
        ),
        separators=(",", ":"),
    )


def ordered_edges(edges: Iterable[Edge]) -> FrozenList[Edge]:
    ordered_edges = sorted(
        edges,
        key=attrgetter("src", "dst", "kind", "site", "evidence", "path"),
    )
    return FrozenList.of(ordered_edges)


def definitions(graph: Graph) -> Iterator[Definition]:
    declared = graph.symbols ^ grouped(by=_name)
    references = FrozenOrderedDict.of_pairs(
        (name, ordered_edges(graph.uses.get(name, ())))
        for name in sorted(declared)
    )
    links = FrozenOrderedDict.of_pairs(
        (
            name,
            FrozenOrderedSet.of(
                edge.dst for edge in edges if edge.dst in declared
            ),
        )
        for name, edges in references.items()
    )
    groups = merkle(
        FrozenList.of(links),
        edges=links,
        owns=FrozenOrderedDict.of_pairs(
            (
                name,
                _local(
                    name,
                    declarations=symbols,
                    references=edges,
                ),
            )
            for name, symbols in declared.items()
            if (edges := references.get(name)) is not None
        ),
    )
    return (
        Definition(
            version=content_digest(dumps((group, str(name))).encode()),
            declarations=symbols,
            references=edges,
        )
        for name, edges in references.items()
        if (group := groups.get(name)) is not None
        and (symbols := declared.get(name)) is not None
    )
