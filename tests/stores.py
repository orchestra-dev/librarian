from abc import ABC, abstractmethod
from contextlib import AbstractContextManager, nullcontext
from enum import Enum
from functools import partial
from hashlib import sha256
from itertools import chain
from pathlib import Path, PurePosixPath
from typing import Final, Protocol, final, override
lazy from collections.abc import Callable, Iterable, Iterator
lazy from pathlib import PurePath

from std import blocking
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.effect import do, settled
from std.record import amend, field, record, stateful, to
from std.result import Ok
lazy from std.collections import OrderedSet
lazy from std.effect import Effect, Steps

from librarian.core.affects import RecordedTest
from librarian.core.claims import (
    DEFAULT_MAX_PER_AGENT,
    DEFAULT_TTL,
    ClaimResult,
    Held,
)
from librarian.core.codemap import NoMergeBase
from librarian.core.collection import (
    DEFAULT_DISCOVERY,
    PytestDiscovery,
    fixture_config,
)
from librarian.core.diff import StagedFile
from librarian.core.digests import Digest, FileDigest, Mode, blob_id
from librarian.core.fixtures import fixture_edges, plugin_imports
from librarian.core.graph import import_rows
from librarian.core.holds import HoldId
from librarian.core.imports import Anchor
from librarian.core.index_view import IndexState, IndexStatus
from librarian.core.languages import parser_for
from librarian.core.lockfiles import Environment
from librarian.core.notices import Notice
from librarian.core.resync import ChangedRows, Mentions, Synced, SyncedFilePath
from librarian.core.scip import IndexContents
from librarian.core.selection import Graph, ImportRows
from librarian.core.symbols import SymbolId
from librarian.core.sync import (
    FileStat,
    SyncReport,
    WorktreeStatus,
    parse_identity,
    parsed,
    to_read,
)
from librarian.core.tree import (
    File,
    InvalidPath,
    RepoPath,
    file_tree,
    mounted_tree,
    parse_path,
)
from tests.calls import CallLog
from tests.fakes import recorded_tests_for
lazy from librarian.core.agents import AgentName, Identity
lazy from librarian.core.claims import ClaimPlan, EditSources
lazy from librarian.core.dependencies import Dependency, IndexedDependencies
lazy from librarian.core.edges import Edge, EdgeKind
lazy from librarian.core.holds import Commit, WorktreeRoot
lazy from librarian.core.imports import ImportedPath
lazy from librarian.core.indexers import Build, BuildSources, FailedBuild
lazy from librarian.core.notices import Drift
lazy from librarian.core.packages import PackageGraph
lazy from librarian.core.recordings import Recording
lazy from librarian.core.scip import IndexMeta
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.sync import (
    ParsedFile,
    ParsedFiles,
    ReadChanges,
    ReadFile,
)
lazy from librarian.core.tree import FileTree

HEAD: Final = "HEAD"
INDEX_STAMP: Final = "recorded"


def _stamp(data: bytes) -> int:
    return int.from_bytes(sha256(data).digest()[:7])


def _digest(data: bytes | None) -> Digest | None:
    return blob_id(data) if data is not None else None


@final
class FakeReads:
    def __init__(self, worktree: FakeWorktree) -> None:
        self._worktree: Final = worktree

    def status(self) -> Effect[WorktreeStatus]:
        found = self._worktree.status()
        return settled(Ok(found))

    def contents(
        self,
        path_names: Iterable[str],
    ) -> Effect[OrderedMapping[str, bytes]]:
        names = FrozenList.of(path_names)
        before = self._worktree.before_contents

        def reading() -> OrderedMapping[str, bytes]:
            if before is not None:
                before(names)
            return self._worktree.contents(names)

        return blocking.call(reading)

    def digests(
        self,
        tree: FileTree,
        *,
        status: WorktreeStatus,
    ) -> Effect[OrderedMapping[RepoPath, FileDigest]]:
        found = self._worktree.digests(tree, status=status)
        return settled(Ok(found))

    def stats(
        self,
        path_names: Iterable[str],
    ) -> Effect[OrderedMapping[str, FileStat]]:
        found = FrozenOrderedDict.of_pairs(
            (path, FileStat(mtime_ns=_stamp(data), size=len(data)))
            for path, data in self._worktree.contents(path_names).items()
        )
        return settled(Ok(found))


