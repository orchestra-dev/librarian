from itertools import chain
from typing import final
lazy from collections.abc import Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.grouping import group
from librarian.core.implicit import NO_DISPATCH
from librarian.core.scip import (
    Bindings,
    Container,
    Declarations,
    Document,
    Names,
    Queries,
    Query,
    Referable,
    Resolver,
    Scope,
    Snapshot,
    Target,
    bindings,
    combined_types,
    container_for,
    declarations_of,
    holders,
    names_of,
    queries,
)
from librarian.core.symbols import SymbolId, SymbolKind
lazy from librarian.core.edges import Edge
lazy from librarian.core.implicit import Dispatch
lazy from librarian.core.scip import Classes, Use


@final
@record
class Facts:
    symbols: Bindings
    holding: FrozenOrderedSet[str]
    types: Declarations


@final
@record
class Source:
    doc: Document | None
    snapshot: Snapshot | None

    def bindings(self) -> Bindings:
        if self.doc is None:
            return Bindings(
                defined=FrozenOrderedDict(),
                aliases=FrozenList(),
                implementations=FrozenList(),
            )
        return bindings(self.doc, container=container_for(self.snapshot))

    def indexed(self) -> tuple[Document, Container] | None:
        if self.doc is None:
            return None
        container = container_for(self.snapshot)
        return (self.doc, container) if container is not None else None

    def dispatch(self) -> tuple[Dispatch, Names]:
        if found := self.indexed():
            doc, container = found
            return container.snapshot.dispatch, names_of(doc)
        return NO_DISPATCH, Names(
            defined=FrozenOrderedDict(), referenced=FrozenOrderedDict()
        )

    def queries(self) -> Queries:
        if found := self.indexed():
            doc, container = found
            return queries(doc, container=container, names=names_of(doc))
        return Queries(direct=FrozenList(), typed=FrozenList())


def _changed[K, V](
    before: OrderedMapping[K, V], after: OrderedMapping[K, V]
) -> Iterator[K]:
    return (
        key
        for key in before.keys() | after.keys()
        if before.get(key) != after.get(key)
    )


def _bases(classes: Classes) -> OrderedMapping[str, FrozenList[str]]:
    return FrozenOrderedDict(
        (name, FrozenList(bases)) for name, bases in classes.bases.items()
    )


def _changes(before: Scope, after: Scope) -> FrozenOrderedSet[str]:
    left, right = before.symbols, after.symbols
    return FrozenOrderedSet(
        chain(
            _changed(left.classes.defined, right.classes.defined),
            (module for module, _ in _changed(left.aliases, right.aliases)),
            _changed(_bases(left.classes), _bases(right.classes)),
            _changed(before.types.declared, after.types.declared),
            _changed(before.types.returns, after.types.returns),
            _changed(before.types.aliases, after.types.aliases),
        )
    )


def _implementations(
    symbols: Referable,
) -> OrderedMapping[str, FrozenOrderedSet[Edge]]:
    return group((str(edge.src.path), edge) for edge in symbols.implementations)


def _relations(symbols: Referable) -> OrderedMapping[str, FrozenList[Edge]]:
    return FrozenOrderedDict(
        (path, FrozenList(edges))
        for path, edges in _implementations(symbols).items()
    )


def _classes(symbols: Referable) -> OrderedSet[str]:
    return FrozenOrderedSet(
        key
        for key, target in symbols.classes.defined.items()
        if target.category is SymbolKind.CLASS
    )


def _holding(source: Source, *, classes: Classes) -> FrozenOrderedSet[str]:
    if source.snapshot is None or not source.snapshot.dispatch.aliases:
        return FrozenOrderedSet()
    return FrozenOrderedSet(
        holders(FrozenList((source.dispatch(),)), classes=classes)
    )


def _declarations(
    source: Source, *, classes: Classes, holding: OrderedSet[str]
) -> Declarations:
    dispatch, names = source.dispatch()
    return declarations_of(
        dispatch,
        resolver=Resolver(
            names=names, classes=classes, holding=FrozenOrderedSet(holding)
        ),
    )


@final
@record
class _Prior:
    symbols: Referable
    holding: FrozenOrderedSet[str]


