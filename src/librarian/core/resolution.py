from itertools import chain
from typing import Final, final
lazy from collections.abc import Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
)
from std.consumers import grouped, related
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.edges import Edge, Evidence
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
lazy from librarian.core.implicit import Dispatch
lazy from librarian.core.scip import Classes, Use


def _symbol_name(binding: tuple[str, Target]) -> str:
    name, _ = binding
    return name


@final
@record
class Facts:
    symbols: Bindings
    holding: FrozenOrderedSet[str]
    types: Declarations

    def provides(self) -> Iterator[str]:
        return chain(
            (key for key, _ in self.symbols.defined),
            self.symbols.crates,
            (alias.symbol for alias in self.symbols.aliases),
            (pair.implementer for pair in self.symbols.implementations),
            self.types.declared,
            self.types.iterated,
            self.types.aliases,
            self.types.returns,
        )

    def compatible(self, other: Facts, *, shared: OrderedSet[str]) -> bool:
        return (
            self.holding == other.holding
            and self.symbols.implementations == other.symbols.implementations
            and FrozenList.of(self.symbols.structural(shared))
            == FrozenList.of(other.symbols.structural(shared))
        )

    def changes(self, other: Facts) -> Iterator[str]:
        if self.symbols.defined != other.symbols.defined:
            yield from _changed(
                (self.symbols.defined ^ grouped(by=_symbol_name)),
                (other.symbols.defined ^ grouped(by=_symbol_name)),
            )
        yield from self.symbols.crates ^ other.symbols.crates
        if self.symbols.aliases != other.symbols.aliases:
            yield from (
                item.symbol
                for item in self.symbols.aliases + other.symbols.aliases
            )
        yield from _changed(self.types.declared, other.types.declared)
        yield from _changed(self.types.iterated, other.types.iterated)
        yield from _changed(self.types.returns, other.types.returns)
        yield from _changed(self.types.aliases, other.types.aliases)


EMPTY: Final = Facts(
    symbols=Bindings(), holding=FrozenOrderedSet(), types=Declarations()
)


@final
@record
class Source:
    doc: Document | None
    snapshot: Snapshot | None

    @classmethod
    def of(cls, doc: Document | None, *, snapshot: Snapshot | None) -> Source:
        return cls(
            doc=doc.aligned(snapshot) if doc is not None else None,
            snapshot=snapshot,
        )

    def bindings(self) -> Bindings:
        if self.doc is None:
            return Bindings()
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
    before: OrderedMapping[K, V],
    after: OrderedMapping[K, V],
) -> Iterator[K]:
    return (
        key
        for key in before.keys() | after.keys()
        if before.get(key) != after.get(key)
    )


def _bases(classes: Classes) -> OrderedMapping[str, FrozenList[str]]:
    return FrozenOrderedDict.of_pairs(
        (name, FrozenList.of(bases)) for name, bases in classes.bases.items()
    )


def _changes(before: Scope, after: Scope) -> FrozenOrderedSet[str]:
    left, right = before.symbols, after.symbols
    change = _changed(_bases(left.classes), _bases(right.classes))
    combined_changed = chain(
        _changed(left.classes.defined, right.classes.defined),
        _changed(left.competing, right.competing),
        left.crates ^ right.crates,
        (module for module, _ in _changed(left.aliases, right.aliases)),
        change,
        _changed(before.types.declared, after.types.declared),
        _changed(before.types.returns, after.types.returns),
        _changed(before.types.aliases, after.types.aliases),
    )
    return FrozenOrderedSet.of(combined_changed)


def _relations(
    edges: OrderedSequence[Edge],
) -> OrderedMapping[str, FrozenList[Edge]]:
    grouped = ((str(edge.src.path), edge) for edge in edges) ^ related()
    return FrozenOrderedDict.of_pairs(
        (path, FrozenList.of(found)) for path, found in grouped.items()
    )


def _holding(
    source: Source,
    *,
    classes: OrderedSet[str],
) -> FrozenOrderedSet[str]:
    if source.snapshot is None or not source.snapshot.dispatch.aliases:
        return FrozenOrderedSet()
    input_holders = holders(FrozenList(source.dispatch()), classes=classes)
    return FrozenOrderedSet.of(input_holders)