class _WorkingCopy(ABC):
    def __init__(self, root: Path, files: OrderedMapping[str, str]) -> None:
        self.root: Path = root
        encoded = FrozenOrderedDict.of_pairs(
            (path, text.encode()) for path, text in files.items()
        )
        self._files: FrozenOrderedDict[str, bytes] = encoded
        self._staged: FrozenOrderedDict[str, bytes] = encoded
        self._commits: FrozenList[FrozenOrderedDict[str, bytes]] = FrozenList(
            encoded
        )
        self.read_paths: FrozenList[str] = FrozenList[str]()
        self.after_digests: Callable[[], None] | None = None
        self.before_contents: Callable[[OrderedSequence[str]], None] | None = (
            None
        )

    def write(self, path_text: str, data: bytes | None) -> None:
        self._files = (
            FrozenOrderedDict(*self._files.items(), (path_text, data))
            if data is not None
            else FrozenOrderedDict.of_pairs(
                (name, kept)
                for name, kept in self._files.items()
                if name != path_text
            )
        )

    def stage(self) -> None:
        self._staged = self._files

    def commit(self) -> None:
        self._commits = FrozenList(*self._commits, self._staged)

    def _revision(self, revision: str) -> FrozenOrderedDict[str, bytes]:
        found, *_ = self._commits[-1 if revision == HEAD else int(revision) :]
        return found

    def read_revision(
        self,
        path_text: str,
        *,
        revision: str = HEAD,
    ) -> bytes | None:
        return self._revision(revision).get(path_text)

    def staged(self) -> Iterator[StagedFile]:
        head = self._revision(HEAD)
        for path in sorted(head.keys() | self._staged.keys()):
            old, new = head.get(path), self._staged.get(path)
            if old != new:
                yield StagedFile(path=PurePosixPath(path), old=old, new=new)

    def head_commit(self) -> str | None:
        return str(len(self._commits) - 1)

    def merge_base(self, revision: str) -> str | NoMergeBase:
        return str(len(self._commits) - 1) if revision == HEAD else revision

    def changed_paths(self, base: str) -> OrderedSequence[str]:
        old = self._revision(base)
        new = self._revision(HEAD)
        return FrozenList.of(
            path
            for path in FrozenOrderedSet(*old, *new)
            if old.get(path) != new.get(path)
        )

    def changed_since(self, commit: str | None) -> OrderedSequence[str] | None:
        return self.changed_paths(commit) if commit is not None else None

    @abstractmethod
    def status(self) -> WorktreeStatus: ...


@final
class FakeWorktree(_WorkingCopy):
    @property
    def reads(self) -> FakeReads:
        return FakeReads(self)

    def relative(self, path: PurePath) -> str | None:
        return (
            path.relative_to(self.root).as_posix()
            if path.is_relative_to(self.root)
            else None
        )

    def read(self, path_text: str) -> bytes | None:
        self.read_paths = FrozenList(*self.read_paths, path_text)
        return self._files.get(path_text)

    @override
    def status(self) -> WorktreeStatus:
        staged = self._staged
        return WorktreeStatus(
            tracked=FrozenOrderedSet.of(staged),
            untracked=FrozenOrderedSet.of(
                path for path in self._files if path not in staged
            ),
            unchanged=FrozenOrderedDict.of_pairs(
                (path, blob_id(data))
                for path, data in staged.items()
                if self._files.get(path) == data
            ),
        )

    def tracked_files(
        self,
        *,
        status: WorktreeStatus | None = None,
    ) -> FrozenList[str]:
        return FrozenList.of(
            self._files if status is not None else self._staged
        )

    def contents(self, path_names: Iterable[str]) -> OrderedMapping[str, bytes]:
        wanted = FrozenList.of(path_names)
        self.read_paths = FrozenList(*self.read_paths, *wanted)
        return FrozenOrderedDict.of_pairs(
            (path, data)
            for path in wanted
            if (data := self._files.get(path)) is not None
        )

    def tree(
        self,
        *,
        mounted: Iterable[RepoPath] = (),
    ) -> FileTree | InvalidPath:
        return mounted_tree(self._staged, mounted=mounted)

    def digests(
        self,
        tree: FileTree,
        *,
        status: WorktreeStatus,
    ) -> OrderedMapping[RepoPath, FileDigest]:
        def content(path: RepoPath) -> Digest | None:
            name = str(path)
            source = self._staged if name in status.unchanged else self._files
            return _digest(source.get(name))

        found = FrozenOrderedDict.of_pairs(
            (node.path, FileDigest(content=digest, mode=Mode.REGULAR))
            for node in tree.nodes.values()
            if isinstance(node, File)
            and (digest := content(node.path)) is not None
        )
        if changed := self.after_digests:
            changed()
        return found

    def digest(self, path_text: str) -> Digest | None:
        return _digest(self._files.get(path_text))


