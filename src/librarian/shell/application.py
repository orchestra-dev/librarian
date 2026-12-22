from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import replace
from enum import Enum
from functools import cache, partial
from hashlib import sha256
from itertools import accumulate, chain, repeat
from pathlib import Path, PurePath
from typing import Final, Protocol, final
lazy from collections.abc import Callable, Generator, Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record, stateful
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.agents import Session, name_of
from librarian.core.check import (
    Decision,
    Proposed,
    combined,
    config_proposed,
    decide,
    proposed,
    renewable,
)
from librarian.core.claims import (
    ClaimResult,
    Terms,
    check_commit,
    dropped,
    edit_sources,
    owner_of,
    plan_claim,
    released,
    resolve,
    touching,
)
from librarian.core.codemap import (
    CodeMap,
    MapFile,
    NoMergeBase,
    code_symbols,
    relationships,
)
from librarian.core.collection import (
    DEFAULT_DISCOVERY,
    Miscollected,
    PytestDiscovery,
    fixture_config,
)
from librarian.core.declarations import Misdeclared
from librarian.core.dependencies import (
    dependencies,
    dependency_refused,
)
from librarian.core.digests import (
    Digest,
    FileDigest,
    Mode,
    chunks_digest,
    source_chunks,
    tree_ids,
)
from librarian.core.graph import Impact, Walk, start_walk, step, test_candidates
from librarian.core.grouping import group
from librarian.core.hermetic import EnvironmentFailed
from librarian.core.holds import (
    AgentName,
    Commit,
    EditScope,
    WorktreeRoot,
)
from librarian.core.imports import uncertain_targets
from librarian.core.indexers import (
    BuildSources,
    Commands,
    Detect,
    Disabled,
    IndexSource,
    compatible_index,
    given,
    index_setting,
    indexed,
    project_name,
    stale,
)
from librarian.core.inventory import (
    DEFAULT_INVENTORY,
    NO_INVENTORY,
    NO_INVOCATION,
    STALE_SNAPSHOT,
    InventoryReport,
    InventoryStatus,
    RunnerInventory,
    TestInventory,
    assess_inventory,
)
from librarian.core.keys import (
    KEY_FORMAT,
    GraphChanged,
    IndexBehind,
    Indexed,
    IndexerMissing,
    KeyingRefused,
    NoIndex,
    Opened,
    Pins,
    Snapshot,
    index_behind,
    interpreter_lags,
    lock_of,
    python_pin,
    unindexed,
    without_names,
)
from librarian.core.languages import spec_for
from librarian.core.lockfiles import Configs, third_party_paths
from librarian.core.notices import AgentAt, Author, by_others, since_base
from librarian.core.packages import NO_PACKAGES, DuplicatePackage, package_graph
from librarian.core.resync import (
    Current,
    Mentions,
    Since,
    SyncedFilePath,
    carried,
    config_digests,
    resynced,
    stale_configs,
)
from librarian.core.selection import Graph, import_graph, tree_files
from librarian.core.settings import (
    NO_KEYS,
    ConfigFiles,
    config_format,
    config_settings,
)
from librarian.core.symbols import (
    TOPLEVEL,
    QualName,
    Symbol,
    SymbolId,
    body_of,
    extract,
    parse_qualname,
)
from librarian.core.sync import IndexRefresh, Refresh, graphed, read_files
from librarian.core.tree import (
    ROOT,
    InvalidPath,
    Language,
    RepoPath,
    Segment,
    classify,
    file_tree,
    is_bytecode,
    language_of,
    mounted_tree,
    parse_path,
    parse_paths,
)
from librarian.core.writes import WriteRequest, new_content
from librarian.shell.environment import (
    ProjectLock,
    dist_infos,
    environment,
    environment_digest,
)
from librarian.shell.infrastructure.checkout import Checkout
from librarian.shell.infrastructure.graph import GraphStore
from librarian.shell.infrastructure.holds import HoldStore
from librarian.shell.infrastructure.index import (
    Indexer,
    IndexFiles,
    IndexView,
    ProcessIndexer,
    dependency_cache,
    indexer_cache,
)
from librarian.shell.infrastructure.installed import InstalledFiles
from librarian.shell.infrastructure.inventory import read_inventory
from librarian.shell.infrastructure.notes import (
    KINDS,
    RecordingNotes,
    outcomes_at,
    prune_runs,
    sync,
)
from librarian.shell.infrastructure.outcome_notes.transport import (
    SnapshotRemote,
)
from librarian.shell.infrastructure.trees import TrackedTree, TreeSync
from librarian.shell.installations import installed
from librarian.shell.manifests import (
    LOCKFILE,
    PYPROJECT_PATH,
    ConfigReads,
    collection_ignores,
    config_value,
    read_declarations,
)
from librarian.shell.tracked_files import mounted_digests
from librarian.shell.version import VERSION
lazy from librarian.core import resync
lazy from librarian.core.affects import RecordedTest, granted_writes, hold_tests
lazy from librarian.core.agents import Identity
lazy from librarian.core.claims import (
    ClaimPlan,
    EditSources,
    Held,
    Owned,
    Owner,
    Target,
    UnknownSymbol,
)
lazy from librarian.core.declared_reads import misdeclared
lazy from librarian.core.dependencies import Dependency, Installed
lazy from librarian.core.dependency_graph import dependency_graph
lazy from librarian.core.diff import Change
lazy from librarian.core.edges import Edge, EdgeKind
lazy from librarian.core.hermetic import (
    PytestProfile,
    PytestResult,
    TreeRun,
    Unrunnable,
)
lazy from librarian.core.imports import ImportedPath, UncertainImports
lazy from librarian.core.indexers import Build, Indexing, IndexPlan
lazy from librarian.core.keys import Interpreter, Key
lazy from librarian.core.lockfiles import Environment
lazy from librarian.core.notices import Drift, Notice
lazy from librarian.core.observations import Refused, Synced
lazy from librarian.core.outcomes import Noted
lazy from librarian.core.packages import PackageGraph
lazy from librarian.core.recordings import (
    CaseRecording,
    CodeStart,
    ModuleRecording,
    ModuleStart,
    Recording,
    Start,
    Started,
    UnknownModule,
    UnparsableTest,
    Unrecorded,
    declared,
    ran_by,
    started,
)
lazy from librarian.core.resync import ChangedRows
lazy from librarian.core.scip import IndexInfo
lazy from librarian.core.selection import ImportRows
lazy from librarian.core.settings import SettingDigests
lazy from librarian.core.sync import (
    FileStat,
    ReadFile,
    SyncReport,
    WorktreeStatus,
)
lazy from librarian.core.tree import FileTree
lazy from librarian.core.units import UnknownTest
lazy from librarian.shell.index_inputs import IndexInput
lazy from librarian.shell.infrastructure.callers import (
    CallerStore,
    callers_path,
)
lazy from librarian.shell.infrastructure.inventory import save_inventory
lazy from librarian.shell.infrastructure.notes import OutcomeValues
lazy from librarian.shell.outcome_publication import (
    publish,
    retire,
)
lazy from librarian.shell.outcome_request import Publication
lazy from librarian.shell.process_environment import (
    EnvironmentVariables,
    ProcessEnvironment,
)

DB_ENV: Final = "LIBRARIAN_DB"
INDEX_ENV: Final = "LIBRARIAN_SCIP"
MODULE_CODE: Final = "<module>"
PYTEST_CACHE: Final = Segment(".pytest_cache")
PYTHON_VERSION: Final = RepoPath(
    parts=FrozenList((Segment(".python-version"),))
)


def _settings(path: RepoPath, *, data: bytes | None) -> SettingDigests:
    match data:
        case None:
            return NO_KEYS
        case _:
            return config_settings(
                config_value(path, data=data),
                content=Digest(sha256(data).hexdigest()),
            )