def _shared(symbols: OrderedMapping[str, Bindings]) -> Iterator[str]:
    for document in symbols.values():
        for pair in document.implementations:
            yield pair.implementer
            yield pair.implemented
        yield from (
            key
            for key, target in document.defined
            if target.category is SymbolKind.CLASS
        )


@final
@record
class Context:
    classes: FrozenOrderedSet[str]
    other_shared: FrozenOrderedSet[str]
    holding: FrozenOrderedSet[str]
    implementations: FrozenList[Edge]

    def facts(
        self,
        source: Source,
        *,
        symbols: Bindings,
        holding: OrderedSet[str],
    ) -> Facts:
        dispatch, names = source.dispatch()
        return Facts(
            symbols=symbols,
            holding=FrozenOrderedSet.of(holding),
            types=declarations_of(
                dispatch,
                resolver=Resolver(
                    names=names, classes=self.classes, holding=self.holding
                ),
            ),
        )


def scope_for(facts: OrderedMapping[str, Facts]) -> Scope:
    return Scope(
        symbols=Referable.of(
            FrozenList.of(fact.symbols for fact in facts.values())
        ),
        types=combined_types(
            FrozenList.of(fact.types for fact in facts.values())
        ),
    )


@final
@record
class Resolution:
    facts: FrozenOrderedDict[str, Facts]
    context: Context
    scope: Scope
    changed: FrozenOrderedSet[str]
    relations: FrozenOrderedSet[str]

    @classmethod
    def local(
        cls,
        documents: OrderedMapping[str, Source],
        *,
        previous: OrderedMapping[str, Facts],
        context: Context,
    ) -> Resolution | None:
        facts = FrozenOrderedDict.of_pairs(
            (
                path,
                context.facts(
                    source,
                    symbols=source.bindings(),
                    holding=_holding(source, classes=context.classes),
                ),
            )
            for path, source in documents.items()
        )
        pairs = FrozenList.of(
            (previous.get(path, EMPTY), facts.get(path, EMPTY))
            for path in previous.keys() | facts.keys()
        )
        shared = context.classes | context.other_shared
        if not all(
            before.compatible(after, shared=shared) for before, after in pairs
        ):
            return None
        return cls(
            facts=facts,
            context=context,
            scope=scope_for(facts),
            changed=FrozenOrderedSet.of(
                key for before, after in pairs for key in before.changes(after)
            ),
            relations=FrozenOrderedSet(),
        )


def in_path_order[T](
    path_names: OrderedSet[str],
    values: OrderedMapping[str, T],
) -> Iterator[tuple[str, T]]:
    return (
        (path, found)
        for path in path_names
        if (found := values.get(path)) is not None
    )


def _held(
    cached: OrderedMapping[str, Facts],
    *,
    edited: OrderedMapping[str, FrozenOrderedSet[str]],
) -> FrozenOrderedSet[str]:
    combined = chain(
        (fact.holding for fact in cached.values()), edited.values()
    )
    flattened = chain.from_iterable(combined)
    return FrozenOrderedSet.of(flattened)