@final
class FakeHolds:
    __slots__ = ("_holds", "_notices")

    def __init__(self) -> None:
        self._holds: FrozenList[Held] = FrozenList()
        self._notices: FrozenList[Notice] = FrozenList()

    @do
    def claiming[E](
        self,
        agent: Identity,
        *,
        plan: Callable[[FrozenList[Held], int], Effect[ClaimPlan, E]],
        base: Commit | None,
        worktree: WorktreeRoot,
    ) -> Steps[ClaimResult, E]:
        planned = yield from plan(self._holds, DEFAULT_MAX_PER_AGENT)
        match planned.grant:
            case None:
                return ClaimResult(
                    granted=FrozenList(),
                    conflicts=planned.conflicts,
                    error=planned.error,
                )
            case grant:
                held = Held(
                    id=HoldId(len(self._holds) + 1),
                    holder=agent,
                    terms=grant.terms,
                    fingerprint=grant.fingerprint,
                    base=base,
                    worktree=worktree,
                    expires_at=DEFAULT_TTL,
                )
                self._holds = FrozenList(*self._holds, held)
                return ClaimResult(
                    granted=FrozenList(held),
                    conflicts=FrozenList(),
                    error=None,
                )

    def renew(
        self,
        agent: AgentName,
        *,
        renewable: Callable[[Held], bool],
    ) -> int:
        matching_renewable = filter(renewable, self.holds_for(agent))
        items = FrozenList.of(matching_renewable)
        return len(items)

    def release(
        self,
        agent: AgentName,
        *,
        revise: Callable[[Held], Held | None],
    ) -> int:
        kept = FrozenList.of(
            revised
            for held in self._holds
            if (revised := revise(held) if held.agent == agent else held)
            is not None
        )
        released = len(self._holds) - len(kept)
        self._holds = kept
        return released

    def holds_for(self, agent: AgentName) -> OrderedSequence[Held]:
        return FrozenList.of(
            held for held in self._holds if held.agent == agent
        )

    def active(self) -> FrozenList[Held]:
        return self._holds

    def drift(self, plan: Callable[[FrozenList[Held]], Drift]) -> int:
        found = plan(self._holds)
        rebased = FrozenOrderedDict.of_pairs(
            (each.hold, each) for each in found.rebased
        )
        self._holds = FrozenList.of(
            amend(
                held, to(Held, fingerprint=moved.fingerprint, base=moved.base)
            )
            if (moved := rebased.get(held.id)) is not None
            else held
            for held in self._holds
        )
        self._notices = FrozenList(
            *self._notices,
            *(
                Notice(
                    id=len(self._notices) + number,
                    hold=message.hold,
                    agent=message.agent,
                    message=message.text,
                )
                for number, message in enumerate(found.messages, 1)
            ),
        )
        return len(found.messages)

    def notices(self, agent: AgentName) -> FrozenList[Notice]:
        found = FrozenList.of(
            notice for notice in self._notices if notice.agent == agent
        )
        self._notices = FrozenList.of(
            notice for notice in self._notices if notice.agent != agent
        )
        return found