def _proposed(path: str, *, old: bytes | None, new: bytes | None) -> Proposed:
    match parse_path(path):
        case RepoPath() as found if config_format(found) is not None:
            return config_proposed(
                proposed(found, old=old, new=new),
                path=found,
                before=_settings(found, data=old),
                after=_settings(found, data=new),
            )
        case RepoPath() as found:
            return proposed(found, old=old, new=new)
        case _:
            return Proposed(changes=FrozenList(), edits=FrozenOrderedSet())


def _declared(
    snapshot: Snapshot,
    *,
    reads: ConfigReads,
) -> Snapshot | Misdeclared:
    match read_declarations(reads.value(PYPROJECT_PATH)):
        case Misdeclared() as wrong:
            return wrong
        case declarations:
            declared = replace(snapshot, declarations=declarations)
            return misdeclared(declared) or declared


def _diff(
    path: str,
    *,
    old: bytes | None,
    new: bytes | None,
) -> FrozenList[Change]:
    return _proposed(path, old=old, new=new).changes


class Code(Protocol):
    @property
    def co_filename(self) -> str: ...

    @property
    def co_name(self) -> str: ...

    @property
    def co_firstlineno(self) -> int: ...


class Worktree(Protocol):
    @property
    def root(self) -> Path: ...

    def relative(self, path: PurePath) -> str | None: ...

    def read(self, path: str) -> bytes | None: ...

    def read_revision(
        self,
        path: str,
        *,
        revision: str = "HEAD",
    ) -> bytes | None: ...

    def read_staged(self, path: str) -> bytes | None: ...

    def staged_paths(self) -> OrderedSequence[str]: ...

    def status(self) -> WorktreeStatus: ...

    def tracked_files(
        self,
        *,
        status: WorktreeStatus | None = None,
    ) -> FrozenList[str]: ...

    def contents(self, paths: Iterable[str]) -> OrderedMapping[str, bytes]: ...

    def stats(self, paths: Iterable[str]) -> OrderedMapping[str, FileStat]: ...

    def tree(
        self,
        *,
        mounted: Iterable[RepoPath],
    ) -> FileTree | InvalidPath: ...

    def digests(
        self,
        tree: FileTree,
        *,
        status: WorktreeStatus,
    ) -> OrderedMapping[RepoPath, FileDigest]: ...

    def digest(self, path: str) -> Digest | None: ...

    def head_commit(self) -> str | None: ...

    def merge_base(self, revision: str) -> str | NoMergeBase: ...

    def changed_paths(self, base: str) -> OrderedSequence[str]: ...

    def changed_since(
        self,
        commit: str | None,
    ) -> OrderedSequence[str] | None: ...


class Notes(Protocol):
    def put(self, recordings: Iterable[Recording]) -> None: ...


class OutcomeStore(Protocol):
    def put(self, observed: OutcomeValues) -> None: ...

    def reject_reads(self, keys: Iterable[Key]) -> None: ...

    def rejected_reads(self, keys: Iterable[Key]) -> OrderedSet[Key]: ...

    def noted(
        self,
        keys: Iterable[Key],
    ) -> OrderedMapping[Key, Noted | None]: ...


def share(recordings: Iterable[Recording], *, notes: Notes) -> None:
    notes.put(recordings)


class Holds(Protocol):
    def claim(
        self,
        agent: Identity,
        *,
        plan: Callable[[FrozenList[Held], int], ClaimPlan],
        base: Commit | None,
        worktree: WorktreeRoot,
    ) -> ClaimResult: ...

    def renew(
        self,
        agent: AgentName,
        *,
        renewable: Callable[[Held], bool],
    ) -> int: ...

    def release(
        self,
        agent: AgentName,
        *,
        revise: Callable[[Held], Held | None],
    ) -> int: ...

    def holds_for(self, agent: AgentName) -> OrderedSequence[Held]: ...

    def active(self) -> FrozenList[Held]: ...

    def drift(self, plan: Callable[[FrozenList[Held]], Drift]) -> int: ...

    def notices(self, agent: AgentName) -> FrozenList[Notice]: ...


class GraphRead(Protocol):
    @property
    def root(self) -> resync.Synced: ...

    def stored_symbols(self) -> OrderedSequence[Symbol]: ...

    def symbol_edges(self) -> FrozenList[Edge]: ...

    def mentions(self) -> Mentions: ...

    def file_imports(self, packages: PackageGraph) -> ImportRows: ...

    def source_imports(
        self,
        targets: OrderedSet[str],
    ) -> Iterable[ImportedPath]: ...

    def changed_rows(
        self,
        paths: OrderedSet[RepoPath],
        *,
        packages: PackageGraph,
    ) -> ChangedRows: ...


class SymbolGraph(Protocol):
    def load_index(
        self,
        stamp: str,
        *,
        contents: Callable[[], IndexInput],
    ) -> bool: ...

    def stale(
        self,
        present: OrderedMapping[str, FileStat],
        *,
        status: WorktreeStatus,
    ) -> OrderedMapping[str, FileStat]: ...

    def store(
        self,
        present: OrderedMapping[str, FileStat],
        *,
        read: Iterable[ReadFile],
        collection: PytestDiscovery,
        untracked: OrderedSet[str],
    ) -> SyncReport: ...

    def symbols_by_id(
        self,
        symbol_ids: Iterable[SymbolId],
    ) -> OrderedMapping[SymbolId, Symbol]: ...

    def stored_symbols(self) -> OrderedSequence[Symbol]: ...

    def direct_uses(self, sources: EditSources) -> Graph: ...

    def pinned(self) -> AbstractContextManager[GraphRead]: ...

    def environment(
        self,
        listing: Iterable[str],
        *,
        digest: Digest,
        scan: Callable[[], Environment],
    ) -> Environment: ...

    def synced(self) -> resync.Synced: ...

    def edges_to(
        self,
        symbol_id: SymbolId,
        *,
        kinds: Iterable[EdgeKind] | None = None,
    ) -> OrderedSequence[Edge]: ...

    def edges_from(
        self,
        symbol_id: SymbolId,
        *,
        kinds: Iterable[EdgeKind] | None = None,
    ) -> OrderedSequence[Edge]: ...

    def record(
        self,
        run: str,
        /,
        *,
        recordings: Iterable[Recording],
    ) -> None: ...

    def shared_of(self, run: str | RepoPath, /) -> FrozenList[Recording]: ...

    def recorded_tests(
        self,
        symbol_ids: Iterable[SymbolId],
        /,
    ) -> OrderedSequence[RecordedTest]: ...


class Index(Protocol):
    def view(self) -> IndexView: ...

    def mounted_dependencies(self) -> Iterator[Dependency]: ...

    def last_build(self) -> Build | None: ...

    def rebuild(self, root: Path, /) -> bool: ...

    def build(
        self,
        root: Path,
        /,
        *,
        plan: IndexPlan,
        indexer: Indexer,
        snapshot: Callable[[], BuildSources],
    ) -> Build | None: ...


class Tree(Protocol):
    def synced(self) -> TreeSync | EnvironmentFailed: ...

    def indexing(
        self,
    ) -> AbstractContextManager[TreeSync | EnvironmentFailed]: ...

    def run(
        self,
        snapshot: Snapshot,
        /,
        *,
        profile: PytestProfile,
    ) -> AbstractContextManager[TreeRun | Unrunnable]: ...

    def pytest(
        self,
        snapshot: Snapshot,
        arguments: Iterable[str],
        /,
        *,
        profile: PytestProfile,
    ) -> PytestResult | Unrunnable: ...

    def installed(self) -> FrozenList[Installed]: ...

    def interpreter(self) -> Interpreter | None: ...


@final
@stateful
class CaseRun:
    path: Path
    test: str
    case: str | None
    codes: FrozenList[Code]
    opened: FrozenOrderedSet[Path]


@final
@stateful
class ModuleRun:
    path: Path
    codes: FrozenList[Code]
    opened: FrozenOrderedSet[Path]


@final
@stateful
class SessionRuns:
    modules: FrozenList[ModuleRun]
    cases: FrozenList[CaseRun]


@final
@record
class RunRecordings:
    recordings: FrozenList[Recording]
    unrecorded: FrozenList[Unrecorded]


