from enum import StrEnum, auto
from functools import cache, partial
from itertools import accumulate, chain, repeat, takewhile
from typing import Final, assert_never, final, override
lazy from collections.abc import Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    grouped,
)
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSet

from librarian.core.declarations import Misdeclared, product_inputs
from librarian.core.declared_reads import declared_data_paths
from librarian.core.edges import Evidence, Site
from librarian.core.holds import (
    Aspect,
    PositionFact,
    Read,
    ReadFact,
    read_facts,
    written,
)
from librarian.core.keys import without_names
from librarian.core.probes import Listing, Presence, lookup_presences
from librarian.core.reaches import Keyed, keyed_units
from librarian.core.recordings import CaseRecording
from librarian.core.settings import LOCKFILES, Setting
from librarian.core.symbols import SymbolId
from librarian.core.tree import Directory, RepoPath
lazy from librarian.core.declarations import BuildAction, Product, Target
lazy from librarian.core.edges import Edge
lazy from librarian.core.holds import Commit, Hold, HoldId, ReadFacts
lazy from librarian.core.keys import Key, Pins, Snapshot
lazy from librarian.core.outcomes import Noted
lazy from librarian.core.probes import Lookup
lazy from librarian.core.reaches import UnitKey, Unkeyable
lazy from librarian.core.recordings import Recording
lazy from librarian.core.units import Unit


class DependencyKind(StrEnum):
    READ = auto()
    ANALYZER_SETTING = auto()
    LOCK = auto()
    POSITION = auto()
    LOOKUP = auto()
    LOOKUP_SCOPE = auto()
    COVERED_BY = auto()
    SYMBOL = auto()
    IMPORT = auto()
    LOCATED_IN = auto()
    DECLARED_READ = auto()
    BUILD_INPUT = auto()
    PRODUCED_BY = auto()
    CONSUMES = auto()
    VERIFIES = auto()
    OBSERVED_READ = auto()
    OBSERVED_EXECUTION = auto()
    HOLD_READ = auto()
    HOLD_WRITE = auto()
    BLOCKED = auto()


class Source(StrEnum):
    KEY_PLAN = auto()
    IMPORT_RESOLUTION = auto()
    DECLARATION = auto()
    DECLARED_DATA = auto()
    LOCATION = auto()
    ACTIVE_HOLD = auto()


class Resolution(StrEnum):
    RESOLVED = auto()
    UNRESOLVED = auto()


class Direction(StrEnum):
    INPUTS = auto()
    CONSUMERS = auto()


@final
@record
class KeyInput:
    request: Read | Lookup
    digest: Key

    @override
    def __hash__(self) -> int:
        return hash(self.digest)


@final
@record
class Execution:
    commit: Commit
    case: str | None


@final
@record
class Unresolved:
    reason: Unkeyable


type Node = (
    RepoPath | SymbolId | Setting | Unit | BuildAction | HoldId | Unresolved
)


@final
@record
class AspectLink:
    kind: DependencyKind
    aspect: Aspect


@final
@record
class LookupLink:
    presence: Presence


@cache
def _aspect(*, kind: DependencyKind, aspect: Aspect) -> AspectLink:
    return AspectLink(kind=kind, aspect=aspect)


@cache
def _lookup(*, presence: Presence) -> LookupLink:
    return LookupLink(presence=presence)


type Relationship = DependencyKind | AspectLink | LookupLink


@final
@record
class Dependency:
    consumer: Node
    input: Node
    relationship: Relationship
    evidence: KeyInput | Edge | Execution | Source
    resolution: Resolution = Resolution.RESOLVED

    @property
    def kind(self) -> DependencyKind:
        match link := self.relationship:
            case AspectLink(kind=kind):
                return kind
            case LookupLink():
                return DependencyKind.LOOKUP
            case _:
                return link

    @property
    def aspect(self) -> Aspect | None:
        match self.relationship:
            case AspectLink(aspect=aspect):
                return aspect
            case LookupLink():
                return Aspect.PRESENCE
            case _:
                return None


@final
@record
class Annotations:
    outcomes: FrozenOrderedDict[Key, Noted] = FrozenOrderedDict()
    holds: FrozenList[Hold] = FrozenList()
    recordings: FrozenList[Recording] = FrozenList()


NO_ANNOTATIONS: Final = Annotations()


