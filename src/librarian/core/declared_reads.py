from typing import assert_never, final
lazy from collections.abc import Iterable

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)
lazy from std.collections import OrderedSet

from librarian.core.closures import (
    by_path,
    closure,
    closures,
    members,
    own,
)
from librarian.core.declarations import AlwaysRuns, Misdeclared
from librarian.core.symbols import NO_CODE, TOPLEVEL, SymbolId, TopLevel
from librarian.core.tree import (
    SEPARATOR,
    Directory,
    File,
    RepoPath,
    normalized,
    parse_path,
)
lazy from librarian.core.closures import Closures
lazy from librarian.core.declarations import Declarations, Target
lazy from librarian.core.holds import Aspect, Read
lazy from librarian.core.keys import Snapshot
lazy from librarian.core.probes import ImportProbes, Probe
lazy from librarian.core.selection import (
    Defines,
    Exactly,
    Followed,
    One,
    Reached,
    Selection,
    Under,
    Union,
    preceding,
    relation_links,
    seeded,
    stored_ids,
)
lazy from librarian.core.units import NamedTest, Subject, TestCase


def always_runs(
    subject: Subject, *, declarations: Declarations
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
            return FrozenList((One(symbol=found),) if found is not None else ())
        case _:
            node = snapshot.tree.nodes.get(target)
            if isinstance(node, File) and target in graph.defines:
                return FrozenList((Defines(of=Exactly(file=node)),))
            return FrozenList()


def _paths(target: Target, *, snapshot: Snapshot) -> FrozenList[RepoPath]:
    match target:
        case SymbolId():
            return FrozenList()
        case _ if _seeds(target, snapshot=snapshot):
            return FrozenList()
        case _:
            return FrozenList((target,))


def _declared_targets(
    reached: Iterable[SymbolId], *, snapshot: Snapshot
) -> OrderedSet[Target]:
    declared = snapshot.declarations.reads
    return FrozenOrderedSet(
        target for symbol in reached for target in declared.get(symbol, ())
    )


def closed(seeds: Selection, *, reach: Reach) -> int:
    snapshot = reach.snapshot
    found = seeded(seeds, tree=snapshot.tree, graph=snapshot.graph)
    return closure(found, closures=reach.forward)


def _reached(
    seeds: OrderedSet[Selection], *, reach: Reach
) -> tuple[FrozenOrderedSet[Selection], int]:
    snapshot = reach.snapshot
    mask = closed(Union(parts=FrozenList(seeds)), reach=reach)
    declaring = members(mask & reach.declaring, closures=reach.forward)
    grown = FrozenOrderedSet(seeds) | FrozenOrderedSet(
        seed
        for target in _declared_targets(declaring, snapshot=snapshot)
        for seed in _seeds(target, snapshot=snapshot)
    )
    if len(grown) == len(seeds):
        return grown, mask
    return _reached(grown, reach=reach)


def _under(path: RepoPath, *, roots: OrderedSet[RepoPath]) -> bool:
    return any(path.parts[: len(root.parts)] == root.parts for root in roots)


def _resolved(anchor: RepoPath, *, literal: str) -> RepoPath | None:
    found = parse_path(normalized(f"{anchor}{SEPARATOR}{literal}"))
    return found if isinstance(found, RepoPath) else None


def _data_probe(
    pairs: OrderedSet[tuple[RepoPath, str]],
    *,
    found: OrderedSet[RepoPath],
    snapshot: Snapshot,
) -> Probe:
    roots = snapshot.declarations.data
    return Probe(
        paths=FrozenOrderedSet(
            path
            for directory, literal in pairs
            for anchor in (*_anchors(directory), *found)
            if (path := _resolved(anchor, literal=literal)) is not None
            and _under(path, roots=roots)
        )
    )


def _anchors(directory: RepoPath) -> OrderedSequence[RepoPath]:
    parts = directory.parts
    return FrozenList(
        RepoPath(parts=FrozenList(parts[:end])) for end in range(len(parts) + 1)
    )


def _named(
    pairs: OrderedSet[tuple[RepoPath, str]],
    *,
    found: OrderedSet[RepoPath],
    snapshot: Snapshot,
) -> FrozenOrderedSet[RepoPath]:
    nodes = snapshot.tree.nodes
    probed = _data_probe(pairs, found=found, snapshot=snapshot)
    grown = FrozenOrderedSet(found) | FrozenOrderedSet(
        path for path in probed.paths if path in nodes
    )
    if len(grown) == len(found):
        return grown
    return _named(pairs, found=grown, snapshot=snapshot)


def _below(node: Directory | File) -> FrozenList[Directory | File]:
    match node:
        case Directory(children=children):
            return FrozenList((
                node,
                *(each for child in children for each in _below(child)),
            ))
        case File():
            return FrozenList((node,))
        case _:
            assert_never(node)


def _data_names(snapshot: Snapshot) -> OrderedSet[str]:
    nodes = snapshot.tree.nodes
    return FrozenOrderedSet(
        str(name)
        for root in snapshot.declarations.data
        if (found := nodes.get(root)) is not None
        for node in _below(found)
        if (name := node.path.name) is not None
    )


def _last_name(literal: str) -> str:
    _, _, name = literal.rstrip(SEPARATOR).rpartition(SEPARATOR)
    return name


def _quoted(literals: Iterable[str], *, names: OrderedSet[str]) -> bool:
    return any(_last_name(literal) in names for literal in literals)


def _literal_pairs(
    reached: Iterable[SymbolId], *, reach: Reach
) -> OrderedSet[tuple[RepoPath, str]]:
    literals, names = reach.snapshot.literals, reach.names
    return FrozenOrderedSet(
        (RepoPath(parts=FrozenList(symbol.path.parts[:-1])), literal)
        for symbol in reached
        for literal in literals.get(symbol, ())
        if _last_name(literal) in names
    )


@final
class Reach:
    def __init__(self, snapshot: Snapshot) -> None:
        tree, graph = snapshot.tree, snapshot.graph
        order = FrozenList(stored_ids(graph))
        forward = closures(
            order, links=relation_links(Followed(), tree=tree, graph=graph)
        )
        names = _data_names(snapshot)
        declared = snapshot.declarations.reads
        self.snapshot = snapshot
        self.forward = forward
        self.backward = closures(order, links=preceding(graph))
        self.paths = by_path(forward)
        self.importers = own(
            FrozenList(
                owner
                for imports in graph.files.imports.values()
                for owner in imports
            ),
            closures=forward,
        )
        self.names = names
        self.declaring = own(declared, closures=forward)
        self.quoting = own(
            FrozenList(
                symbol
                for symbol, literals in snapshot.literals.items()
                if _quoted(literals, names=names)
            ),
            closures=forward,
        )
        self.covering = FrozenOrderedDict(
            (target, _covered(target, closures=forward))
            for targets in declared.values()
            for target in targets
        )
        self.modules = own(
            FrozenList(each for each in order if each.qualname == TOPLEVEL),
            closures=forward,
        )
        self.running = own(
            FrozenList(
                each.id
                for each in graph.by_id.values()
                if isinstance(each, TopLevel) and each.body != NO_CODE
            ),
            closures=forward,
        )


def _covered(target: Target, *, closures: Closures) -> int:
    match target:
        case SymbolId():
            return own(FrozenList((target,)), closures=closures)
        case _:
            parts = target.parts
            return own(
                FrozenList(
                    symbol
                    for symbol in closures.order
                    if symbol.path.parts[: len(parts)] == parts
                ),
                closures=closures,
            )


def closure_paths(mask: int, *, reach: Reach) -> OrderedSet[RepoPath]:
    return FrozenOrderedSet(
        path for path, symbols in reach.paths.items() if symbols & mask
    )


def test_reads(
    seeds: OrderedSequence[Selection], *, reach: Reach
) -> FrozenList[Read | ImportProbes | Probe]:
    snapshot = reach.snapshot
    grown, mask = _reached(FrozenOrderedSet(seeds), reach=reach)
    declaring = members(mask & reach.declaring, closures=reach.forward)
    declared = (
        path
        for target in _declared_targets(declaring, snapshot=snapshot)
        for path in _paths(target, snapshot=snapshot)
    )
    pairs = _literal_pairs(
        members(mask & reach.quoting, closures=reach.forward), reach=reach
    )
    named = _named(pairs, found=FrozenOrderedSet(), snapshot=snapshot)
    nodes = snapshot.tree.nodes
    by_id = snapshot.graph.by_id
    modules = FrozenList(
        One(symbol=found)
        for each in members(mask & reach.running, closures=reach.forward)
        if (found := by_id.get(each)) is not None
    )
    silent = reach.modules & ~reach.running
    return FrozenList((
        Read(
            selection=Reached(of=Union(parts=FrozenList((*grown, *modules)))),
            aspect=Aspect.BODY,
        ),
        ImportProbes(
            importers=FrozenOrderedSet(
                members(mask & reach.importers, closures=reach.forward)
            ),
            observed=FrozenOrderedSet(
                closure_paths(mask & ~silent, reach=reach)
            ),
        ),
        _data_probe(pairs, found=named, snapshot=snapshot),
        *(
            _node_read(node)
            for path in FrozenOrderedSet((*named, *declared))
            if (node := nodes.get(path)) is not None
        ),
    ))


def declared_reaching(symbol: SymbolId, *, reach: Reach) -> int:
    return _reaching(
        closure(FrozenList((symbol,)), closures=reach.backward), reach=reach
    )


def _reaching(found: int, *, reach: Reach) -> int:
    backward, covering = reach.backward, reach.covering
    more = closure(
        FrozenList(
            by
            for by, targets in reach.snapshot.declarations.reads.items()
            if not own(FrozenList((by,)), closures=backward) & found
            and any(covering.get(target, 0) & found for target in targets)
        ),
        closures=backward,
    )
    if not more & ~found:
        return found
    return _reaching(found | more, reach=reach)