@final
@record
class _GraphRead:
    root: Synced
    files: FrozenOrderedDict[RepoPath, ParsedFile]
    edges: FrozenList[Edge]
    collection: PytestDiscovery
    indexed: FrozenOrderedSet[SymbolId] = FrozenOrderedSet()

    def stored_symbols(self) -> OrderedSequence[Symbol]:
        return FrozenList.of(
            symbol for file in self.files.values() for symbol in file.symbols
        )

    def definitions(self, targets: EditSources) -> OrderedSequence[Symbol]:
        return FrozenList.of(
            symbol
            for symbol in self.stored_symbols()
            if symbol.id in targets.symbols or symbol.id.path in targets.modules
        )

    def covered(self, targets: OrderedSet[SymbolId]) -> OrderedSet[SymbolId]:
        return self.indexed & targets

    def direct_uses(self, sources: EditSources) -> Graph:
        current = self.definitions(sources)
        seeds = FrozenOrderedSet.of(symbol.id for symbol in current)
        edges = FrozenList.of(
            edge for edge in self.symbol_edges() if edge.src in seeds
        )
        visible = seeds | FrozenOrderedSet.of(edge.dst for edge in edges)
        return Graph.of(
            symbols=FrozenList.of(
                symbol
                for symbol in self.stored_symbols()
                if symbol.id in visible
            ),
            edges=edges,
        )

    def _fixtures(self) -> FrozenList[Edge]:
        sites = self.files.values()
        tree = file_tree(FrozenList.of(self.files))
        input_fixture_edges = fixture_edges(
            FrozenList.of(req for site in sites for req in site.requests),
            fixtures=FrozenList.of(
                each for site in sites for each in site.fixtures
            ),
            tree=tree,
            collection=self.collection,
            inherited=self.edges,
        )
        return FrozenList.of(input_fixture_edges)

    def symbol_edges(self) -> FrozenList[Edge]:
        return FrozenList(*self.edges, *self._fixtures())

    def caller_ids(
        self,
        targets: OrderedSequence[SymbolId],
    ) -> OrderedSequence[SymbolId]:
        known = FrozenOrderedSet.of(
            symbol.id for symbol in self.stored_symbols()
        )
        return FrozenList.of(
            edge.src
            for edge in self.symbol_edges()
            if edge.dst in targets and edge.src in known
        )

    def mentions(self) -> Mentions:
        return Mentions(
            literals=FrozenOrderedDict.of_pairs(
                found
                for each in self.files.values()
                for found in each.literals.items()
            ),
            position_readers=FrozenOrderedSet.of(
                reader
                for each in self.files.values()
                for reader in each.position_readers
            ),
        )

    def _imports(self) -> Iterator[ImportedPath]:
        return chain.from_iterable(file.imports for file in self.files.values())

    def source_imports(
        self,
        targets: OrderedSet[str],
    ) -> Iterator[ImportedPath]:
        requests = chain.from_iterable(
            file.requests for file in self.files.values()
        )
        return chain(
            (
                found
                for found in self._imports()
                if found.anchor is Anchor.SOURCES and found.target in targets
            ),
            plugin_imports(requests),
        )

    def file_imports(self, packages: PackageGraph) -> ImportRows:
        items_imports = FrozenList.of(self._imports())
        files = FrozenList.of(map(str, self.files))
        return import_rows(
            items_imports,
            names=FrozenList(),
            files=files,
            packages=packages,
        )

    def changed_rows(
        self,
        paths: OrderedSet[RepoPath],
        *,
        packages: PackageGraph,
    ) -> ChangedRows:
        named = FrozenOrderedSet.of(str(path) for path in paths)
        rows = self.file_imports(packages)
        mentions = self.mentions()
        return ChangedRows(
            paths=FrozenOrderedSet.of(paths),
            imports=ImportRows(
                files=FrozenList.of(
                    each for each in rows.files if each.owner.path in paths
                ),
                third_party=FrozenOrderedDict.of_pairs(
                    (path, parties)
                    for path, parties in rows.third_party.items()
                    if path in named
                ),
            ),
            symbols=FrozenList.of(
                symbol
                for symbol in self.stored_symbols()
                if symbol.id.path in paths
            ),
            mentions=Mentions(
                literals=FrozenOrderedDict.of_pairs(
                    (src, found)
                    for src, found in mentions.literals.items()
                    if src.path in paths
                ),
                position_readers=FrozenOrderedSet.of(
                    reader
                    for reader in mentions.position_readers
                    if reader.path in paths
                ),
            ),
            touching=FrozenList.of(
                edge
                for edge in self.edges
                if edge.src.path in paths or edge.dst.path in paths
            ),
            fixtures=self._fixtures(),
        )