@final
@record
class DependencyGraph:
    context: Pins
    keyed: Keyed
    keys: FrozenOrderedDict[Unit, UnitKey]
    edges: FrozenOrderedSet[Dependency]
    annotations: Annotations
    declaration_error: Misdeclared | None
    by_consumer: FrozenOrderedDict[Node, FrozenList[Dependency]]
    by_input: FrozenOrderedDict[Node, FrozenList[Dependency]]

    def inputs(self, node: Node) -> OrderedSet[Dependency]:
        return FrozenOrderedSet(self.by_consumer.get(node, ()))

    def consumers(self, node: Node) -> OrderedSet[Dependency]:
        return FrozenOrderedSet(self.by_input.get(node, ()))

    def walk(
        self, start: Node, *, direction: Direction
    ) -> Iterator[Dependency]:
        index = (
            self.by_consumer if direction is Direction.INPUTS else self.by_input
        )
        initial = _Walk(
            seen=FrozenOrderedSet((start,)),
            edges=FrozenOrderedSet(index.get(start, ())),
        )
        steps = accumulate(
            repeat(index, len(index)),
            partial(_advance, direction=direction),
            initial=initial,
        )
        return chain.from_iterable(
            step.edges for step in takewhile(_has_edges, steps)
        )


@final
@record
class _Walk:
    seen: FrozenOrderedSet[Node]
    edges: FrozenOrderedSet[Dependency]


def _has_edges(step: _Walk) -> bool:
    return bool(step.edges)


def _advance(
    step: _Walk,
    index: OrderedMapping[Node, FrozenList[Dependency]],
    *,
    direction: Direction,
) -> _Walk:
    new = (
        FrozenOrderedSet(
            edge.input if direction is Direction.INPUTS else edge.consumer
            for edge in step.edges
        )
        - step.seen
    )
    return _Walk(
        seen=step.seen | new,
        edges=FrozenOrderedSet(
            edge for node in new for edge in index.get(node, ())
        ),
    )


NO_KEYS: Final = Keyed(
    scopes=FrozenOrderedDict(),
    found=FrozenOrderedDict(),
    digests=FrozenOrderedDict(),
    covered=FrozenOrderedDict(),
    tested=FrozenOrderedDict(),
    keys=FrozenOrderedDict(),
)


def _read_kind(target: RepoPath | SymbolId | Setting) -> DependencyKind:
    if isinstance(target, Setting) and target.file.path.name in LOCKFILES:
        return DependencyKind.LOCK
    return DependencyKind.READ


def _read_edge(
    unit: Unit, fact: ReadFact | PositionFact, *, evidence: KeyInput
) -> Dependency:
    match fact:
        case ReadFact(target=target, aspect=aspect):
            return Dependency(
                consumer=unit,
                input=target,
                relationship=_aspect(kind=_read_kind(target), aspect=aspect),
                evidence=evidence,
            )
        case PositionFact(symbol=symbol):
            return Dependency(
                consumer=unit,
                input=symbol,
                relationship=_aspect(
                    kind=DependencyKind.POSITION, aspect=Aspect.BODY
                ),
                evidence=evidence,
            )
        case _:
            assert_never(fact)


def _key_inputs(
    unit: Unit,
    *,
    evidence: KeyInput,
    reads: OrderedMapping[Read, ReadFacts],
    lookups: OrderedMapping[Lookup, FrozenOrderedDict[RepoPath, Presence]],
) -> Iterator[Dependency]:
    match evidence.request:
        case Read() as read:
            yield from (
                _read_edge(unit, fact, evidence=evidence)
                for fact in reads.get(read, FrozenOrderedDict())
            )
        case lookup:
            if isinstance(lookup, Listing):
                yield Dependency(
                    consumer=unit,
                    input=lookup.directory,
                    relationship=_aspect(
                        kind=DependencyKind.LOOKUP_SCOPE, aspect=Aspect.PRESENCE
                    ),
                    evidence=Source.KEY_PLAN,
                )
            yield from (
                Dependency(
                    consumer=unit,
                    input=path,
                    relationship=_lookup(presence=presence),
                    evidence=evidence,
                )
                for path, presence in lookups.get(
                    lookup, FrozenOrderedDict()
                ).items()
            )


