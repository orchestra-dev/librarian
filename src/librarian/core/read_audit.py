lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenOrderedSet

from librarian.core.declared_reads import stepped_paths
from librarian.core.holds import Aspect, Read
from librarian.core.selection import files_of, rooted, select
lazy from librarian.core.declared_reads import Reach
lazy from librarian.core.keys import Snapshot
lazy from librarian.core.probes import Lookup
lazy from librarian.core.tree import RepoPath


def source_paths(
    inputs: Iterable[Read | Lookup],
    *,
    reach: Reach,
) -> Iterator[RepoPath]:
    return (
        path
        for read in inputs
        if isinstance(read, Read)
        for path in stepped_paths(read.selection, reach=reach)
    )


def uncovered(
    opened: Iterable[RepoPath],
    *,
    inputs: Iterable[Read | Lookup],
    snapshot: Snapshot,
) -> FrozenOrderedSet[RepoPath]:
    observed = FrozenOrderedSet.of(opened)
    if not observed:
        return observed
    selections = (
        read.selection
        for read in inputs
        if isinstance(read, Read) and read.aspect is not Aspect.PRESENCE
    )
    covered = FrozenOrderedSet.of(
        file.path
        for selection in selections
        if rooted(selection) is None
        for file in files_of(
            select(selection, tree=snapshot.tree, graph=snapshot.graph)
        )
        if file.path in snapshot.files
    )
    return observed - covered