def _supplied(
    documents: OrderedMapping[str, Source],
    *,
    cached: OrderedMapping[str, Facts],
    symbols: OrderedMapping[str, Bindings],
    current: Referable,
    previous: _Prior,
) -> Iterator[tuple[str, Facts]]:
    same_classes = _classes(current) == _classes(previous.symbols)
    held = FrozenOrderedDict(
        (
            path,
            known.holding
            if same_classes and (known := cached.get(path)) is not None
            else _holding(source, classes=current.classes),
        )
        for path, source in documents.items()
    )
    holding = FrozenOrderedSet(chain.from_iterable(held.values()))
    reusable = same_classes and holding == previous.holding
    return (
        (
            path,
            prior
            if reusable and (prior := cached.get(path)) is not None
            else Facts(
                symbols=found,
                holding=local,
                types=_declarations(
                    source, classes=current.classes, holding=holding
                ),
            ),
        )
        for path, source in documents.items()
        if (found := symbols.get(path)) is not None
        and (local := held.get(path)) is not None
    )


def _scope(symbols: Referable, *, facts: OrderedMapping[str, Facts]) -> Scope:
    return Scope(
        symbols=symbols,
        types=combined_types(FrozenList(fact.types for fact in facts.values())),
    )


@final
@record
class Resolution:
    facts: FrozenOrderedDict[str, Facts]
    scope: Scope
    changed: FrozenOrderedSet[str]
    relations: FrozenOrderedSet[str]

    @classmethod
    def of(
        cls,
        documents: OrderedMapping[str, Source],
        *,
        previous: OrderedMapping[str, Facts],
        edited: OrderedSet[str],
    ) -> Resolution:
        cached = FrozenOrderedDict(
            (path, facts)
            for path, facts in previous.items()
            if path not in edited and path in documents
        )
        symbols = FrozenOrderedDict(
            (
                path,
                known.symbols
                if (known := cached.get(path)) is not None
                else source.bindings(),
            )
            for path, source in documents.items()
        )
        current = Referable.of(FrozenList(symbols.values()))
        prior = Referable.of(
            FrozenList(fact.symbols for fact in previous.values())
        )
        facts = FrozenOrderedDict(
            _supplied(
                documents,
                cached=cached,
                symbols=symbols,
                current=current,
                previous=_Prior(
                    symbols=prior,
                    holding=FrozenOrderedSet(
                        key
                        for fact in previous.values()
                        for key in fact.holding
                    ),
                ),
            )
        )
        scope = _scope(current, facts=facts)
        return cls(
            facts=facts,
            scope=scope,
            changed=_changes(_scope(prior, facts=previous), scope)
            if previous
            else FrozenOrderedSet(),
            relations=FrozenOrderedSet(
                _changed(_relations(prior), _relations(current))
            ),
        )


type Owners = FrozenList[SymbolId]


@final
@record
class Answers:
    reads: FrozenOrderedSet[str]
    rows: FrozenList[tuple[Query, FrozenList[Target]]]

    @classmethod
    def of(cls, keys: OrderedSet[Query], *, scope: Scope) -> Answers:
        found = FrozenOrderedDict((key, scope.lookup(key)) for key in keys)
        return cls(
            reads=FrozenOrderedSet(
                key for search in found.values() for key in search.reads
            ),
            rows=FrozenList(
                (key, search.targets) for key, search in found.items()
            ),
        )

    def reusable(
        self, keys: OrderedSet[Query], *, changed: OrderedSet[str]
    ) -> bool:
        return self.reads.isdisjoint(changed) and keys == FrozenOrderedSet(
            key for key, _ in self.rows
        )


def questions(
    uses: OrderedSequence[Use],
) -> OrderedMapping[Owners, FrozenOrderedSet[Query]]:
    return group((use.owners, use.query) for use in uses)


def answered(
    uses: OrderedSequence[Use], *, answers: OrderedMapping[Owners, Answers]
) -> Iterator[Edge]:
    targets = FrozenOrderedDict(
        ((owners, key), values)
        for owners, found in answers.items()
        for key, values in found.rows
    )
    return (
        edge
        for use in uses
        for edge in use.edges(
            targets.get((use.owners, use.query), FrozenList())
        )
    )
