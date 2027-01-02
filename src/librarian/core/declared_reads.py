from functools import cache, cached_property, reduce
from itertools import accumulate, repeat
from typing import assert_never, final
lazy from collections.abc import Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSet

from librarian.core.closures import (
    Closures,
    SymbolOrder,
    by_path,
    closure,
    fixed_point,
    members,
    own,
)
from librarian.core.declarations import AlwaysRuns, Misdeclared
from librarian.core.indexers import expected_index_input
from librarian.core.symbols import NO_CODE, TOPLEVEL, SymbolId, TopLevel
from librarian.core.tree import (
    SEPARATOR,
    Directory,
    File,
    RepoPath,
    normalized,
    parse_path,
)
lazy from librarian.core.declarations import Declarations, Target
lazy from librarian.core.holds import Aspect, Read
lazy from librarian.core.keys import Snapshot
lazy from librarian.core.probes import (
    LOCK_NAMES,
    ImportProbes,
    Probe,
    config_probe,
)
lazy from librarian.core.selection import (
    Closure,
    Defines,
    Exactly,
    Followed,
    One,
    Reached,
    Selection,
    Under,
    Union,
    Uses,
    preceding,
    relation_links,
    seeded,
    select,
    stored_ids,
    symbols_of,
)
lazy from librarian.core.units import NamedTest, Subject, TestCase


def always_runs(
    subject: Subject,
    *,
    declarations: Declarations,
) -> AlwaysRuns | None:
    always = declarations.always
    match subject:
        case TestCase(test=test) if test.id in always:
            return AlwaysRuns(test=test.id)
        case NamedTest(file=file) if any(
            each.path == file.path for each in always
        ):
            return AlwaysRuns(test=file.path)
        case _:
            return None


def _found(target: Target, *, snapshot: Snapshot) -> bool:
    match target:
        case SymbolId():
            return target in snapshot.graph.by_id
        case _:
            return target in snapshot.tree.nodes


def misdeclared(snapshot: Snapshot) -> Misdeclared | None:
    declared = snapshot.declarations
    entries = (
        *declared.data,
        *declared.reads,
        *(target for each in declared.reads.values() for target in each),
        *declared.always,
    )
    return next(
        (
            Misdeclared(entry=str(each), reason="not in the checkout")
            for each in entries
            if not _found(each, snapshot=snapshot)
        ),
        None,
    )


def _node_read(node: Directory | File) -> Read:
    match node:
        case Directory():
            return Read(selection=Under(directory=node), aspect=Aspect.BODY)
        case File():
            return Read(selection=Exactly(file=node), aspect=Aspect.BODY)
        case _:
            assert_never(node)


def _seeds(target: Target, *, snapshot: Snapshot) -> FrozenList[Selection]:
    graph = snapshot.graph
    match target:
        case SymbolId():
            found = graph.by_id.get(target)
            return FrozenList.of(
                (One(symbol=found),) if found is not None else ()
            )
        case _:
            node = snapshot.tree.nodes.get(target)
            match node:
                case File() if target in graph.defines:
                    return FrozenList(Defines(of=Exactly(file=node)))
                case _:
                    pass
            return FrozenList()


def _target_seeds(
    targets: OrderedSet[Target],
    *,
    snapshot: Snapshot,
) -> Iterator[Selection]:
    return (
        seed for target in targets for seed in _seeds(target, snapshot=snapshot)
    )


def _paths(target: Target, *, snapshot: Snapshot) -> FrozenList[RepoPath]:
    match target:
        case SymbolId():
            return FrozenList()
        case _ if _seeds(target, snapshot=snapshot):
            return FrozenList()
        case _:
            return FrozenList(target)


def _declared_targets(
    reached: Iterable[SymbolId],
    *,
    snapshot: Snapshot,
) -> OrderedSet[Target]:
    declared = snapshot.declarations.reads
    return FrozenOrderedSet.of(
        target for symbol in reached for target in declared.get(symbol, ())
    )


def closed(seeds: Selection, *, reach: Reach) -> int:
    return reach.closed(seeds)


@final
@record
class _Link:
    trigger: int
    includes: int