def _unit_edges(keyed: Keyed, *, snapshot: Snapshot) -> Iterator[Dependency]:
    reads = read_facts(
        (read for read in keyed.digests if isinstance(read, Read)),
        snapshot=snapshot,
    )
    lookups = lookup_presences(
        (lookup for lookup in keyed.digests if not isinstance(lookup, Read)),
        snapshot=snapshot,
    )
    for unit, found in keyed.found.items():
        if not isinstance(found, FrozenList):
            continue
        yield from chain.from_iterable(
            _key_inputs(
                unit,
                evidence=KeyInput(request=request, digest=digest),
                reads=reads,
                lookups=lookups,
            )
            for request in found
            if (digest := keyed.digests.get(request)) is not None
        )
    yield from (
        Dependency(
            consumer=unit,
            input=setting.target,
            relationship=_aspect(
                kind=DependencyKind.ANALYZER_SETTING, aspect=Aspect.BODY
            ),
            evidence=Source.KEY_PLAN,
        )
        for unit, scope in keyed.scopes.items()
        for setting in scope.inputs.settings
    )
    yield from (
        Dependency(
            consumer=unit,
            input=test,
            relationship=DependencyKind.COVERED_BY,
            evidence=Source.KEY_PLAN,
        )
        for unit, tests in keyed.covered.items()
        for test in tests
    )


def _blocked(keys: OrderedMapping[Unit, UnitKey]) -> Iterator[Dependency]:
    yield from (
        Dependency(
            consumer=unit,
            input=Unresolved(reason=problem),
            relationship=DependencyKind.BLOCKED,
            evidence=Source.KEY_PLAN,
            resolution=Resolution.UNRESOLVED,
        )
        for unit, problem in keys.items()
        if not isinstance(problem, str)
    )


def _symbols(snapshot: Snapshot) -> Iterator[Dependency]:
    graph = snapshot.graph
    yield from (
        Dependency(
            consumer=edge.src,
            input=edge.dst,
            relationship=_aspect(
                kind=DependencyKind.SYMBOL,
                aspect=Aspect.SIGNATURE
                if edge.site is Site.SIGNATURE
                else Aspect.BODY,
            ),
            evidence=edge,
            resolution=Resolution.UNRESOLVED
            if edge.evidence is Evidence.NAME
            or edge.src not in graph.by_id
            or edge.dst not in graph.by_id
            else Resolution.RESOLVED,
        )
        for edge in chain(
            chain.from_iterable(graph.uses.values()), snapshot.name_edges
        )
    )
    yield from (
        Dependency(
            consumer=owner,
            input=path,
            relationship=_aspect(
                kind=DependencyKind.IMPORT, aspect=Aspect.PRESENCE
            ),
            evidence=Source.IMPORT_RESOLUTION,
            resolution=Resolution.RESOLVED
            if path in snapshot.files
            else Resolution.UNRESOLVED,
        )
        for owner in graph.files.owners()
        for path in graph.files.targets(owner)
    )


def _present(target: Target | Setting, *, snapshot: Snapshot) -> bool:
    match target:
        case SymbolId():
            return target in snapshot.graph.by_id
        case Setting():
            return snapshot.graph.configs.digest_of(target) is not None
        case RepoPath():
            return target in snapshot.files or isinstance(
                snapshot.tree.nodes.get(target), Directory
            )
        case _:
            assert_never(target)


def _declarations(snapshot: Snapshot) -> Iterator[Dependency]:
    declared = snapshot.declarations.reads
    named = declared_data_paths(snapshot)
    for source, reads in (
        (Source.DECLARATION, declared),
        (Source.DECLARED_DATA, named),
    ):
        yield from (
            Dependency(
                consumer=owner,
                input=target,
                relationship=_aspect(
                    kind=DependencyKind.DECLARED_READ, aspect=Aspect.BODY
                ),
                evidence=source,
                resolution=Resolution.RESOLVED
                if owner in snapshot.graph.by_id
                and _present(target, snapshot=snapshot)
                else Resolution.UNRESOLVED,
            )
            for owner, targets in reads.items()
            for target in targets
        )


def _product_edges(
    product: Product, *, snapshot: Snapshot
) -> Iterator[Dependency]:
    artifact = product.artifact
    available = artifact in snapshot.files
    yield Dependency(
        consumer=artifact,
        input=product.producer,
        relationship=_aspect(
            kind=DependencyKind.PRODUCED_BY, aspect=Aspect.BODY
        ),
        evidence=Source.DECLARATION,
        resolution=Resolution.RESOLVED if available else Resolution.UNRESOLVED,
    )
    yield from (
        Dependency(
            consumer=product.producer,
            input=path,
            relationship=_aspect(
                kind=DependencyKind.BUILD_INPUT, aspect=Aspect.BODY
            ),
            evidence=Source.DECLARATION,
            resolution=Resolution.RESOLVED
            if _present(path, snapshot=snapshot)
            else Resolution.UNRESOLVED,
        )
        for named in product.inputs
        for path in product_inputs(
            named, tree=snapshot.tree, files=snapshot.files
        )
    )
    yield from (
        Dependency(
            consumer=consumer,
            input=artifact,
            relationship=_aspect(kind=kind, aspect=Aspect.BODY),
            evidence=Source.DECLARATION,
            resolution=Resolution.RESOLVED
            if available and _present(consumer, snapshot=snapshot)
            else Resolution.UNRESOLVED,
        )
        for kind, consumers in (
            (DependencyKind.CONSUMES, product.consumers),
            (DependencyKind.VERIFIES, product.verifies),
        )
        for consumer in consumers
    )