class DeferredIndex(Protocol):
    def contents(self) -> IndexContents: ...


class _GraphState(ABC):
    def __init__(self) -> None:
        self.views: CallLog = CallLog()
        self._collection: PytestDiscovery = DEFAULT_DISCOVERY
        self._stamp: str | None = None
        self._environment: tuple[Digest, Environment] | None = None
        self._edges: FrozenList[Edge] = FrozenList()
        self._files: FrozenOrderedDict[str, ReadFile] = FrozenOrderedDict()
        self._recordings: FrozenOrderedDict[RepoPath, Recording] = (
            FrozenOrderedDict()
        )

    def update(
        self,
        _parser: Digest | None,
    ) -> AbstractContextManager[_GraphState]:
        return nullcontext(self)

    def wants_index(self, stamp: str) -> bool:
        return self._stamp != stamp

    def unread(
        self,
        present: OrderedMapping[str, FileStat],
        *,
        status: WorktreeStatus,
    ) -> OrderedMapping[str, FileStat]:
        return to_read(self._files, present=present, status=status)

    def load_index(
        self,
        stamp: str,
        *,
        contents: Callable[[], IndexContents | DeferredIndex],
    ) -> bool:
        if self._stamp == stamp:
            return False
        self._stamp = stamp
        match contents():
            case IndexContents(edges=edges):
                self._edges = edges
            case documents:
                self._edges = documents.contents().edges
        return True

    def store(
        self,
        present: OrderedMapping[str, FileStat],
        *,
        read: ReadChanges,
        prepared: ParsedFiles,
        collection: PytestDiscovery,
        status: WorktreeStatus,
    ) -> SyncReport:
        self._collection = collection
        stale = to_read(self._files, present=present, status=status)
        fresh = FrozenOrderedDict.of_pairs(
            (file.path, file) for file in read(stale)
        )
        self._files = FrozenOrderedDict.of_pairs(
            (path, file)
            for path, file in (self._files | fresh).items()
            if path in present
        )
        missing = sum(
            1
            for file in fresh.values()
            if parse_identity(file.path, data=file.data) not in prepared
        )
        return SyncReport(files=len(present), parsed=missing, removed=0)

    def record(self, _run: str, /, *, recordings: Iterable[Recording]) -> None:
        self._recordings = FrozenOrderedDict(
            *self._recordings.items(),
            *((each.test, each) for each in recordings),
        )

    def shared_of(self, run: str | RepoPath, /) -> FrozenList[Recording]:
        match run:
            case RepoPath():
                found = self._recordings.get(run)
                return FrozenList(found) if found is not None else FrozenList()
            case _:
                pass
        return FrozenList.of(self._recordings.values())

    def recorded_tests(
        self,
        symbol_ids: Iterable[SymbolId],
        /,
    ) -> OrderedSequence[RecordedTest]:
        return recorded_tests_for(self._recordings, symbol_ids=symbol_ids)

    def environment(
        self,
        listing: Iterable[str],
        *,
        digest: Digest,
        scan: Callable[[], Environment],
    ) -> Environment:
        match self._environment:
            case (kept, found) if (
                kept == digest and found.listing == FrozenList.of(listing)
            ):
                return found
            case _:
                scanned = scan()
                self._environment = (digest, scanned)
                return scanned

    @abstractmethod
    def synced(self) -> Synced: ...