@final
@record
class SharedScope:
    prior: Scope
    current: Referable
    symbols: FrozenOrderedDict[str, Bindings]
    classes: FrozenOrderedSet[str]
    cached: FrozenOrderedDict[str, Facts]
    edited_holding: FrozenOrderedDict[str, FrozenOrderedSet[str]]

    @classmethod
    def of(
        cls,
        path_names: OrderedSet[str],
        *,
        previous: OrderedMapping[str, Facts],
        edited: OrderedMapping[str, Source],
    ) -> SharedScope:
        cached = FrozenOrderedDict.of_pairs(
            (path, fact)
            for path, fact in previous.items()
            if path in path_names and path not in edited
        )
        defined = FrozenOrderedDict.of_pairs(
            (path, fact.symbols) for path, fact in cached.items()
        ) | FrozenOrderedDict.of_pairs(
            (path, source.bindings()) for path, source in edited.items()
        )
        symbols = FrozenOrderedDict.of_pairs(in_path_order(path_names, defined))
        items_values = FrozenList.of(symbols.values())
        current = Referable.of(items_values)
        prior = scope_for(previous)
        classes = FrozenOrderedSet.of(current.classes.names())
        held = FrozenOrderedDict.of_pairs(
            (path, _holding(source, classes=classes))
            for path, source in edited.items()
        )
        reusable = classes == FrozenOrderedSet.of(
            prior.symbols.classes.names()
        ) and _held(cached, edited=held) == FrozenOrderedSet.of(
            key for fact in previous.values() for key in fact.holding
        )
        return cls(
            prior=prior,
            current=current,
            symbols=symbols,
            classes=classes,
            cached=cached if reusable else FrozenOrderedDict(),
            edited_holding=held,
        )

    def required(self) -> OrderedSet[str]:
        return self.symbols.keys() - self.cached.keys()

    def resolve(self, documents: OrderedMapping[str, Source]) -> Resolution:
        held = self.edited_holding | FrozenOrderedDict.of_pairs(
            (path, _holding(source, classes=self.classes))
            for path, source in documents.items()
            if path not in self.edited_holding
        )
        context = Context(
            classes=self.classes,
            other_shared=FrozenOrderedSet.of(_shared(self.symbols))
            - self.classes,
            holding=_held(self.cached, edited=held),
            implementations=self.current.implementations,
        )
        supplied = self.cached | FrozenOrderedDict.of_pairs(
            (path, context.facts(source, symbols=symbols, holding=local))
            for path, source in documents.items()
            if (symbols := self.symbols.get(path)) is not None
            and (local := held.get(path)) is not None
        )
        input_in_path_order = in_path_order(self.symbols.keys(), supplied)
        facts = FrozenOrderedDict.of_pairs(input_in_path_order)
        scope = Scope(
            symbols=self.current,
            types=combined_types(
                FrozenList.of(fact.types for fact in facts.values())
            ),
        )
        change = _changed(
            _relations(self.prior.symbols.implementations),
            _relations(self.current.implementations),
        )
        return Resolution(
            facts=facts,
            context=context,
            scope=scope,
            changed=_changes(self.prior, scope),
            relations=FrozenOrderedSet.of(change),
        )


type Owners = FrozenList[SymbolId]


@final
@record
class Answers:
    reads: FrozenOrderedSet[str]
    rows: FrozenList[tuple[Query, FrozenList[Target]]]
    evidence: Evidence

    @classmethod
    def of(cls, keys: OrderedSet[Query], *, scope: Scope) -> Answers:
        found = FrozenOrderedDict.of_pairs(
            (key, scope.lookup(key)) for key in keys
        )
        return cls(
            reads=FrozenOrderedSet.of(
                key for search in found.values() for key in search.reads
            ),
            rows=FrozenList.of(
                (key, search.targets) for key, search in found.items()
            ),
            evidence=Evidence.NAME
            if any(
                search.evidence is Evidence.NAME for search in found.values()
            )
            else Evidence.SCIP,
        )

    def reusable(
        self,
        keys: OrderedSet[Query],
        *,
        changed: OrderedSet[str],
    ) -> bool:
        return self.reads.isdisjoint(changed) and keys == FrozenOrderedSet.of(
            key for key, _ in self.rows
        )


def questions(
    uses: OrderedSequence[Use],
) -> OrderedMapping[Owners, FrozenOrderedSet[Query]]:
    return ((use.owners, use.query) for use in uses) ^ related()


def answered(
    uses: OrderedSequence[Use],
    *,
    answers: OrderedMapping[Owners, Answers],
) -> Iterator[Edge]:
    targets = FrozenOrderedDict.of_pairs(
        ((owners, key), values)
        for owners, found in answers.items()
        for key, values in found.rows
    )
    missing = FrozenList[Target]()
    return (
        edge
        for use in uses
        for edge in use.edges(targets.get((use.owners, use.query), missing))
    )