@final
@record
class Recorded:
    commit: Commit
    started: Started
    symbols: FrozenOrderedDict[SymbolId, Symbol]
    sources: FrozenOrderedDict[str, RepoPath]
    data: FrozenOrderedDict[Path, RepoPath]


def _indexed(built: IndexInfo | None) -> Indexed | NoIndex:
    match built:
        case None:
            return NoIndex()
        case _:
            return Indexed.by(built.commands)


def _indexed_sources(built: IndexInfo | None) -> FrozenOrderedSet[RepoPath]:
    return (
        FrozenOrderedSet(row.path for row in built.files)
        if built is not None
        else FrozenOrderedSet()
    )


def _start(code: Code, *, path: RepoPath) -> Start:
    if code.co_name == MODULE_CODE:
        return ModuleStart(path=path)
    return CodeStart(path=path, line=code.co_firstlineno)


def _starts(
    codes: Iterable[Code],
    *,
    sources: OrderedMapping[str, RepoPath],
) -> OrderedSet[Start]:
    return FrozenOrderedSet(
        _start(code, path=path)
        for code in codes
        if (path := sources.get(code.co_filename)) is not None
    )


NO_CANDIDATES: Final[FrozenOrderedSet[SymbolId]] = FrozenOrderedSet()


def affected(
    symbols: Iterable[SymbolId],
    *,
    users: Callable[[SymbolId], Iterable[Edge]],
    depth: int | None = None,
    inventory: TestInventory = NO_INVENTORY,
    candidates: OrderedSet[SymbolId] = NO_CANDIDATES,
) -> Impact:
    def advance(walk: Walk, _: None) -> Walk:
        return step(
            walk,
            uses=chain.from_iterable(map(users, walk.frontier)),
            depth=depth,
        )

    initial = start_walk(FrozenList(symbols), depth=depth)
    walks = accumulate(repeat(None), advance, initial=initial)
    result = next(walk for walk in walks if not walk.frontier)
    return Impact(
        reach=result.reached,
        tests=FrozenOrderedDict(
            (test, cases)
            for test, cases in inventory.units.items()
            if test in result.seen
        ),
        candidates=FrozenList(sorted(result.seen & candidates)),
        collection=inventory.report,
    )


class Notification(Enum):
    SEND = "send"
    SKIP = "skip"


@final
@record
class MapChanges:
    changes: FrozenList[Change] = FrozenList()
    unmapped: FrozenList[str] = FrozenList()
    paths: FrozenList[MapFile] = FrozenList()


class InterpreterEvidence(Enum):
    PROBE = 1
    OMIT = 2


class IndexPolicy(Enum):
    EXISTING = "existing"
    BUILD_IF_NEEDED = "build_if_needed"


class Discovery(Enum):
    ENCLOSING = "enclosing"
    ROOT = "root"


def _unindexed(
    snapshot: Snapshot,
    *,
    plan: IndexPlan,
    view: IndexView,
) -> NoIndex | IndexerMissing | IndexBehind | None:
    built = view.built
    if built is not None and (
        not compatible_index(built)
        or built.indexers != snapshot.pins.indexers
        or Indexed.by(built.commands) != snapshot.pins.index
    ):
        return IndexerMissing(commands=plan.commands)
    return unindexed(
        snapshot.pins.index,
        planned=plan.commands,
        last=view.last,
    ) or (
        index_behind(built, files=snapshot.files) if built is not None else None
    )


@final
@stateful
class KeyView:
    synced: resync.Synced
    plan: IndexPlan
    snapshot: Callable[[Since | None], Snapshot | KeyingRefused]


@final
@record
class _Verification:
    plan: IndexPlan
    collection: PytestDiscovery | Miscollected


def _fixtures(collection: PytestDiscovery | Miscollected) -> PytestDiscovery:
    return (
        collection
        if isinstance(collection, PytestDiscovery)
        else DEFAULT_DISCOVERY
    )


def _discovered(
    snapshot: Snapshot,
    *,
    collection: PytestDiscovery | Miscollected,
    reads: ConfigReads,
) -> Snapshot | Miscollected | GraphChanged:
    match collection:
        case Miscollected() as wrong:
            return wrong
        case settings:
            resolved = collection_ignores(
                settings, files=tree_files(snapshot.tree), reads=reads
            )
            if not reads.matches(snapshot.files):
                return GraphChanged()
            return replace(snapshot, collection=resolved)


@final
@stateful
class _Sources:
    index: IndexView
    graph: GraphRead
    checkout: Worktree
    reads: ConfigReads
    interpreter: InterpreterEvidence = InterpreterEvidence.PROBE

    def uncertain_imports(self, snapshot: Snapshot) -> UncertainImports:
        targets = FrozenOrderedDict(
            uncertain_targets(
                snapshot.collection, layout=snapshot.graph.files.modules
            )
        )
        if not targets:
            return FrozenOrderedDict()
        sites = self.graph.source_imports(FrozenOrderedSet(targets))
        return FrozenOrderedDict.of(
            group(
                (owner, issue)
                for site in sites
                if (issue := targets.get(site.target)) is not None
                for owner in snapshot.graph.files.executors(site)
            )
        )

    def tree(self) -> FileTree | InvalidPath:
        return mounted_tree(self.reads.tracked, mounted=self.index.mounted())

    def digests(
        self,
        tree: FileTree,
        *,
        status: WorktreeStatus,
    ) -> OrderedMapping[RepoPath, FileDigest]:
        tracked = self.checkout.digests(tree, status=status)
        paths = FrozenList(self.index.mounted())
        if not paths:
            return tracked
        stored = self.graph.root.files
        mounted = FrozenOrderedDict(
            (path, FileDigest(content=found, mode=Mode.REGULAR))
            for path in paths
            if (found := stored.get(SyncedFilePath(str(path)))) is not None
        )
        return FrozenOrderedDict.of(tracked) | mounted

    def same_files(self, tree: FileTree, *, status: WorktreeStatus) -> bool:
        present = status.tracked | FrozenOrderedSet(
            map(str, self.index.mounted())
        )
        return present == FrozenOrderedSet(
            str(file.path) for file in tree_files(tree)
        )

    def _matches(self, path: RepoPath, digest: FileDigest | None) -> bool:
        name = SyncedFilePath(str(path))
        parsed = self.graph.root.files.get(name)
        if digest is None:
            return parsed is None
        if digest.mode is Mode.SYMLINK:
            return parsed == self.checkout.digest(name)
        return parsed == digest.content

    def changed(
        self,
        snapshot: Snapshot,
        *,
        collection: PytestDiscovery,
    ) -> GraphChanged | None:
        root = self.graph.root
        if root.index is None:
            return None
        if (
            root.index != self.index.stamp
            or root.projection is None
            or root.fixture_config != fixture_config(collection)
        ):
            return GraphChanged()
        if not all(
            self._matches(file.path, snapshot.files.get(file.path))
            for file in tree_files(snapshot.tree)
            if spec_for(str(file.path)) is not None
        ):
            return GraphChanged()
        return None