def _observed(recording: Recording) -> Iterator[Dependency]:
    for each in (recording.module, *recording.cases):
        owner, case = (
            (each.test, each.case)
            if isinstance(each, CaseRecording)
            else (each.path, None)
        )
        evidence = Execution(commit=recording.commit, case=case)
        yield from (
            Dependency(
                consumer=owner,
                input=path,
                relationship=DependencyKind.OBSERVED_READ,
                evidence=evidence,
            )
            for path in each.opened
        )
        yield from (
            Dependency(
                consumer=owner,
                input=symbol,
                relationship=DependencyKind.OBSERVED_EXECUTION,
                evidence=evidence,
            )
            for symbol in each.symbols
        )


def _held(holds: Iterable[Hold], *, snapshot: Snapshot) -> Iterator[Dependency]:
    held = FrozenList(holds)
    reads = read_facts(
        (read for hold in held for read in hold.claim.reads), snapshot=snapshot
    )
    for hold in held:
        yield from (
            Dependency(
                consumer=hold.id,
                input=fact.target,
                relationship=_aspect(
                    kind=DependencyKind.HOLD_READ, aspect=fact.aspect
                ),
                evidence=Source.ACTIVE_HOLD,
            )
            for read in hold.claim.reads
            for fact in reads.get(read, FrozenOrderedDict())
            if isinstance(fact, ReadFact)
        )
        yield from (
            Dependency(
                consumer=hold.id,
                input=write.subject,
                relationship=_aspect(
                    kind=DependencyKind.HOLD_WRITE, aspect=write.aspect
                ),
                evidence=Source.ACTIVE_HOLD,
            )
            for write in written(
                hold.claim, tree=snapshot.tree, graph=snapshot.graph
            )
        )


def _located(nodes: Iterable[Node]) -> Iterator[Dependency]:
    yield from (
        Dependency(
            consumer=node,
            input=node.path if isinstance(node, SymbolId) else node.file.path,
            relationship=DependencyKind.LOCATED_IN,
            evidence=Source.LOCATION,
        )
        for node in FrozenOrderedSet(nodes)
        if isinstance(node, SymbolId | Setting)
    )


def _relationships(
    keyed: Keyed, *, snapshot: Snapshot, annotations: Annotations
) -> FrozenOrderedSet[Dependency]:
    products = snapshot.declarations.products
    build = () if isinstance(products, Misdeclared) else products
    observed = (
        edge for record in annotations.recordings for edge in _observed(record)
    )
    produced = (
        edge
        for product in build
        for edge in _product_edges(product, snapshot=snapshot)
    )
    return FrozenOrderedSet(
        chain(
            _unit_edges(keyed, snapshot=snapshot),
            _blocked(keyed.tested | keyed.keys),
            _symbols(snapshot),
            _declarations(snapshot),
            produced,
            observed,
            _held(annotations.holds, snapshot=snapshot),
        )
    )


def _consumer(edge: Dependency) -> Node:
    return edge.consumer


def _input(edge: Dependency) -> Node:
    return edge.input


def dependency_graph(
    units: Iterable[Unit],
    *,
    snapshot: Snapshot,
    annotations: Annotations = NO_ANNOTATIONS,
) -> DependencyGraph:
    static = without_names(snapshot)
    wanted = FrozenList(units)
    keyed = keyed_units(wanted, snapshot=static) if wanted else NO_KEYS
    edges = _relationships(keyed, snapshot=static, annotations=annotations)
    located = _located(
        chain(
            static.graph.by_id,
            (node for edge in edges for node in (edge.consumer, edge.input)),
        )
    )
    relationships = FrozenOrderedSet(chain(edges, located))
    products = static.declarations.products
    return DependencyGraph(
        context=static.pins,
        keyed=keyed,
        keys=keyed.tested | keyed.keys,
        edges=relationships,
        annotations=annotations,
        declaration_error=products
        if isinstance(products, Misdeclared)
        else None,
        by_consumer=grouped(relationships, by=_consumer),
        by_input=grouped(relationships, by=_input),
    )
