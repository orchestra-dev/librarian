from dataclasses import replace
from typing import final
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedMapping

lazy from librarian.core.dependencies import Dependency, IndexedDependencies
lazy from librarian.core.indexers import Build
lazy from librarian.core.packages import PackageName
lazy from librarian.core.scip import IndexInfo, IndexManifest
lazy from librarian.core.tree import RepoPath


def ordered_files(dependency: Dependency) -> Dependency:
    files = FrozenList(sorted(dependency.files))
    return replace(dependency, files=files)


@final
@record
class IndexState:
    stamp: str
    dependencies: FrozenList[Dependency]
    built: IndexInfo | None
    last: Build | None
    indexed: IndexedDependencies = FrozenOrderedDict()

    def mounted(self) -> Iterator[RepoPath]:
        for dependency in self.dependencies:
            yield from dependency.mounts()

    def dependency_indexes(
        self,
        wanted: Iterable[Dependency],
    ) -> OrderedMapping[PackageName, IndexManifest]:
        selected = FrozenOrderedSet(map(ordered_files, wanted))
        return FrozenOrderedDict(
            (each.name, meta)
            for each in self.dependencies
            if each in selected
            and (meta := self.indexed.get(each.name)) is not None
        )