def _expanded(mask: int, *, links: OrderedSequence[_Link]) -> int:
    if not links:
        return mask

    def follow(found: int, link: _Link) -> int:
        return found | link.includes if found & link.trigger else found

    def extend(found: int, rules: OrderedSequence[_Link]) -> int:
        return reduce(follow, rules, found)

    sums = accumulate(repeat(links), extend, initial=mask)
    return fixed_point(sums)


def _under(path: RepoPath, *, roots: OrderedSet[RepoPath]) -> bool:
    return any(path.parts[: len(root.parts)] == root.parts for root in roots)


def _resolved(anchor: RepoPath, *, literal: str) -> RepoPath | None:
    found = parse_path(normalized(f"{anchor}{SEPARATOR}{literal}"))
    return found if isinstance(found, RepoPath) else None


def _anchors(directory: RepoPath) -> OrderedSequence[RepoPath]:
    parts = directory.parts
    return FrozenList.of(
        RepoPath(parts=FrozenList.of(parts[:end]))
        for end in range(len(parts) + 1)
    )


def declared_data_paths(
    snapshot: Snapshot,
) -> OrderedMapping[SymbolId, OrderedSet[RepoPath]]:
    roots = snapshot.declarations.data
    if not roots:
        return FrozenOrderedDict()
    return FrozenOrderedDict.of_pairs(
        (symbol, paths)
        for symbol, literals in snapshot.literals.items()
        if (
            paths := _probed(symbol.path.parent, literals=literals, roots=roots)
        )
    )


def _probed(
    directory: RepoPath,
    *,
    literals: OrderedSet[str],
    roots: OrderedSet[RepoPath],
) -> OrderedSet[RepoPath]:
    return FrozenOrderedSet.of(
        path
        for anchor in _anchors(directory)
        for literal in literals
        if (path := _resolved(anchor, literal=literal)) is not None
        and _under(path, roots=roots)
    )


@final
class Reach:
    def __init__(self, snapshot: Snapshot) -> None:
        self.snapshot = snapshot
        self.closed = cache(self._closed)
        self.closure_paths = cache(self._closure_paths)
        self.unindexed = cache(self._unindexed)

    def _closed(self, seeds: Selection) -> int:
        snapshot = self.snapshot
        found = seeded(seeds, tree=snapshot.tree, graph=snapshot.graph)
        return closure(found, closures=self.forward)

    def _unindexed(self, selection: Selection) -> RepoPath | None:
        sources = self.snapshot.indexed_sources
        return next(
            (
                path
                for path in stepped_paths(selection, reach=self)
                if not expected_index_input(str(path)) and path not in sources
            ),
            None,
        )

    def _closure_paths(self, mask: int) -> OrderedSet[RepoPath]:
        return FrozenOrderedSet.of(
            path for path, symbols in self.paths.items() if symbols & mask
        )

    @cached_property
    def _order(self) -> SymbolOrder:
        return SymbolOrder(stored_ids(self.snapshot.graph))

    @cached_property
    def forward(self) -> Closures:
        snapshot = self.snapshot
        links = relation_links(
            Followed(), tree=snapshot.tree, graph=snapshot.graph
        )
        return Closures(self._order, links=links)

    @cached_property
    def backward(self) -> Closures:
        return Closures(self._order, links=preceding(self.snapshot.graph))

    @cached_property
    def paths(self) -> OrderedMapping[RepoPath, int]:
        return by_path(self.forward)

    @cached_property
    def modules(self) -> int:
        return own(
            FrozenList.of(
                each
                for each in self._order.symbols
                if each.qualname == TOPLEVEL
            ),
            closures=self.forward,
        )

    @cached_property
    def to_readers(self) -> OrderedSequence[_Link]:
        return FrozenList.of(
            _Link(
                trigger=_covered(target, closures=self.forward),
                includes=closure(FrozenList(reader), closures=self.backward),
            )
            for reader, targets in self.snapshot.declarations.reads.items()
            for target in targets
        )

    @cached_property
    def tests(self) -> _TestInputs:
        return _TestInputs(self)