@final
@stateful
class Librarian:
    checkout: Worktree
    holds: Holds
    graph: SymbolGraph
    notes: Notes
    outcomes: OutcomeStore
    index: Index
    indexer: Indexer
    tree: Tree
    indexers: Indexing = Detect()
    collection_error: Miscollected | None = None
    inventory_path: Path | None = None

    @classmethod
    def at(
        cls,
        start: Path,
        *,
        environment: EnvironmentVariables,
        discovery: Discovery = Discovery.ENCLOSING,
    ) -> Librarian | None:
        checkout = Checkout.at(start, environment=environment)
        if checkout is None or (
            discovery is Discovery.ROOT and not checkout.is_root(start)
        ):
            return None
        override = environment.get(DB_ENV)
        path = checkout.graph_database(override)
        tree = TrackedTree.of(checkout.repository)
        return cls(
            checkout=checkout,
            inventory_path=path.with_name(f"{path.name}.pytest-inventory"),
            collection_error=(
                Miscollected(
                    reason="Unset PYTEST_ADDOPTS before computing test keys"
                )
                if environment.get("PYTEST_ADDOPTS") is not None
                else None
            ),
            holds=HoldStore(path=checkout.holds_database(override)),
            graph=GraphStore.open(path),
            notes=RecordingNotes(repository=checkout.repository),
            outcomes=outcomes_at(checkout.repository, environment=environment),
            index=IndexFiles.beside(
                path,
                override=environment.get(INDEX_ENV),
                cache=dependency_cache(environment),
            ),
            indexer=ProcessIndexer.beside(
                path,
                installs=indexer_cache(environment),
                venv=tree.venv,
            ),
            tree=tree,
        )

    def _config_reads(self) -> ConfigReads:
        return ConfigReads(
            self.checkout.contents, tracked=self.checkout.tracked_files()
        )

    def refresh(self) -> Refresh:
        return self._refreshed(self.checkout.status(), view=self.index.view())

    def _refreshed(
        self,
        status: WorktreeStatus,
        *,
        view: IndexView,
        collection: PytestDiscovery | Miscollected | None = None,
    ) -> Refresh:
        reindexed = self.graph.load_index(view.stamp, contents=view.load)
        checkout = self.checkout
        mounted = InstalledFiles(view.dependencies)
        paths = checkout.tracked_files(status=status)
        tracked = checkout.stats(graphed(paths))
        present = FrozenOrderedDict(
            chain(tracked.items(), mounted.stats().items())
        )
        stale = self.graph.stale(present, status=status)
        read = read_files(
            stale, contents=self._contents(FrozenList(stale), mounted=mounted)
        )
        selected = (
            collection
            if collection is not None
            else ConfigReads(
                checkout.contents, tracked=status.tracked
            ).collection
        )
        return Refresh(
            files=self.graph.store(
                present,
                read=read,
                collection=_fixtures(selected),
                untracked=status.untracked,
            ),
            index=IndexRefresh.PERFORMED
            if reindexed
            else IndexRefresh.UNCHANGED,
        )

    def _contents(
        self,
        paths: OrderedSequence[str],
        *,
        mounted: InstalledFiles,
    ) -> FrozenOrderedDict[str, bytes]:
        return mounted.contents(paths) | self.checkout.contents(
            FrozenList(path for path in paths if path not in mounted.files)
        )

    def _current(self) -> SymbolGraph:
        _ = self._reindex(())
        _ = self.refresh()
        return self.graph

    def symbols(self, path: str) -> FrozenList[Symbol]:
        match parse_path(path), self.checkout.read(path):
            case RepoPath() as found, bytes() as data:
                return FrozenList(extract(found, source=data).values())
            case _:
                return FrozenList()

    def diff(self, path: str, *, revision: str = "HEAD") -> FrozenList[Change]:
        return _diff(
            path,
            old=self.checkout.read_revision(path, revision=revision),
            new=self.checkout.read(path),
        )

    def _base(self) -> Commit | None:
        match self.checkout.head_commit():
            case None:
                return None
            case head:
                return Commit(head)

    def _worktree(self) -> WorktreeRoot:
        return WorktreeRoot(str(self.checkout.root))

    @contextmanager
    def _sources(
        self,
        view: IndexView,
        *,
        reads: ConfigReads,
        interpreter: InterpreterEvidence = InterpreterEvidence.PROBE,
    ) -> Generator[_Sources]:
        with self.graph.pinned() as graph:
            yield _Sources(
                index=view,
                graph=graph,
                checkout=self.checkout,
                reads=reads,
                interpreter=interpreter,
            )

    def _holding(self, view: IndexView) -> Opened | InvalidPath:
        status = self.checkout.status()
        reads = ConfigReads(self.checkout.contents, tracked=status.tracked)
        _ = self._refreshed(status, view=view, collection=reads.collection)
        with self._sources(view, reads=reads) as sources:
            match sources.tree():
                case InvalidPath() as invalid:
                    return invalid
                case tree:
                    return self._linked(tree, sources=sources, status=status)

    def _snapshot(self) -> Snapshot | InvalidPath:
        match self._holding(self.index.view()):
            case Opened() as opened:
                return opened.session
            case problem:
                return problem

    def resolve(
        self,
        symbols: Iterable[SymbolId],
    ) -> OrderedMapping[SymbolId, Target] | UnknownSymbol | InvalidPath:
        match self._snapshot():
            case Snapshot() as snapshot:
                return resolve(FrozenList(symbols), graph=snapshot.graph)
            case problem:
                return problem

    def _held(
        self,
        agent: Identity,
        *,
        terms: Terms,
        opened: Opened,
    ) -> ClaimResult:
        name = name_of(agent)

        def session_plan(live: OrderedSequence[Held], cap: int) -> ClaimPlan:
            return plan_claim(
                name, terms=terms, snapshot=opened.session, live=live, cap=cap
            )

        result = self.holds.claim(
            agent,
            plan=session_plan,
            base=self._base(),
            worktree=self._worktree(),
        )
        return replace(result, unlinked=opened.unlinked)

    def _tested(
        self,
        result: ClaimResult,
        *,
        snapshot: Snapshot,
    ) -> ClaimResult:
        writes = granted_writes(result.granted, snapshot=snapshot)
        if not writes:
            return result
        recorded = self.graph.recorded_tests(writes)
        reads = self._config_reads()
        match _discovered(snapshot, collection=reads.collection, reads=reads):
            case Snapshot() as collected:
                tested = collected
            case _:
                tested = snapshot
        return replace(
            result,
            tests=hold_tests(writes, recorded=recorded, snapshot=tested),
        )

    def claim(self, agent: Identity, *, terms: Terms) -> ClaimResult:
        plan = self.build_index()
        view = self.index.view()
        match self._holding(view):
            case InvalidPath() as invalid:
                return replace(_NOTHING, error=str(invalid))
            case opened:
                if plan.commands and (
                    problem := _unindexed(opened.session, plan=plan, view=view)
                ):
                    return replace(_NOTHING, error=str(problem))
                return self._tested(
                    self._held(agent, terms=terms, opened=opened),
                    snapshot=opened.session,
                )

    def _planned(self, agent: Identity, *, terms: Terms) -> ClaimResult:
        view = self.index.view()
        _ = self._refreshed(self.checkout.status(), view=view)
        tree = self.checkout.tree(mounted=view.mounted())
        if isinstance(tree, InvalidPath):
            return replace(_NOTHING, error=str(tree))

        def edit_plan(live: OrderedSequence[Held], cap: int) -> ClaimPlan:
            graph = self.graph.direct_uses(edit_sources(terms, live=live))
            return plan_claim(
                name_of(agent),
                terms=terms,
                snapshot=EditScope(tree=tree, graph=graph),
                live=live,
                cap=cap,
            )

        return self.holds.claim(
            agent,
            plan=edit_plan,
            base=self._base(),
            worktree=self._worktree(),
        )

    def renew(self, agent: AgentName) -> int:
        return self.holds.renew(agent, renewable=renewable)

    def release(
        self,
        agent: AgentName,
        *,
        symbols: Iterable[SymbolId] = (),
    ) -> int:
        selected = FrozenOrderedSet(symbols)
        if not selected:
            return self.holds.release(agent, revise=dropped)
        match self._snapshot():
            case InvalidPath():
                return 0
            case snapshot:
                return self.holds.release(
                    agent,
                    revise=partial(
                        released,
                        symbols=selected,
                        snapshot=snapshot,
                    ),
                )

    def held(self, agent: AgentName) -> OrderedSequence[Held]:
        return self.holds.holds_for(agent)

    def who_owns(self, owned: Owned) -> OrderedSequence[Held]:
        match self._snapshot():
            case InvalidPath():
                return FrozenList()
            case snapshot:
                return touching(
                    owned, live=self.holds.active(), snapshot=snapshot
                )

    def notices(self, agent: AgentName) -> FrozenList[Notice]:
        match self._snapshot():
            case InvalidPath():
                pass
            case snapshot:
                _ = self.holds.drift(
                    partial(
                        since_base,
                        holder=AgentAt(agent=agent, worktree=self._worktree()),
                        snapshot=snapshot,
                        head=self._base(),
                    )
                )
        return self.holds.notices(agent)

    def dependents(
        self,
        symbol: SymbolId,
        *,
        kinds: Iterable[EdgeKind] | None = None,
    ) -> FrozenList[Edge]:
        return FrozenList(self._current().edges_to(symbol, kinds=kinds))

    def dependencies(
        self,
        symbol: SymbolId,
        *,
        kinds: Iterable[EdgeKind] | None = None,
    ) -> FrozenList[Edge]:
        return FrozenList(self._current().edges_from(symbol, kinds=kinds))

    def _test_candidates(
        self,
        symbols: OrderedSequence[Symbol],
        *,
        inventory: TestInventory,
    ) -> FrozenOrderedSet[SymbolId]:
        checkout = self.checkout
        files = (
            classify(path)
            for name in checkout.tracked_files(status=checkout.status())
            if isinstance(path := parse_path(name), RepoPath)
        )
        reads = self._config_reads()
        available = FrozenList(files)
        settings = reads.collection
        by_id = FrozenOrderedDict((symbol.id, symbol) for symbol in symbols)
        discovered = (
            collection_ignores(settings, files=available, reads=reads)
            if isinstance(settings, PytestDiscovery)
            else DEFAULT_DISCOVERY
        )
        return FrozenOrderedSet(
            test_candidates(by_id, discovery=discovered, inventory=inventory)
        )

    def impact(
        self,
        symbols: Iterable[SymbolId],
        *,
        depth: int | None = None,
        inventory: str = DEFAULT_INVENTORY,
    ) -> Impact:
        graph = self._current()
        stored = graph.stored_symbols()
        observed = saved_inventory(self, stored, name=inventory)
        return affected(
            symbols,
            users=graph.edges_to,
            depth=depth,
            candidates=self._test_candidates(stored, inventory=observed),
            inventory=observed,
        )

    def _keyed(
        self,
        tree: FileTree,
        *,
        sources: _Sources,
        packages: PackageGraph,
        digests: OrderedMapping[RepoPath, FileDigest],
        configs: ConfigFiles,
    ) -> Snapshot:
        rows = sources.graph.file_imports(packages)
        built = sources.index.built
        mentions = sources.graph.mentions()
        return Snapshot(
            tree=tree,
            graph=Graph.of(
                import_graph(rows.files, tree=tree),
                symbols=sources.graph.stored_symbols(),
                edges=sources.graph.symbol_edges(),
                packages=packages,
                configs=Configs.of(
                    configs.settings,
                    imports=third_party_paths(rows.third_party),
                    environment=self._environment(),
                ),
            ),
            files=FrozenOrderedDict.of(digests),
            pins=self._pins(
                digests,
                sources=sources,
            ),
            lock=lock_of(sources.reads.lock.sources),
            manifests=configs.manifests,
            syntax_errors=FrozenOrderedSet(
                built.syntax_errors if built is not None else ()
            ),
            indexed_sources=_indexed_sources(built),
            literals=mentions.literals,
            position_readers=mentions.position_readers,
        )

    def _pins(
        self,
        digests: OrderedMapping[RepoPath, FileDigest],
        *,
        sources: _Sources,
    ) -> Pins:
        built = sources.index.built
        return Pins(
            key_format=KEY_FORMAT,
            librarian=VERSION,
            python=python_pin(sources.reads.data(PYTHON_VERSION)),
            interpreter=self.tree.interpreter()
            if LOCKFILE in digests
            and sources.interpreter is InterpreterEvidence.PROBE
            else None,
            indexers=built.indexers if built is not None else FrozenList(),
            index=_indexed(built),
        )

    def _installed(self) -> FrozenList[Installed]:
        root = self.checkout.root
        return installed(root, listing=dist_infos(root))

    def _behind(self, view: IndexView, *, reads: ConfigReads) -> bool:
        built = view.built
        checkout = self.checkout
        match checkout.tree(mounted=()):
            case InvalidPath():
                return False
            case tree:
                tracked = checkout.digests(tree, status=checkout.status())
        return (
            built is not None and index_behind(built, files=tracked) is not None
        ) or self._dependencies_behind(tracked, view=view, reads=reads)

    def _dependencies_behind(
        self,
        tracked: OrderedMapping[RepoPath, FileDigest],
        *,
        view: IndexView,
        reads: ConfigReads,
    ) -> bool:
        wanted = self._dependencies(reads)
        mounted = FrozenOrderedDict(
            (path, FileDigest(content=digest, mode=Mode.REGULAR))
            for dependency in view.dependencies
            for path, digest in mounted_digests(dependency)
        )
        return (
            dependency_refused(
                wanted,
                indexes=view.dependency_indexes(wanted),
                files=FrozenOrderedDict.of(tracked) | mounted,
            )
            is not None
        )

    def _refused(
        self,
        snapshot: Snapshot,
        *,
        sources: _Sources,
        prepared: _Verification,
    ) -> KeyingRefused | None:
        if problem := _unindexed(
            snapshot, plan=prepared.plan, view=sources.index
        ):
            return problem
        lock = ProjectLock.of(sources.reads.lock, versions=snapshot.lock)
        local = self._installed()
        wanted = dependencies(lock.sources, installed=local)
        tested = self.tree.installed() if LOCKFILE in snapshot.files else ()
        return (
            interpreter_lags(snapshot.pins)
            or dependency_refused(
                wanted,
                indexes=sources.index.dependency_indexes(wanted),
                files=snapshot.files,
            )
            or lock.refused(local)
            or (lock.refused(tested) if tested else None)
            or sources.changed(
                snapshot, collection=_fixtures(prepared.collection)
            )
        )

    @contextmanager
    def verification(
        self,
        *,
        policy: IndexPolicy = IndexPolicy.EXISTING,
        indexing: Callable[[], AbstractContextManager[None]] = nullcontext,
    ) -> Generator[KeyView]:
        with indexing():
            reads = self._config_reads()
            plan = _index_plan(self.indexers, reads=reads)
            if policy is IndexPolicy.BUILD_IF_NEEDED:
                self._build_index(plan, reads=reads)
        prepared = _Verification(plan=plan, collection=reads.collection)
        view = self.index.view()
        _ = self._refreshed(
            self.checkout.status(), view=view, collection=prepared.collection
        )
        with self._sources(view, reads=reads) as sources:
            yield KeyView(
                synced=sources.graph.root,
                plan=prepared.plan,
                snapshot=partial(
                    self._keys,
                    sources=sources,
                    prepared=prepared,
                ),
            )

    def keys(self, *, since: Since | None = None) -> Snapshot | KeyingRefused:
        reads = self._config_reads()
        prepared = _Verification(
            plan=_index_plan(self.indexers, reads=reads),
            collection=reads.collection,
        )
        with self._sources(self.index.view(), reads=reads) as sources:
            return self._keys(
                since,
                sources=sources,
                prepared=prepared,
            )

    def _keys(
        self,
        since: Since | None,
        *,
        sources: _Sources,
        prepared: _Verification,
    ) -> Snapshot | KeyingRefused:
        if self.collection_error is not None:
            return self.collection_error
        if isinstance(synced := self.tree.synced(), EnvironmentFailed):
            return synced
        status = self.checkout.status()
        if status.tracked != sources.reads.tracked:
            return GraphChanged()
        match since:
            case Since(session=snapshot, changed=changed) if sources.same_files(
                snapshot.tree,
                status=status,
            ):
                found = self._resynced(
                    snapshot,
                    changed=changed,
                    sources=sources,
                    status=status,
                )
            case _:
                found = self._opened(sources, status=status)
        match found:
            case Snapshot() as snapshot:
                return self._verified(
                    snapshot,
                    sources=sources,
                    prepared=prepared,
                )
            case failed:
                return failed

    def _verified(
        self,
        snapshot: Snapshot,
        *,
        sources: _Sources,
        prepared: _Verification,
    ) -> Snapshot | KeyingRefused:
        reads = sources.reads
        if problem := self._refused(
            snapshot, sources=sources, prepared=prepared
        ):
            return problem
        declared = _declared(snapshot, reads=reads)
        if isinstance(declared, Misdeclared):
            return declared
        match _discovered(
            declared, collection=prepared.collection, reads=reads
        ):
            case Snapshot() as collected:
                return replace(
                    collected,
                    uncertain_imports=sources.uncertain_imports(collected),
                )
            case failed:
                return failed

    def _resynced(
        self,
        snapshot: Snapshot,
        *,
        changed: OrderedSet[RepoPath],
        sources: _Sources,
        status: WorktreeStatus,
    ) -> Snapshot | DuplicatePackage | GraphChanged:
        tree = snapshot.tree
        digests = sources.digests(tree, status=status)
        _ = sources.reads.data(PYTHON_VERSION)
        _ = sources.reads.data(LOCKFILE)
        if not sources.reads.matches(digests):
            return GraphChanged()
        built = sources.index.built
        if (
            not changed
            and digests == snapshot.files
            and self._matches(snapshot, sources=sources)
        ):
            return snapshot
        inputs = config_digests(digests)
        stale = stale_configs(snapshot, configs=inputs)
        configs = carried(
            snapshot,
            fresh=self._decoded(stale, sources=sources),
            paths=inputs.keys(),
        )
        if not sources.reads.matches(digests):
            return GraphChanged()
        match package_graph(
            configs.manifests.values(),
            tree=tree,
            python_roots=_fixtures(sources.reads.collection).python_roots,
        ):
            case DuplicatePackage() as duplicate:
                return duplicate
            case packages if (
                packages != snapshot.graph.packages
                or snapshot.syntax_errors
                or (built is not None and built.syntax_errors)
            ):
                return without_names(
                    self._keyed(
                        tree,
                        sources=sources,
                        packages=packages,
                        digests=digests,
                        configs=configs,
                    )
                )
            case packages:
                return resynced(
                    snapshot,
                    rows=sources.graph.changed_rows(changed, packages=packages),
                    current=Current(
                        files=FrozenOrderedDict.of(digests),
                        pins=self._pins(digests, sources=sources),
                        lock=lock_of(sources.reads.lock.sources),
                        indexed_sources=_indexed_sources(built),
                    ),
                    configs=configs,
                    environment=self._environment(),
                )

    def _matches(self, snapshot: Snapshot, *, sources: _Sources) -> bool:
        built = sources.index.built
        return (
            snapshot.pins == self._pins(snapshot.files, sources=sources)
            and snapshot.indexed_sources == _indexed_sources(built)
            and snapshot.syntax_errors
            == FrozenOrderedSet(
                built.syntax_errors if built is not None else ()
            )
            and snapshot.graph.configs.environment == self._environment()
            and snapshot.lock == lock_of(sources.reads.lock.sources)
        )

    def _linked(
        self,
        tree: FileTree,
        *,
        sources: _Sources,
        status: WorktreeStatus,
    ) -> Opened:
        digests = sources.digests(tree, status=status)
        configs = self._decoded(config_digests(digests), sources=sources)
        match package_graph(
            configs.manifests.values(),
            tree=tree,
            python_roots=_fixtures(sources.reads.collection).python_roots,
        ):
            case DuplicatePackage() as duplicate:
                packages, unlinked = NO_PACKAGES, duplicate
            case packages:
                unlinked = None
        return Opened(
            session=self._keyed(
                tree,
                sources=sources,
                packages=packages,
                digests=digests,
                configs=configs,
            ),
            unlinked=unlinked,
        )

    def _opened(
        self,
        sources: _Sources,
        *,
        status: WorktreeStatus,
    ) -> Snapshot | InvalidPath | DuplicatePackage | GraphChanged:
        match sources.tree():
            case InvalidPath() as invalid:
                return invalid
            case tree:
                opened = self._linked(tree, sources=sources, status=status)
                if not sources.reads.matches(opened.session.files):
                    return GraphChanged()
                return opened.unlinked or without_names(opened.session)

    def _decoded(
        self,
        digests: OrderedMapping[RepoPath, FileDigest],
        *,
        sources: _Sources,
    ) -> ConfigFiles:
        reads = sources.reads
        reads.load(
            digests,
            contents=partial(
                self._contents,
                mounted=InstalledFiles(sources.index.dependencies),
            ),
        )
        return ConfigFiles(
            settings=FrozenOrderedDict(
                (
                    path,
                    config_settings(reads.value(path), content=digest.content),
                )
                for path, digest in digests.items()
            ),
            manifests=FrozenOrderedDict(
                (path, manifest)
                for path in digests
                if (manifest := reads.manifest(path)) is not None
            ),
        )

    def _environment(self) -> Environment:
        root = self.checkout.root
        listing = dist_infos(root)
        return self.graph.environment(
            listing,
            digest=environment_digest(root, listing=listing),
            scan=partial(environment, root, listing=listing),
        )

    def _check(self, agent: Identity, *, change: Proposed) -> Decision:
        if not change.edits:
            return decide(change.changes, result=_NOTHING)
        return decide(
            change.changes,
            result=self._planned(agent, terms=change.automatic()),
        )

    def _committable(
        self,
        author: AgentName,
        *,
        owner: Owner,
        change: Proposed,
    ) -> ClaimResult:
        if not change.edits:
            return _NOTHING
        match self._holding(self.index.view()):
            case InvalidPath() as invalid:
                return replace(_NOTHING, error=str(invalid))
            case opened:
                checked = check_commit(
                    author,
                    owner=owner,
                    terms=change.automatic(),
                    snapshot=opened.session,
                    live=self.holds.active(),
                )
                return replace(checked, unlinked=opened.unlinked)

    def _check_edit(
        self,
        request: WriteRequest,
        *,
        path: str,
        current: bytes | None,
    ) -> Decision | None:
        match new_content(
            request.tool, tool_input=request.tool_input, current=current
        ):
            case None:
                return None
            case content:
                return self._check(
                    request.agent,
                    change=_proposed(path, old=current, new=content),
                )

    def check_write(self, request: WriteRequest) -> Decision | None:
        mounted = InstalledFiles(self.index.mounted_dependencies())
        target = request.target
        match mounted.mounted(target), self.checkout.relative(target):
            case str() as path, _:
                return self._check_edit(
                    request,
                    path=path,
                    current=mounted.contents((path,)).get(path),
                )
            case None, str() as path:
                return self._check_edit(
                    request, path=path, current=self.checkout.read(path)
                )
            case _:
                return None

    def _staged(self, paths: Iterable[str]) -> Proposed:
        return combined(
            FrozenList(
                _proposed(
                    path,
                    old=self.checkout.read_revision(path),
                    new=self.checkout.read_staged(path),
                )
                for path in paths
            )
        )

    def gate(self, committer: Identity, *, notify: Notification) -> Decision:
        paths = self.checkout.staged_paths()
        staged = self._staged(paths)
        author = name_of(committer)
        owner = owner_of(committer, worktree=self._worktree())
        decision = decide(
            staged.changes,
            result=self._committable(author, owner=owner, change=staged),
        )
        if decision.allowed and notify is Notification.SEND and staged.changes:
            _ = self._notify(author, owner=owner, terms=staged.automatic())
        _ = self._reindex(paths)
        return decision

    def _notify(self, author: AgentName, *, owner: Owner, terms: Terms) -> int:
        match self._snapshot():
            case InvalidPath():
                return 0
            case snapshot:
                return self.holds.drift(
                    partial(
                        by_others,
                        author=Author(
                            agent=author, owner=owner, worktree=self._worktree()
                        ),
                        terms=terms,
                        snapshot=snapshot,
                        base=self._base(),
                    )
                )

    def _reindex(self, staged: Iterable[str]) -> bool:
        reads = self._config_reads()
        return _index_stale(
            self.checkout,
            built=self.index.last_build(),
            plan=_index_plan(self.indexers, reads=reads),
            staged=staged,
        ) and self.index.rebuild(self.checkout.root)

    def _dependencies(self, reads: ConfigReads) -> OrderedSequence[Dependency]:
        return dependencies(reads.lock.sources, installed=self._installed())

    def _build_sources(
        self,
        reads: ConfigReads,
    ) -> BuildSources:
        checkout = self.checkout
        settings = FrozenList(
            path
            for name in filter(index_setting, reads.tracked)
            if isinstance(path := parse_path(name), RepoPath)
        )
        reads.load(settings)
        return BuildSources(
            commit=checkout.head_commit(),
            sources=FrozenOrderedDict.of(
                checkout.contents(filter(indexed, reads.tracked))
            ),
            settings=FrozenOrderedDict(
                (str(path), data)
                for path in settings
                if (data := reads.data(path)) is not None
            ),
            dependencies=FrozenList(self._dependencies(reads)),
        )

    def _committed_changes(
        self,
        base: str,
        *,
        paths: Iterable[str],
    ) -> Iterator[Change]:
        checkout = self.checkout
        for path in paths:
            yield from _diff(
                path,
                old=checkout.read_revision(path, revision=base),
                new=checkout.read_revision(path),
            )

    def _map_relationships(self, codemap: CodeMap) -> CodeMap:
        view = self.index.view()
        reads = self._config_reads()
        plan = _index_plan(self.indexers, reads=reads)
        with self._sources(
            view, reads=reads, interpreter=InterpreterEvidence.OMIT
        ) as sources:
            result = self._opened(sources, status=self.checkout.status())
        match result:
            case Snapshot() as opened:
                pass
            case failure:
                return replace(codemap, limitations=FrozenList((str(failure),)))
        problem = _unindexed(opened, plan=plan, view=view)
        match read_declarations(reads.value(PYPROJECT_PATH)):
            case Misdeclared() as invalid:
                snapshot, declared = opened, invalid
            case declarations:
                snapshot = replace(opened, declarations=declarations)
                declared = misdeclared(snapshot)
        graph = dependency_graph((), snapshot=snapshot)
        limitations = FrozenList((
            *(
                (
                    f"{problem}. Use librarian map --build-index in a trusted checkout to refresh compiler evidence.",
                )
                if problem is not None
                else ()
            ),
            *(
                str(issue)
                for issue in (declared, graph.declaration_error)
                if issue is not None
            ),
        ))
        return replace(
            codemap,
            relationships=FrozenList(relationships(graph)),
            limitations=limitations,
            files=FrozenList(opened.files),
            packages=opened.graph.packages,
        )

    def _changes_since(self, base: str | None) -> MapChanges | NoMergeBase:
        if base is None:
            return MapChanges()
        match self.checkout.merge_base(base):
            case NoMergeBase() as unrelated:
                return unrelated
            case shared:
                paths = FrozenList(self.checkout.changed_paths(shared))
                changes = FrozenList(
                    self._committed_changes(shared, paths=graphed(paths))
                )
                mapped = FrozenOrderedSet(
                    str(change.symbol_id.path) for change in changes
                )
                return MapChanges(
                    changes=changes,
                    unmapped=FrozenList(
                        path for path in paths if path not in mapped
                    ),
                    paths=FrozenList(map(MapFile, paths)),
                )

    def codemap(
        self,
        base: str | None = None,
        *,
        inventory: str = DEFAULT_INVENTORY,
    ) -> CodeMap | NoMergeBase:
        match self._changes_since(base):
            case NoMergeBase() as unrelated:
                return unrelated
            case compared:
                _ = self.refresh()
                stored = self.graph.stored_symbols()
                observed = saved_inventory(self, stored, name=inventory)
                candidates = self._test_candidates(stored, inventory=observed)
                impact = affected(
                    (change.symbol_id for change in compared.changes),
                    users=self.graph.edges_to,
                    candidates=candidates,
                    inventory=observed,
                )
                codemap = CodeMap(
                    base=base,
                    symbols=code_symbols(stored),
                    changes=compared.changes,
                    impact=impact,
                    unmapped=compared.unmapped,
                    test_units=observed.units,
                    candidates=candidates,
                    changed_files=compared.paths,
                )
                return self._map_relationships(codemap)

    def build_index(self) -> IndexPlan:
        reads = self._config_reads()
        chosen = _index_plan(self.indexers, reads=reads)
        self._build_index(chosen, reads=reads)
        return chosen

    def _build_index(self, chosen: IndexPlan, *, reads: ConfigReads) -> None:
        view = self.index.view()
        built = view.built
        empty = not chosen.commands and (built is None or bool(built.commands))
        if not (
            empty
            or _index_stale(
                self.checkout, built=view.last, plan=chosen, staged=()
            )
            or self._behind(view, reads=reads)
        ):
            return
        with self.tree.indexing() as synced:
            if isinstance(synced, EnvironmentFailed):
                return
            _ = self.index.build(
                synced.root,
                plan=chosen,
                indexer=self.indexer,
                snapshot=partial(self._build_sources, reads),
            )


