from itertools import accumulate, repeat
from typing import final
lazy from collections.abc import Callable, Iterable

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)
from std.record import record
lazy from std.collections import OrderedSet

from librarian.core.claims import hold_of
from librarian.core.digests import Digest
from librarian.core.graph import Walk, step
from librarian.core.holds import written
from librarian.core.symbols import SymbolId
from librarian.core.tree import File
lazy from librarian.core.claims import Held
lazy from librarian.core.collection import PytestDiscovery
lazy from librarian.core.holds import ReadScope
lazy from librarian.core.tree import RepoPath

type Callers = Callable[[OrderedSequence[SymbolId]], Iterable[SymbolId]]


@final
@record
class RecordedTest:
    test: RepoPath
    content: Digest
    ran: FrozenOrderedSet[SymbolId]


def granted_writes(
    granted: OrderedSequence[Held],
    *,
    snapshot: ReadScope,
) -> OrderedSet[SymbolId]:
    tree, graph = snapshot.tree, snapshot.graph
    return FrozenOrderedSet.of(
        write.subject
        for held in granted
        for write in written(
            hold_of(held, tree=tree).claim, tree=tree, graph=graph
        )
        if isinstance(write.subject, SymbolId)
    )


def _using_files(
    writes: OrderedSet[SymbolId],
    *,
    snapshot: ReadScope,
    callers: Callers,
) -> OrderedSet[RepoPath]:
    tree, graph = snapshot.tree, snapshot.graph
    seeds = FrozenList.of(
        subject
        for subject in writes
        if subject in graph.by_id and isinstance(tree.file(subject.path), File)
    )

    def advance(walk: Walk, _: None) -> Walk:
        users = (
            user
            for user in callers(walk.frontier)
            if isinstance(tree.file(user.path), File)
        )
        return step(walk, users=users, depth=None)

    initial = Walk(
        frontier=seeds,
        distance=0,
        reached=FrozenOrderedDict(),
        seen=FrozenOrderedSet(),
    )
    walks = accumulate(repeat(None), advance, initial=initial)
    result = next(walk for walk in walks if not walk.frontier)
    return FrozenOrderedSet.of(symbol.path for symbol in result.reached)


def hold_tests(
    writes: OrderedSet[SymbolId],
    *,
    recorded: OrderedSequence[RecordedTest],
    snapshot: ReadScope,
    callers: Callers,
    collection: PytestDiscovery,
) -> FrozenList[RepoPath]:
    current = FrozenOrderedDict.of_pairs(
        (each.test, each)
        for each in recorded
        if (digest := snapshot.files.get(each.test)) is not None
        and digest.content == each.content
    )
    ran = (each.test for each in current.values() if each.ran)
    unrecorded = (
        path
        for path in _using_files(writes, snapshot=snapshot, callers=callers)
        if path not in current
    )
    static = (
        path
        for path in unrecorded
        if isinstance(node := snapshot.tree.file(path), File)
        and collection.includes(node)
    )
    ordered = sorted(FrozenOrderedSet(*ran, *static))
    return FrozenList.of(ordered)