@final
class FakeGraph(_GraphState):
    def _reader(self) -> _GraphRead:
        return _GraphRead(
            root=self.synced(),
            files=FrozenOrderedDict.of_pairs(
                (path, parsed(path, data=file.data, parsers=parser_for))
                for file in self._files.values()
                if isinstance(path := parse_path(file.path), RepoPath)
            ),
            edges=self._edges,
            collection=self._collection,
        )

    def stored_symbols(self) -> OrderedSequence[Symbol]:
        return self._reader().stored_symbols()

    def symbols_by_id(
        self,
        symbol_ids: Iterable[SymbolId],
    ) -> OrderedMapping[SymbolId, Symbol]:
        wanted = FrozenOrderedSet.of(symbol_ids)
        return FrozenOrderedDict.of_pairs(
            (symbol.id, symbol)
            for symbol in self.stored_symbols()
            if symbol.id in wanted
        )

    def direct_uses(self, sources: EditSources) -> Graph:
        return self._reader().direct_uses(sources)

    def pinned(self) -> AbstractContextManager[_GraphRead]:
        self.views.add("pinned")
        return nullcontext(self._reader())

    @override
    def synced(self) -> Synced:
        return Synced(
            index=self._stamp,
            parser=Digest("parser"),
            projection=Digest(self._stamp) if self._stamp is not None else None,
            fixture_config=fixture_config(self._collection),
            files=FrozenOrderedDict.of_pairs(
                (SyncedFilePath(path), Digest(file.hash))
                for path, file in self._files.items()
            ),
        )

    def edges_to(
        self,
        symbol_id: SymbolId,
        *,
        kinds: Iterable[EdgeKind] | None = None,
    ) -> OrderedSequence[Edge]:
        allowed = FrozenOrderedSet.of(kinds) if kinds is not None else None
        return FrozenList.of(
            edge
            for edge in self._edges
            if edge.dst == symbol_id
            and (allowed is None or edge.kind in allowed)
        )

    def edges_from(
        self,
        symbol_id: SymbolId,
        *,
        kinds: Iterable[EdgeKind] | None = None,
    ) -> OrderedSequence[Edge]:
        allowed = FrozenOrderedSet.of(kinds) if kinds is not None else None
        return FrozenList.of(
            edge
            for edge in self._edges
            if edge.src == symbol_id
            and (allowed is None or edge.kind in allowed)
        )


@final
@stateful
class FakeView:
    state: IndexState
    load: Callable[[], IndexContents]
    working: ParsedFiles = FrozenOrderedDict()

    def contents(self) -> IndexContents:
        return self.load()

    @staticmethod
    def superseded() -> bool:
        return False

    @staticmethod
    def loading() -> Effect[None, OSError]:
        return settled(Ok(None))

    @staticmethod
    def superseding() -> Effect[bool]:
        return settled(Ok(False))


class IndexPresence(Enum):
    PRESENT = "present"
    MISSING = "missing"


class _Rooted(Protocol):
    @property
    def root(self) -> Path: ...


@final
@stateful
class FakeIndex:
    stored: IndexContents
    presence: IndexPresence = IndexPresence.PRESENT
    stamped: str = INDEX_STAMP
    failed: FailedBuild | None = None
    log: CallLog = field(default_factory=CallLog)
    views: CallLog = field(default_factory=CallLog)
    mounted: FrozenList[Dependency] = field(default_factory=FrozenList)
    indexed: IndexedDependencies = field(default_factory=FrozenOrderedDict)

    @staticmethod
    def status() -> IndexStatus:
        return IndexStatus()

    @staticmethod
    def reading_status() -> Effect[IndexStatus, OSError]:
        return settled(Ok(IndexStatus()))

    def viewing(self) -> Effect[FakeView]:
        found = self.view()
        return settled(Ok(found))

    def view(self) -> FakeView:
        self.views.add("view")
        return FakeView(
            load=self.contents,
            state=IndexState(
                stamp=self.stamped,
                dependencies=self.mounted,
                built=self.built(),
                last=self.last_build(),
                indexed=self.indexed,
            ),
        )

    def mounted_dependencies(self) -> Iterator[Dependency]:
        return iter(self.mounted)

    def built(self) -> IndexMeta | None:
        return (
            self.stored.meta if self.presence is IndexPresence.PRESENT else None
        )

    def contents(self) -> IndexContents:
        return self.stored

    def rebuild(self, root: Path, /) -> bool:
        self.log.add("rebuild", root)
        return True

    def last_build(self) -> Build | None:
        return self.failed or self.built()

    def _built(self, taken: BuildSources, *, root: Path) -> FakeView:
        self.log.add("build", root, taken)
        return self.view()

    def building[E](
        self,
        request: _Rooted,
        /,
        *,
        sourcing: Effect[BuildSources, E],
    ) -> Effect[FakeView, E]:
        return sourcing >> partial(self._built, root=request.root)