def collection_snapshot(
    checkout: Worktree,
    *,
    expected: Snapshot | None = None,
) -> Digest | None:
    status = checkout.status()
    paths = parse_paths(checkout.tracked_files(status=status))
    if isinstance(paths, InvalidPath):
        return None
    tree = file_tree(
        FrozenList(
            path
            for path in paths
            if str(path) not in status.untracked
            or not (is_bytecode(path) or PYTEST_CACHE in path.parts)
        )
    )
    noticed = replace(status, tracked=status.tracked | status.untracked)
    digests = FrozenOrderedDict.of(checkout.digests(tree, status=noticed))
    if (expected is not None and digests != expected.project_files) or not (
        tree_id := tree_ids(digests).get(ROOT)
    ):
        return None
    head = checkout.head_commit()
    return chunks_digest(
        chain(
            source_chunks("root", data=str(checkout.root).encode()),
            source_chunks(
                "head", data=head.encode() if head is not None else None
            ),
            source_chunks("tree", data=tree_id.encode()),
        )
    )


def _inventory_file(path: Path | None, *, name: str) -> Path | None:
    if path is None or not name.isidentifier():
        return None
    return path.with_name(f"{path.name}.{name}.json")


def saved_inventory(
    librarian: Librarian,
    symbols: OrderedSequence[Symbol],
    *,
    name: str,
    expected: Snapshot | None = None,
) -> TestInventory:
    if not name.isidentifier():
        return TestInventory(
            report=InventoryReport(
                status=InventoryStatus.UNREADABLE, invocation=NO_INVOCATION
            )
        )
    if not (path := _inventory_file(librarian.inventory_path, name=name)):
        return NO_INVENTORY
    match read_inventory(path):
        case InventoryStatus() as status:
            return TestInventory(
                report=InventoryReport(status=status, invocation=NO_INVOCATION)
            )
        case inventory:
            return assess_inventory(
                inventory,
                snapshot=collection_snapshot(
                    librarian.checkout, expected=expected
                ),
                symbols=symbols,
            )


