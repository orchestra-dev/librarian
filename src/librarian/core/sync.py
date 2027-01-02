from enum import Enum, auto
from typing import Final, NewType, final
lazy from collections.abc import Callable

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.record import record

from librarian.core.digests import Digest, blob_id, chunks_digest, source_chunks
from librarian.core.fixtures import Fixture, FixtureRequest, fixture_sites
from librarian.core.imports import ImportedPath, imported_paths
from librarian.core.languages import spec_for
from librarian.core.names import Owned, name_facts
from librarian.core.symbols import (
    ParsedSource,
    Symbol,
    SymbolId,
    parsed_source,
    whole_file,
)
lazy from librarian.core.languages import Parsers
lazy from librarian.core.tree import RepoPath


@final
@record
class FileStat:
    mtime_ns: int
    size: int

    def stale(
        self,
        known: StoredFile | ReadFile | None,
        *,
        status: WorktreeStatus | None,
    ) -> bool:
        return (
            known is None
            or known.stat != self
            or (
                status is not None
                and status.unchanged.get(known.path) != known.hash
            )
        )


@final
@record
class WorktreeStatus:
    tracked: FrozenOrderedSet[str]
    untracked: FrozenOrderedSet[str]
    unchanged: FrozenOrderedDict[str, Digest]


WorktreePath = NewType("WorktreePath", str)


@final
@record
class StoredFile:
    path: WorktreePath
    hash: str
    mtime_ns: int
    size: int

    @property
    def stat(self) -> FileStat:
        return FileStat(mtime_ns=self.mtime_ns, size=self.size)


@final
@record
class ReadFile:
    path: WorktreePath
    hash: str
    stat: FileStat
    data: bytes

    def only_touched(self, known: StoredFile | None) -> bool:
        return (
            known is not None
            and known.hash == self.hash
            and known.stat != self.stat
        )


type ReadChanges = Callable[
    [OrderedMapping[str, FileStat]], OrderedSequence[ReadFile]
]


@final
@record
class NameRow:
    src: SymbolId
    name: str
    path: RepoPath


@final
@record
class ParsedFile:
    symbols: FrozenList[Symbol]
    names: FrozenList[NameRow]
    literals: Owned
    position_readers: FrozenOrderedSet[SymbolId]
    imports: FrozenList[ImportedPath]
    fixtures: FrozenList[Fixture]
    requests: FrozenList[FixtureRequest]


type ParsedFiles = FrozenOrderedDict[Digest, ParsedFile]
NO_PARSES: Final[ParsedFiles] = FrozenOrderedDict()


def parse_identity(path: WorktreePath, *, data: bytes) -> Digest:
    return chunks_digest(source_chunks(path, data=data))


@final
@record
class SyncReport:
    files: int
    parsed: int
    removed: int


class IndexRefresh(Enum):
    UNCHANGED = auto()
    PERFORMED = auto()


@final
@record
class Refresh:
    files: SyncReport
    index: IndexRefresh

    @property
    def reindexed(self) -> bool:
        return self.index is IndexRefresh.PERFORMED


def graphed(path_names: OrderedSequence[str]) -> OrderedSequence[str]:
    return FrozenList.of(
        path for path in path_names if spec_for(path) is not None
    )


def read_files(
    stale: OrderedMapping[str, FileStat],
    *,
    contents: OrderedMapping[str, bytes],
) -> OrderedSequence[ReadFile]:
    return FrozenList.of(
        ReadFile(
            path=WorktreePath(path), hash=blob_id(data), stat=stat, data=data
        )
        for path, stat in stale.items()
        if (data := contents.get(path)) is not None
    )


def removed(
    stored: OrderedMapping[str, StoredFile],
    *,
    present: OrderedMapping[str, FileStat],
) -> OrderedSequence[str]:
    return FrozenList.of(path for path in stored if path not in present)


def to_read[T: StoredFile | ReadFile](
    stored: OrderedMapping[str, T],
    *,
    present: OrderedMapping[str, FileStat],
    status: WorktreeStatus | None = None,
) -> OrderedMapping[str, FileStat]:
    return FrozenOrderedDict.of_pairs(
        (path, stat)
        for path, stat in present.items()
        if stat.stale(stored.get(path), status=status)
    )


def changed(
    stored: OrderedMapping[str, StoredFile],
    *,
    read: OrderedSequence[ReadFile],
) -> OrderedSequence[ReadFile]:
    return FrozenList.of(
        file
        for file in read
        if (known := stored.get(file.path)) is None or known.hash != file.hash
    )


def touched(
    stored: OrderedMapping[str, StoredFile],
    *,
    read: OrderedSequence[ReadFile],
) -> OrderedSequence[ReadFile]:
    return FrozenList.of(
        file for file in read if file.only_touched(stored.get(file.path))
    )


def file_facts(found: ParsedSource) -> ParsedFile:
    sites = fixture_sites(found)
    facts = name_facts(found)
    return ParsedFile(
        symbols=FrozenList.of(found.symbols.values()),
        names=FrozenList.of(
            NameRow(src=src, name=name, path=found.path)
            for src, names in facts.references.items()
            for name in names
        ),
        literals=facts.literals,
        position_readers=facts.position_readers,
        imports=FrozenList.of(imported_paths(found)),
        fixtures=sites.fixtures,
        requests=sites.requests,
    )


def parsed(path: RepoPath, *, data: bytes, parsers: Parsers) -> ParsedFile:
    match parsed_source(path, source=data, parsers=parsers):
        case ParsedSource() as found:
            return file_facts(found)
        case None:
            return ParsedFile(
                symbols=FrozenList(whole_file(path, source=data)),
                names=FrozenList(),
                literals=FrozenOrderedDict(),
                position_readers=FrozenOrderedSet(),
                imports=FrozenList(),
                fixtures=FrozenList(),
                requests=FrozenList(),
            )
