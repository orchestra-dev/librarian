from enum import Enum
from typing import final, override
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, record, to
lazy from std.collections import OrderedMapping

lazy from librarian.core.dependencies import Dependency, IndexedDependencies
lazy from librarian.core.digests import Digest
lazy from librarian.core.indexers import Build
lazy from librarian.core.packages import PackageName
lazy from librarian.core.scip import IndexerPin, IndexInfo, IndexManifest
lazy from librarian.core.tree import RepoPath


def ordered_files(dependency: Dependency) -> Dependency:
    files = FrozenList.of(sorted(dependency.files))
    return amend(dependency, to(Dependency, files=files))


class IndexStage(Enum):
    SOURCES = "source validation"
    PREPARATION = "toolchain preparation"
    DEPENDENCIES = "dependency indexing"
    IDENTITY = "input identification"
    VERSION = "analyzer version validation"
    COMMAND = "indexer execution"
    OUTPUT = "index output decoding"
    COLUMNS = "source position validation"
    INPUTS = "input revalidation"
    PARSER = "parser revalidation"
    PUBLICATION = "index publication"
    WORKER = "compiler graph preparation"


@final
@record
class IndexFailure:
    stage: IndexStage
    status: int | None = None
    indexer: IndexerPin | None = None

    @override
    def __str__(self) -> str:
        tool = f" for {self.indexer}" if self.indexer is not None else ""
        message = f"compiler indexing failed during {self.stage.value}{tool}"
        if self.status is None:
            return message
        if self.status < 0:
            return f"{message} (signal {-self.status})"
        return f"{message} (exit status {self.status})"


@final
@record
class PreparedGraph:
    stamp: str


@final
@record
class IndexPending:
    activity: str

    @override
    def __str__(self) -> str:
        return (
            f"{self.activity}. Index preparation continues. No new hold was granted. "
            "Check index_status and repeat claim when activity clears. "
            "Renew any existing holds while you work."
        )


@final
@record
class IndexActivity:
    stage: str
    started_at: float


@final
@record
class IndexStatus:
    activity: IndexActivity | None = None
    last_generation: str | None = None
    last_error: str | None = None


@final
@record
class IndexState:
    stamp: str
    dependencies: FrozenList[Dependency]
    built: IndexInfo | None
    last: Build | None
    indexed: IndexedDependencies = FrozenOrderedDict()
    failure: IndexFailure | None = None
    failed_inputs: Digest | None = None

    def mounted(self) -> Iterator[RepoPath]:
        for dependency in self.dependencies:
            yield from dependency.mounts()

    def dependency_indexes(
        self,
        wanted: Iterable[Dependency],
    ) -> OrderedMapping[PackageName, IndexManifest]:
        selected = FrozenOrderedSet.of(map(ordered_files, wanted))
        return FrozenOrderedDict.of_pairs(
            (each.name, meta)
            for each in self.dependencies
            if each in selected
            and (meta := self.indexed.get(each.name)) is not None
        )