def record_collection(
    librarian: Librarian,
    inventory: RunnerInventory,
    *,
    name: str,
) -> None:
    path = _inventory_file(librarian.inventory_path, name=name)
    if path is None:
        return
    current = (
        inventory
        if inventory.snapshot == collection_snapshot(librarian.checkout)
        else replace(inventory, snapshot=STALE_SNAPSHOT)
    )
    save_inventory(path, inventory=current)


def publish_notes(
    start: Path,
    *,
    operation: Publication | int,
    environment: ProcessEnvironment,
) -> bool:
    checkout = Checkout.at(start, environment=environment)
    if checkout is None:
        raise FileNotFoundError(start)
    remote = SnapshotRemote(
        repository=checkout.repository, remote="origin", environment=environment
    )
    if isinstance(operation, int):
        return retire(remote, number=operation)
    return publish(remote, request=operation)


def sync_notes(
    start: Path,
    *,
    remote: str,
    environment: ProcessEnvironment,
    prune_before: int | None = None,
) -> Synced | Refused | None:
    match Checkout.at(start, environment=environment):
        case None:
            return None
        case checkout if prune_before is not None:
            return prune_runs(
                SnapshotRemote(
                    repository=checkout.repository,
                    remote=remote,
                    environment=environment,
                ),
                before=prune_before,
            )
        case checkout:
            return sync(
                checkout.repository,
                kinds=KINDS,
                remote=remote,
                environment=environment,
            )