@final
class _TestInputs:
    def __init__(self, reach: Reach) -> None:
        snapshot = reach.snapshot
        graph = snapshot.graph
        forward = reach.forward
        self.data = declared_data_paths(snapshot)
        declared = snapshot.declarations.reads
        self.importers = own(
            FrozenList(*graph.files.owners(), *snapshot.uncertain_imports),
            closures=forward,
        )
        self.locks = FrozenOrderedDict.of_pairs(
            (path, config_probe(path.parent, names=LOCK_NAMES))
            for path in graph.configs.imports
        )
        self.to_targets = FrozenList.of(
            _Link(
                trigger=own(FrozenList(reader), closures=forward),
                includes=closed(seed, reach=reach),
            )
            for reader, targets in declared.items()
            for seed in _target_seeds(targets, snapshot=snapshot)
        )
        self.running = own(
            FrozenList.of(
                each.id
                for each in graph.by_id.values()
                if isinstance(each, TopLevel) and each.body != NO_CODE
            ),
            closures=forward,
        )
        self.declaring = own(declared, closures=forward)
        self.quoting = own(self.data, closures=forward)


def _covered(target: Target, *, closures: Closures) -> int:
    match target:
        case SymbolId():
            return own(FrozenList(target), closures=closures)
        case _:
            parts = target.parts
            return own(
                FrozenList.of(
                    symbol
                    for symbol in closures.order
                    if symbol.path.parts[: len(parts)] == parts
                ),
                closures=closures,
            )


def _stepped(selection: Selection) -> OrderedSequence[Selection]:
    match selection:
        case Uses(of=of):
            return FrozenList(of, *_stepped(of))
        case Closure(step=Uses() as step):
            return _stepped(step)
        case Union(parts=parts):
            return FrozenList.of(
                each for part in parts for each in _stepped(part)
            )
        case _:
            return FrozenList()


def stepped_paths(
    selection: Selection,
    *,
    reach: Reach,
) -> OrderedSet[RepoPath]:
    snapshot = reach.snapshot
    match selection:
        case Reached(of=of):
            return closure_paths(closed(of, reach=reach), reach=reach)
        case _:
            return FrozenOrderedSet.of(
                symbol.id.path
                for each in _stepped(selection)
                for symbol in symbols_of(
                    select(each, tree=snapshot.tree, graph=snapshot.graph)
                )
            )


def closure_paths(mask: int, *, reach: Reach) -> OrderedSet[RepoPath]:
    return reach.closure_paths(mask)


def test_reads(
    seeds: OrderedSequence[Selection],
    *,
    reach: Reach,
) -> FrozenList[Read | ImportProbes | Probe]:
    snapshot = reach.snapshot
    initial = closed(Union(parts=FrozenList.of(seeds)), reach=reach)
    tests = reach.tests
    mask = _expanded(initial, links=tests.to_targets)
    declaring = members(mask & tests.declaring, closures=reach.forward)
    targets = _declared_targets(declaring, snapshot=snapshot)
    grown = FrozenOrderedSet.of(seeds) | FrozenOrderedSet.of(
        _target_seeds(targets, snapshot=snapshot)
    )
    declared = (
        path for target in targets for path in _paths(target, snapshot=snapshot)
    )
    named = FrozenOrderedSet.of(
        path
        for symbol in members(mask & tests.quoting, closures=reach.forward)
        for path in tests.data.get(symbol, ())
    )
    nodes = snapshot.tree.nodes
    by_id = snapshot.graph.by_id
    modules = FrozenList.of(
        One(symbol=found)
        for each in members(mask & tests.running, closures=reach.forward)
        if (found := by_id.get(each)) is not None
    )
    silent = reach.modules & ~tests.running
    observed = closure_paths(mask & ~silent, reach=reach)
    return FrozenList(
        Read(
            selection=Reached(of=Union(parts=FrozenList(*grown, *modules))),
            aspect=Aspect.BODY,
        ),
        ImportProbes(
            importers=FrozenOrderedSet.of(
                members(mask & tests.importers, closures=reach.forward)
            ),
            observed=FrozenOrderedSet.of(observed),
        ),
        Probe(paths=named),
        *FrozenOrderedSet.of(
            probe
            for path in observed
            if (probe := tests.locks.get(path)) is not None
        ),
        *(
            _node_read(node)
            for path in FrozenOrderedSet(*named, *declared)
            if (node := nodes.get(path)) is not None
        ),
    )


def declared_reaching(symbol: SymbolId, *, reach: Reach) -> int:
    initial = closure(FrozenList(symbol), closures=reach.backward)
    return _expanded(initial, links=reach.to_readers)
