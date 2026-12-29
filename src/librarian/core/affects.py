from typing import final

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
from librarian.core.edges import ALL_KINDS
from librarian.core.holds import written
from librarian.core.selection import (
    Closure,
    One,
    Union,
    UsedBy,
    all_symbols,
    select,
    symbols_of,
)
from librarian.core.symbols import SymbolId
from librarian.core.tree import File
lazy from librarian.core.claims import Held
lazy from librarian.core.keys import Snapshot
lazy from librarian.core.tree import RepoPath


@final
@record
class RecordedTest:
    test: RepoPath
    content: Digest
    ran: FrozenOrderedSet[SymbolId]


def granted_writes(
    granted: OrderedSequence[Held],
    *,
    snapshot: Snapshot,
) -> OrderedSet[SymbolId]:
    tree, graph = snapshot.tree, snapshot.graph
    return FrozenOrderedSet(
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
    snapshot: Snapshot,
) -> OrderedSet[RepoPath]:
    tree, graph = snapshot.tree, snapshot.graph
    seeds = FrozenList(
        One(symbol=target)
        for subject in writes
        if (target := graph.by_id.get(subject)) is not None
        and isinstance(tree.file(subject.path), File)
    )
    users = UsedBy(
        of=Union(parts=seeds), within=all_symbols(tree), kinds=ALL_KINDS
    )
    reached = select(Closure(step=users), tree=tree, graph=graph)
    return FrozenOrderedSet(symbol.id.path for symbol in symbols_of(reached))


def hold_tests(
    writes: OrderedSet[SymbolId],
    *,
    recorded: OrderedSequence[RecordedTest],
    snapshot: Snapshot,
) -> FrozenList[RepoPath]:
    current = FrozenOrderedDict(
        (each.test, each)
        for each in recorded
        if snapshot.content(each.test) == each.content
    )
    ran = (each.test for each in current.values() if each.ran)
    unrecorded = (
        path
        for path in _using_files(writes, snapshot=snapshot)
        if path not in current
    )
    static = (
        path
        for path in unrecorded
        if isinstance(node := snapshot.tree.file(path), File)
        and snapshot.collection.includes(node)
    )
    ordered = sorted(FrozenOrderedSet((*ran, *static)))
    return FrozenList(ordered)
