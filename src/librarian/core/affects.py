from typing import final

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.record import record
lazy from std.collections import OrderedSet

from librarian.core.claims import hold_of
from librarian.core.collection import collected_file
from librarian.core.digests import Digest
from librarian.core.holds import written
from librarian.core.recordings import static_reads
from librarian.core.selection import select, symbols_of
from librarian.core.symbols import SymbolId
from librarian.core.tree import File
lazy from librarian.core.claims import Held
lazy from librarian.core.keys import Snapshot
lazy from librarian.core.tree import Directory, RepoPath


@final
@record
class RecordedTest:
    test: RepoPath
    content: Digest
    ran: FrozenList[SymbolId]


def granted_writes(
    granted: OrderedSequence[Held], *, snapshot: Snapshot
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


def _static_test(
    node: File | Directory,
    *,
    recorded: OrderedMapping[RepoPath, RecordedTest],
    writes: OrderedSet[SymbolId],
    snapshot: Snapshot,
) -> bool:
    match node:
        case File(path=path) if path not in recorded and collected_file(
            node, collection=snapshot.collection
        ):
            return _reaches(node, writes=writes, snapshot=snapshot)
        case _:
            return False


def _reaches(
    test: File, *, writes: OrderedSet[SymbolId], snapshot: Snapshot
) -> bool:
    tree, graph = snapshot.tree, snapshot.graph
    return any(
        symbol.id in writes
        for read in static_reads(test, tree=tree)
        for symbol in symbols_of(select(read.selection, tree=tree, graph=graph))
    )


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
    static = (
        node.path
        for node in snapshot.tree.nodes.values()
        if _static_test(
            node, recorded=current, writes=writes, snapshot=snapshot
        )
    )
    return FrozenList(sorted(FrozenOrderedSet((*ran, *static))))