def callers_at(environment: EnvironmentVariables) -> CallerStore:
    return CallerStore(path=callers_path(environment))


def _root(start: Path, *, environment: EnvironmentVariables) -> Path | None:
    found = Checkout.at(start, environment=environment)
    return found.root if found is not None else None


def committed_by(
    session: Session,
    *,
    callers: CallerStore,
    start: Path,
    environment: EnvironmentVariables,
) -> Identity:
    match _root(start, environment=environment):
        case None:
            return session
        case root:
            return next(
                (
                    caller.agent
                    for caller in callers.recent(session.id)
                    if _root(Path(caller.cwd), environment=environment) == root
                ),
                session,
            )


def worktrees[T](
    open_application: Callable[[Path], T | None],
    *,
    environment: EnvironmentVariables,
) -> Callable[[Path], T | None]:
    return partial(
        _within, opened=cache(open_application), environment=environment
    )


def _within[T](
    start: Path,
    *,
    opened: Callable[[Path], T | None],
    environment: EnvironmentVariables,
) -> T | None:
    match Checkout.at(start, environment=environment):
        case None:
            return None
        case checkout:
            return opened(checkout.root)


_NOTHING: Final = ClaimResult(
    granted=FrozenList(), conflicts=FrozenList(), error=None
)


def _index_plan(indexers: Indexing, *, reads: ConfigReads) -> IndexPlan:
    project = project_name(
        manifest.name if (manifest := reads.project) is not None else None
    )
    match indexers:
        case Disabled():
            return given((), project=project)
        case Commands(steps=steps):
            return given(steps, project=project)
        case _:
            return reads.plan(project=project)


