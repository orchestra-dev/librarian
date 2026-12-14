from typing import assert_never
lazy from collections.abc import Sequence

from std.collections import FrozenList, FrozenOrderedSet
lazy from std.collections import OrderedSet

from librarian.core.declarations import AlwaysRuns, Misdeclared
from librarian.core.symbols import SymbolId
from librarian.core.tree import (
    ROOT,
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
lazy from librarian.core.probes import ImportProbes
lazy from librarian.core.selection import (
    Defines,
    Exactly,
    One,
    Reached,
    Selection,
    Under,
    Union,
    reaching,
    select,
    symbols_of,
)
lazy from librarian.core.symbols import Symbol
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
    reached: OrderedSet[Symbol], *, snapshot: Snapshot
) -> FrozenOrderedSet[Target]:
    declared = snapshot.declarations.reads
    return FrozenOrderedSet(
        target for symbol in reached for target in declared.get(symbol.id, ())
    )


def _reached(
    seeds: OrderedSet[Selection], *, snapshot: Snapshot
) -> tuple[FrozenOrderedSet[Selection], FrozenOrderedSet[Symbol]]:
    reached = symbols_of(
        select(
            Reached(of=Union(parts=FrozenList(seeds))),
            tree=snapshot.tree,
            graph=snapshot.graph,
        )
    )
    grown = FrozenOrderedSet(seeds) | FrozenOrderedSet(
        seed
        for target in _declared_targets(reached, snapshot=snapshot)
        for seed in _seeds(target, snapshot=snapshot)
    )
    if len(grown) == len(seeds):
        return grown, reached
    return _reached(grown, snapshot=snapshot)


def _under(path: RepoPath, *, roots: OrderedSet[RepoPath]) -> bool:
    return any(path.parts[: len(root.parts)] == root.parts for root in roots)


def _resolved(anchor: RepoPath, *, literal: str) -> RepoPath | None:
    found = parse_path(normalized(f"{anchor}{SEPARATOR}{literal}"))
    return found if isinstance(found, RepoPath) else None


def _is_data(path: RepoPath, *, snapshot: Snapshot) -> bool:
    return path in snapshot.tree.nodes and _under(
        path, roots=snapshot.declarations.data
    )


def _named(
    pairs: OrderedSet[tuple[RepoPath, str]],
    *,
    found: OrderedSet[RepoPath],
    snapshot: Snapshot,
) -> FrozenOrderedSet[RepoPath]:
    grown = FrozenOrderedSet(found) | FrozenOrderedSet(
        path
        for directory, literal in pairs
        for anchor in (ROOT, directory, *found)
        if (path := _resolved(anchor, literal=literal)) is not None
        and _is_data(path, snapshot=snapshot)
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


def _data_names(snapshot: Snapshot) -> FrozenOrderedSet[str]:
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


def _literal_pairs(
    reached: Sequence[Symbol], *, snapshot: Snapshot
) -> FrozenOrderedSet[tuple[RepoPath, str]]:
    names = _data_names(snapshot)
    return FrozenOrderedSet(
        (RepoPath(parts=FrozenList(symbol.id.path.parts[:-1])), literal)
        for symbol in reached
        for literal in snapshot.literals.get(symbol.id, ())
        if _last_name(literal) in names
    )


def test_reads(
    seeds: Sequence[Selection], *, snapshot: Snapshot
) -> FrozenList[Read | ImportProbes]:
    grown, reached = _reached(FrozenOrderedSet(seeds), snapshot=snapshot)
    declared = (
        path
        for target in _declared_targets(reached, snapshot=snapshot)
        for path in _paths(target, snapshot=snapshot)
    )
    named = _named(
        _literal_pairs(FrozenList(reached), snapshot=snapshot),
        found=FrozenOrderedSet(),
        snapshot=snapshot,
    )
    nodes = snapshot.tree.nodes
    closure = Reached(of=Union(parts=FrozenList(grown)))
    return FrozenList((
        Read(selection=closure, aspect=Aspect.BODY),
        ImportProbes(of=closure),
        *(
            _node_read(node)
            for path in FrozenOrderedSet((*named, *declared))
            if (node := nodes.get(path)) is not None
        ),
    ))


def _covers(target: Target, *, found: OrderedSet[SymbolId]) -> bool:
    match target:
        case SymbolId():
            return target in found
        case _:
            return any(
                each.path.parts[: len(target.parts)] == target.parts
                for each in found
            )


def declared_reaching(
    symbol: SymbolId, *, snapshot: Snapshot
) -> FrozenOrderedSet[SymbolId]:
    return _reaching(reaching(symbol, graph=snapshot.graph), snapshot=snapshot)


def _reaching(
    found: OrderedSet[SymbolId], *, snapshot: Snapshot
) -> FrozenOrderedSet[SymbolId]:
    graph = snapshot.graph
    more = FrozenOrderedSet(
        each
        for by, targets in snapshot.declarations.reads.items()
        if by not in found
        and any(_covers(target, found=found) for target in targets)
        for each in reaching(by, graph=graph)
    )
    if more <= found:
        return FrozenOrderedSet(found)
    return _reaching(FrozenOrderedSet(found) | more, snapshot=snapshot)