def _index_stale(
    checkout: Worktree,
    *,
    built: Build | None,
    plan: IndexPlan,
    staged: Iterable[str],
) -> bool:
    changed = checkout.changed_since(
        built.commit if built is not None else None
    )
    return stale(
        built,
        source=IndexSource(
            commands=plan.commands,
            changed=FrozenList(changed) if changed is not None else None,
            staged=FrozenList(staged),
        ),
    )


def _sources(
    checkout: Worktree,
    *,
    codes: Iterable[Code],
) -> Iterator[tuple[str, RepoPath]]:
    tracked = FrozenOrderedSet(
        graphed(checkout.tracked_files(status=checkout.status()))
    )
    for filename in FrozenOrderedSet(code.co_filename for code in codes):
        relative = checkout.relative(Path(filename))
        if (
            relative is not None
            and relative in tracked
            and isinstance(path := parse_path(relative), RepoPath)
        ):
            yield filename, path


def _datum(
    checkout: Worktree,
    *,
    tracked: OrderedSet[str],
    filename: Path,
) -> RepoPath | None:
    relative = checkout.relative(filename)
    if relative is None or relative not in tracked:
        return None
    match parse_path(relative):
        case RepoPath() as path if language_of(
            path
        ) != Language.PYTHON and not is_bytecode(path):
            return path
        case _:
            return None


def _data(
    checkout: Worktree,
    *,
    opened: Iterable[Path],
) -> Iterator[tuple[Path, RepoPath]]:
    tracked = FrozenOrderedSet(checkout.tracked_files(status=checkout.status()))
    for filename in FrozenOrderedSet(opened):
        if path := _datum(checkout, tracked=tracked, filename=filename):
            yield filename, path


def _ran(
    codes: Iterable[Code],
    *,
    found: Recorded,
) -> FrozenOrderedSet[SymbolId]:
    return FrozenOrderedSet(
        ran_by(found.started, starts=_starts(codes, sources=found.sources))
    )


def _data_opened(
    opened: Iterable[Path],
    *,
    found: Recorded,
) -> Iterator[RepoPath]:
    for name in opened:
        if datum := found.data.get(name):
            yield datum


def _case(
    run: CaseRun,
    *,
    path: RepoPath,
    found: Recorded,
) -> CaseRecording | UnparsableTest | UnknownTest:
    match parse_qualname(run.test):
        case QualName() as qualname:
            test = SymbolId(path=path, qualname=qualname)
        case _:
            return UnparsableTest(path=path, test=run.test)
    match found.symbols.get(test):
        case None:
            return UnknownTest(test=test)
        case symbol:
            ran = _ran(run.codes, found=found)
            opened = FrozenOrderedSet(_data_opened(run.opened, found=found))
            return CaseRecording(
                test=test,
                case=run.case,
                body=body_of(symbol),
                symbols=ran,
                opened=opened,
            )


def _module(
    run: ModuleRun | None,
    *,
    path: RepoPath,
    found: Recorded,
) -> ModuleRecording | UnknownModule:
    match run, found.symbols.get(SymbolId(path=path, qualname=TOPLEVEL)):
        case (None, _) | (_, None):
            return UnknownModule(path=path)
        case module, symbol:
            ran = _ran(module.codes, found=found)
            opened = FrozenOrderedSet(_data_opened(module.opened, found=found))
            return ModuleRecording(
                path=path,
                body=body_of(symbol),
                symbols=ran,
                opened=opened,
            )


def _recording(
    librarian: Librarian,
    *,
    test: Path,
    runs: SessionRuns,
    found: Recorded,
) -> FrozenList[Recording | Unrecorded]:
    checkout = librarian.checkout
    relative = checkout.relative(test)
    if relative is None:
        return FrozenList()
    match parse_path(relative), checkout.digest(relative):
        case RepoPath() as path, str() as content:
            pass
        case _:
            return FrozenList()
    modules = (each for each in runs.modules if each.path == test)
    match _module(next(modules, None), path=path, found=found):
        case UnknownModule() as unknown:
            return FrozenList((unknown,))
        case module:
            pass
    cases = FrozenList(
        _case(run, path=path, found=found)
        for run in runs.cases
        if run.path == test
    )
    return FrozenList((
        Recording(
            test=path,
            content=content,
            commit=found.commit,
            module=module,
            cases=FrozenList(
                each for each in cases if isinstance(each, CaseRecording)
            ),
        ),
        *(each for each in cases if not isinstance(each, CaseRecording)),
    ))


def recorded(librarian: Librarian, *, runs: SessionRuns) -> RunRecordings:
    match librarian.checkout.head_commit():
        case None:
            return RunRecordings(
                recordings=FrozenList(), unrecorded=FrozenList()
            )
        case head:
            commit = Commit(head)
    checkout = librarian.checkout
    codes = FrozenList((
        *(code for each in runs.modules for code in each.codes),
        *(code for each in runs.cases for code in each.codes),
    ))
    sources = FrozenOrderedDict(_sources(checkout, codes=codes))
    tests = FrozenOrderedSet(each.path for each in runs.cases)
    symbols = FrozenList(
        symbol
        for path in FrozenOrderedSet(sources.values())
        for symbol in librarian.symbols(str(path))
    )
    held = declared(symbols)
    data = FrozenOrderedDict(
        _data(
            checkout,
            opened=chain(
                (path for each in runs.modules for path in each.opened),
                (path for each in runs.cases for path in each.opened),
            ),
        )
    )
    found = Recorded(
        commit=commit,
        started=started(held, starts=_starts(codes, sources=sources)),
        symbols=FrozenOrderedDict((symbol.id, symbol) for symbol in symbols),
        sources=sources,
        data=data,
    )
    results = FrozenList(
        each
        for test in tests
        for each in _recording(librarian, test=test, runs=runs, found=found)
    )
    return RunRecordings(
        recordings=FrozenList(
            each for each in results if isinstance(each, Recording)
        ),
        unrecorded=FrozenList(
            each for each in results if not isinstance(each, Recording)
        ),
    )


def share_run(librarian: Librarian, *, run: str) -> None:
    share(librarian.graph.shared_of(run), notes=librarian.notes)
