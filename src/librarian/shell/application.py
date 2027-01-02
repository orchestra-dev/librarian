from abc import ABC, abstractmethod
from contextlib import (
    AbstractContextManager,
    ExitStack,
    contextmanager,
    nullcontext,
)
from enum import Enum
from functools import cache, cached_property, partial
from hashlib import sha256
from itertools import accumulate, chain, repeat
from pathlib import Path, PurePath
from typing import Final, Never, Protocol, final, override
lazy from collections.abc import Callable, Generator, Iterable, Iterator

from std import blocking, stream
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.consumers import related
from std.effect import do, settled
from std.files import resolved_path
from std.record import amend, record, stateful, to
from std.result import Err, Ok, catching, raised, value
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet
lazy from std.effect import Effect, Steps
lazy from std.result import Result
lazy from std.schema import Malformed

from librarian.core.agents import AgentName, Session, name_of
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
from librarian.core.declarations import NO_DECLARATIONS, Misdeclared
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
from librarian.core.graph import (
    NO_INDEX,
    Impact,
    Walk,
    start_walk,
    step,
    test_candidates,
)
from librarian.core.hermetic import (
    EnvironmentFailed,
    PreparationFailure,
    TreeSync,
)
from librarian.core.holds import (
    Commit,
    EditScope,
    WorktreeRoot,
)
from librarian.core.imports import uncertain_targets
from librarian.core.index_request import Analysis, IndexTrigger
from librarian.core.index_view import (
    IndexFailure,
    IndexPending,
    IndexStage,
    IndexState,
    IndexStatus,
    PreparedGraph,
)
from librarian.core.indexers import (
    RUST_ANALYZER,
    BuildSources,
    Commands,
    Detect,
    Disabled,
    FailedBuild,
    IndexSource,
    compatible_index,
    given,
    index_setting,
    indexed,
    indexer_pins,
    project_name,
    stale,
    uses_python,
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
    AnalysisScope,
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
from librarian.core.notices import AgentAt, Author, by_others
from librarian.core.packages import NO_PACKAGES, DuplicatePackage, package_graph
from librarian.core.resync import (
    Current,
    IndexPolicy,
    Mentions,
    Since,
    SyncedFilePath,
    carried,
    config_digests,
    resynced,
    stale_configs,
)
from librarian.core.selection import Graph, import_graph, tree_files
from librarian.core.session_runs import CaseRun, Code, ModuleRun, SessionRuns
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
from librarian.core.writes import Notification, WriteRequest, new_content
from librarian.shell.claim_graph.pending import pending_graph
from librarian.shell.claim_graph.sources import ClaimSources
from librarian.shell.environment import (
    VENV,
    ProjectLock,
    Providers,
)
from librarian.shell.index_progress import check_request, followed, report
from librarian.shell.infrastructure.checkout import (
    Checkout,
    Places,
    opening,
)
from librarian.shell.infrastructure.graph import GraphStore, parser_changed
from librarian.shell.infrastructure.holds import HoldStore
from librarian.shell.infrastructure.index.commands import (
    Indexer,
    ProcessIndexer,
    indexer_cache,
)
from librarian.shell.infrastructure.index.store import (
    BuildRequest,
    IndexFiles,
    dependency_cache,
    first_compilation,
)
from librarian.shell.infrastructure.installed import InstalledFiles
from librarian.shell.infrastructure.inventory import read_inventory
from librarian.shell.infrastructure.notes.store import RecordingNotes
from librarian.shell.infrastructure.trees import SYNC_COMMAND, tree_under
from librarian.shell.installations import (
    NOTHING_INSTALLED,
    InstallationError,
    Inventory,
    PackageDetails,
)
from librarian.shell.manifests import (
    LOCKFILE,
    PYPROJECT_PATH,
    TSCONFIG_PATH,
    ConfigReads,
    collection_ignores,
    config_value,
    conftest_paths,
    read_declarations,
)
from librarian.shell.measuring import source_counts
from librarian.shell.results import Results, outcomes_at
from librarian.shell.runtime import run
from librarian.shell.syntax import parser_digested
from librarian.shell.tracked_files import attempted_inputs, mounted_digested
from librarian.shell.version import VERSION
lazy from librarian.core import resync
lazy from librarian.core.affects import RecordedTest, granted_writes, hold_tests
lazy from librarian.core.agents import Identity
lazy from librarian.core.claims import (
    ClaimPlan,
    ClaimRequest,
    EditSources,
    Held,
    Owned,
)
lazy from librarian.core.declared_reads import misdeclared
lazy from librarian.core.dependencies import Dependency, Installed
lazy from librarian.core.dependency_graph import dependency_graph
lazy from librarian.core.diff import Change, StagedFile
lazy from librarian.core.edges import Edge, EdgeKind
lazy from librarian.core.hermetic import (
    InstallationScope,
    ProcessProfile,
    PytestResult,
    TreeRun,
    Unrunnable,
)
lazy from librarian.core.holds import ReadScope
lazy from librarian.core.imports import ImportedPath, UncertainImports
lazy from librarian.core.indexers import Build, Indexing, IndexPlan
lazy from librarian.core.keys import Interpreter
lazy from librarian.core.lockfiles import Environment
lazy from librarian.core.measures import Counts, Measures
lazy from librarian.core.notices import Drift, Notice
lazy from librarian.core.observations import Refused, Synced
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
lazy from librarian.core.scip import (
    IndexContents,
    IndexInfo,
    IndexMeta,
    IndexRevision,
)
lazy from librarian.core.selection import ImportRows
lazy from librarian.core.settings import SettingDigests
lazy from librarian.core.sync import (
    FileStat,
    ParsedFiles,
    ReadChanges,
    SyncReport,
    WorktreeStatus,
)
lazy from librarian.core.tree import FileTree
lazy from librarian.core.units import UnknownTest
lazy from librarian.shell.file_reads import DirectoryReads
lazy from librarian.shell.index_inputs import IndexInput
lazy from librarian.shell.index_worker import (
    ClaimWorker,
    Preparation,
    PrepareGraph,
)
lazy from librarian.shell.infrastructure.callers import (
    CallerStore,
    callers_path,
)
lazy from librarian.shell.infrastructure.inventory import save_inventory
lazy from librarian.shell.outcome_request import Publication
lazy from librarian.shell.process_environment import (
    EnvironmentVariables,
    ProcessEnvironment,
)
lazy from librarian.shell.results import OutcomeStore

DB_ENV: Final = "LIBRARIAN_DB"
INDEX_ENV: Final = "LIBRARIAN_SCIP"
MODULE_CODE: Final = "<module>"
PYTEST_CACHE: Final = Segment(".pytest_cache")
PYTHON_VERSION: Final = RepoPath(parts=FrozenList(Segment(".python-version")))


def _settings(path: RepoPath, *, data: bytes | None) -> SettingDigests:
    match data:
        case None:
            return NO_KEYS
        case _:
            return config_settings(
                config_value(path, data=data),
                content=Digest(sha256(data).hexdigest()),
            )


def _proposed(
    path_text: str,
    *,
    old: bytes | None,
    new: bytes | None,
) -> Proposed:
    match parse_path(path_text):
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
            declared = amend(snapshot, to(Snapshot, declarations=declarations))
            return misdeclared(declared) or declared


def _diff(
    path_text: str,
    *,
    old: bytes | None,
    new: bytes | None,
) -> FrozenList[Change]:
    return _proposed(path_text, old=old, new=new).changes


class RevisionHistory(Protocol):
    def head_commit(self) -> str | None: ...

    def merge_base(self, revision: str) -> str | NoMergeBase: ...

    def changed_paths(self, base: str) -> OrderedSequence[str]: ...

    def changed_since(
        self,
        commit: str | None,
    ) -> OrderedSequence[str] | None: ...

    def read_revision(
        self,
        path_text: str,
        *,
        revision: str = "HEAD",
    ) -> bytes | None: ...


class WorktreeReads(Protocol):
    def status(self) -> Effect[WorktreeStatus]: ...

    def contents(
        self,
        path_names: Iterable[str],
    ) -> Effect[OrderedMapping[str, bytes]]: ...

    def digests(
        self,
        tree: FileTree,
        *,
        status: WorktreeStatus,
    ) -> Effect[OrderedMapping[RepoPath, FileDigest]]: ...

    def stats(
        self,
        path_names: Iterable[str],
    ) -> Effect[OrderedMapping[str, FileStat]]: ...


class Worktree(RevisionHistory, Protocol):
    @property
    def root(self) -> Path: ...

    @property
    def reads(self) -> WorktreeReads: ...

    def relative(self, path: PurePath) -> str | None: ...

    def read(self, path_text: str) -> bytes | None: ...

    def staged(self) -> Iterator[StagedFile]: ...

    def status(self) -> WorktreeStatus: ...

    def tracked_files(
        self,
        *,
        status: WorktreeStatus | None = None,
    ) -> FrozenList[str]: ...

    def contents(
        self,
        path_names: Iterable[str],
    ) -> OrderedMapping[str, bytes]: ...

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

    def digest(self, path_text: str) -> Digest | None: ...


class Notes(Protocol):
    def put(self, recordings: Iterable[Recording]) -> None: ...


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

    def definitions(self, targets: EditSources) -> OrderedSequence[Symbol]: ...

    def covered(
        self,
        targets: OrderedSet[SymbolId],
    ) -> OrderedSet[SymbolId]: ...

    def direct_uses(self, sources: EditSources) -> Graph: ...

    def caller_ids(
        self,
        targets: OrderedSequence[SymbolId],
    ) -> Iterable[SymbolId]: ...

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


class RunStore(Protocol):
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


class GraphUpdate(Protocol):
    def load_index(
        self,
        stamp: str,
        *,
        contents: Callable[[], IndexInput],
    ) -> bool: ...

    def wants_index(self, stamp: str) -> bool: ...

    def unread(
        self,
        present: OrderedMapping[str, FileStat],
        *,
        status: WorktreeStatus,
    ) -> OrderedMapping[str, FileStat]: ...

    def store(
        self,
        present: OrderedMapping[str, FileStat],
        *,
        read: ReadChanges,
        prepared: ParsedFiles,
        collection: PytestDiscovery,
        status: WorktreeStatus,
    ) -> SyncReport: ...


class SymbolGraph(RunStore, Protocol):
    def update(
        self,
        parser: Digest | None,
        /,
    ) -> AbstractContextManager[GraphUpdate]: ...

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


class IndexView(Protocol):
    @property
    def state(self) -> IndexState: ...

    @property
    def working(self) -> ParsedFiles: ...

    def load(self) -> IndexInput: ...

    def loading(self) -> Effect[None, OSError]: ...

    def contents(self) -> IndexContents: ...

    def superseded(self) -> bool: ...

    def superseding(self) -> Effect[bool]: ...


class Index(Protocol):
    def status(self) -> IndexStatus: ...

    def reading_status(self) -> Effect[IndexStatus, OSError]: ...

    def view(self) -> IndexView: ...

    def viewing(self) -> Effect[IndexView]: ...

    def mounted_dependencies(self) -> Iterator[Dependency]: ...

    def last_build(self) -> Build | None: ...

    def rebuild(self, root: Path, /) -> bool: ...

    def building[E](
        self,
        request: BuildRequest,
        /,
        *,
        sourcing: Effect[BuildSources, E],
    ) -> Effect[IndexView | None, E | OSError | Malformed]: ...


class Tree(Protocol):
    def synced(self) -> TreeSync | EnvironmentFailed: ...

    def syncing(
        self,
    ) -> Effect[TreeSync | EnvironmentFailed, OSError | Malformed]: ...

    def preparing(
        self,
        policy: IndexPolicy,
        /,
    ) -> Effect[TreeSync | EnvironmentFailed, OSError | Malformed]: ...

    def admitted[T, E](
        self,
        work: Effect[T, E],
        /,
        *,
        policy: IndexPolicy,
    ) -> Effect[T, E | OSError]: ...

    def run(
        self,
        snapshot: Snapshot,
        /,
        *,
        profile: ProcessProfile,
        installation: InstallationScope,
    ) -> AbstractContextManager[TreeRun | Unrunnable]: ...

    def pytest(
        self,
        snapshot: Snapshot,
        arguments: Iterable[str],
        /,
        *,
        profile: ProcessProfile,
    ) -> PytestResult | Unrunnable: ...

    def provenance(
        self,
    ) -> Effect[OrderedSequence[Installed], InstallationError]: ...

    def interpreter(self) -> Interpreter | None: ...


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


def _indexed_sources(
    index: IndexState,
    *,
    files: OrderedMapping[RepoPath, FileDigest],
) -> FrozenOrderedSet[RepoPath]:
    built = index.built
    return FrozenOrderedSet(
        *(row.path for row in (built.files if built is not None else ())),
        *(
            row.path
            for meta in index.indexed.values()
            for row in meta.files
            if (found := files.get(row.path)) is not None
            and found.content == row.hash
        ),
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
    return FrozenOrderedSet.of(
        _start(code, path=path)
        for code in codes
        if (path := sources.get(code.co_filename)) is not None
    )


@final
@record
class MapChanges:
    changes: FrozenList[Change] = FrozenList()
    unmapped: FrozenList[str] = FrozenList()
    paths: FrozenList[MapFile] = FrozenList()


class InterpreterEvidence(Enum):
    PROBE = 1
    OMIT = 2


class Discovery(Enum):
    ENCLOSING = "enclosing"
    ROOT = "root"


@final
@record
class _HoldView:
    scope: EditScope
    pins: Pins
    unlinked: DuplicatePackage | None

    @property
    def files(self) -> FrozenOrderedDict[RepoPath, FileDigest]:
        return self.scope.files


def _unindexed(
    snapshot: Snapshot | _HoldView,
    *,
    plan: IndexPlan,
    index: IndexState,
) -> NoIndex | IndexerMissing | IndexBehind | None:
    built = index.built
    if built is not None and (
        not compatible_index(built)
        or built.indexers != snapshot.pins.indexers
        or Indexed.by(built.commands) != snapshot.pins.index
    ):
        return IndexerMissing(commands=plan.commands)
    return unindexed(
        snapshot.pins.index,
        planned=plan.commands,
        last=index.last,
    ) or (
        index_behind(built, files=snapshot.files) if built is not None else None
    )


DETECTION_SETTINGS: Final = FrozenOrderedSet(TSCONFIG_PATH, LOCKFILE)
NOTHING_TESTED: Final = Ok(FrozenList[Never]())
INVALID_INSTALLATION: Final = EnvironmentFailed(
    command=SYNC_COMMAND,
    reason=PreparationFailure.INVALID_INSTALLATION,
)


def _validated[T](
    observed: Result[T, InstallationError],
) -> T | EnvironmentFailed:
    match observed:
        case Err():
            return INVALID_INSTALLATION
        case _:
            return observed.value


type WorkspaceRead[T] = T | InvalidPath | EnvironmentFailed
type IndexProblem = NoIndex | IndexerMissing | IndexFailure | IndexPending
type IndexResult = IndexPlan | EnvironmentFailed | IndexProblem


class DependencyCheck(Enum):
    BEFORE_BUILD = "before_build"
    AT_SNAPSHOT = "at_snapshot"


class ClaimPolicy(Enum):
    REQUIRE_INDEX = "require_index"
    WARN_ON_FIRST_FAILURE = "warn_on_first_failure"
    WARN_ON_RUST_GAPS = "warn_on_rust_gaps"


@final
class _SupersededClaimError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Compiler inputs changed while the claim was queued")


@final
@stateful
class _FirstIndex:
    graph: GraphStore
    index: IndexFiles
    worker: PrepareGraph
    state: IndexState

    @do
    def active(self) -> Steps[bool, OSError]:
        status = yield from self.index.reading_status() >> (
            worker_status(worker=self.worker)
        )
        return (
            status.activity is not None
            and status.last_generation is None
            and status.last_error is None
            and first_compilation(self.index, state=self.state)
            and self.graph.index_stamp() in {None, NO_INDEX}
        )


@final
@stateful
class _PreparedIndex:
    reads: ConfigReads
    plan: IndexPlan
    view: IndexView
    check: DependencyCheck
    policy: ClaimPolicy
    warning: str | None = None
    pending: _FirstIndex | None = None

    def superseded(self) -> bool:
        return raised(self.superseding() > run)

    @do
    def superseding(self) -> Steps[bool, OSError]:
        replaced = yield from self.view.superseding()
        if replaced or self.pending is None:
            return replaced
        active = yield from self.pending.active()
        return not active

    def unavailable(self) -> IndexProblem | None:
        state = self.view.state
        if state.failure is not None:
            return state.failure
        if state.built is not None or not self.plan.commands:
            return None
        return unindexed(NoIndex(), planned=self.plan.commands, last=state.last)


@final
@stateful
class _KeyInputs:
    reads: ConfigReads
    plan: IndexPlan
    index: IndexState | EnvironmentFailed
    check: DependencyCheck


@final
@stateful
class KeyView:
    synced: resync.Synced
    plan: IndexPlan
    check: DependencyCheck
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


def _discovery(
    snapshot: ReadScope,
    *,
    collection: PytestDiscovery | Miscollected,
    reads: ConfigReads,
) -> PytestDiscovery | Miscollected | GraphChanged:
    match collection:
        case Miscollected() as wrong:
            return wrong
        case settings:
            resolved = collection_ignores(
                settings, files=tree_files(snapshot.tree), reads=reads
            )
            if not reads.matches(snapshot.files):
                return GraphChanged()
            return resolved


def _discovered(
    snapshot: Snapshot,
    *,
    collection: PytestDiscovery | Miscollected,
    reads: ConfigReads,
) -> Snapshot | Miscollected | GraphChanged:
    match _discovery(snapshot, collection=collection, reads=reads):
        case PytestDiscovery() as resolved:
            return amend(snapshot, to(Snapshot, collection=resolved))
        case problem:
            return problem


@final
@stateful
class _Sources:
    index: IndexState
    graph: GraphRead
    checkout: Worktree
    reads: ConfigReads
    interpreter: InterpreterEvidence = InterpreterEvidence.PROBE
    untracked: FrozenOrderedSet[str] = FrozenOrderedSet[str]()

    def uncertain_imports(self, snapshot: Snapshot) -> UncertainImports:
        targets = FrozenOrderedDict.of_pairs(
            uncertain_targets(
                snapshot.collection, layout=snapshot.graph.files.modules
            )
        )
        if not targets:
            return FrozenOrderedDict()
        sites = self.graph.source_imports(FrozenOrderedSet.of(targets))
        return FrozenOrderedDict.of(
            (
                (owner, issue)
                for site in sites
                if (issue := targets.get(site.target)) is not None
                for owner in snapshot.graph.files.executors(site)
            )
            ^ related()
        )

    def tree(self) -> FileTree | InvalidPath:
        return mounted_tree(self.reads.tracked, mounted=self.index.mounted())

    def digests(
        self,
        tree: FileTree,
        *,
        status: WorktreeStatus,
    ) -> OrderedMapping[RepoPath, FileDigest]:
        return self.with_mounted(self.checkout.digests(tree, status=status))

    def with_mounted(
        self,
        tracked: OrderedMapping[RepoPath, FileDigest],
    ) -> OrderedMapping[RepoPath, FileDigest]:
        paths = FrozenList.of(self.index.mounted())
        if not paths:
            return tracked
        stored = self.graph.root.files
        mounted = FrozenOrderedDict.of_pairs(
            (path, FileDigest(content=found, mode=Mode.REGULAR))
            for path in paths
            if (found := stored.get(SyncedFilePath(str(path)))) is not None
        )
        return FrozenOrderedDict.of(tracked) | mounted

    def same_files(self, tree: FileTree, *, status: WorktreeStatus) -> bool:
        mapped = map(str, self.index.mounted())
        present = status.tracked | FrozenOrderedSet.of(mapped)
        return present == FrozenOrderedSet.of(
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
        snapshot: Snapshot | EditScope,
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


def _claim_sources(
    repo: _Repository,
    *,
    status: WorktreeStatus,
) -> ClaimSources | None:
    match repo.graph, repo.holds, repo.index:
        case GraphStore() as graph, HoldStore() as holds, IndexFiles(
            supplied=None
        ) if (
            graph.path.parent != holds.path.parent
            and not status.untracked
            and status.unchanged.keys() == status.tracked
            and next(repo.checkout.staged(), None) is None
            and (commit := repo.checkout.head_commit()) is not None
        ):
            return ClaimSources(
                path=holds.path.with_name("claim-sources.zst"),
                nodes=graph.nodes,
                commit=commit,
            )
        case _:
            return None


@final
@stateful
class _Workspace:
    repo: _Repository

    def config_reads(self) -> ConfigReads:
        return ConfigReads(
            self.repo.checkout.contents,
            tracked=self.repo.checkout.tracked_files(),
        )

    def refreshed(
        self,
        status: WorktreeStatus,
        *,
        view: IndexView,
        collection: PytestDiscovery | Miscollected | None = None,
        claim: _PreparedIndex | None = None,
    ) -> Refresh:
        refreshing = _refreshing(
            self.repo, status, view=view, collection=collection, claim=claim
        )
        return raised(refreshing > run)

    def current(self) -> SymbolGraph:
        reads = self.config_reads()
        plan = _index_plan(self.repo.indexers, reads=reads)
        if _index_stale(
            self.repo.checkout,
            built=self.repo.index.last_build(),
            plan=plan,
        ):
            _refresh_in_background(self.repo, plan=plan)
        _ = self.repo.refresh()
        return self.repo.graph

    def base(self) -> Commit | None:
        match self.repo.checkout.head_commit():
            case None:
                return None
            case head:
                return Commit(head)

    def worktree(self) -> WorktreeRoot:
        return WorktreeRoot(str(self.repo.checkout.root))

    @contextmanager
    def sources(
        self,
        index: IndexState,
        *,
        reads: ConfigReads,
        interpreter: InterpreterEvidence = InterpreterEvidence.PROBE,
    ) -> Generator[_Sources]:
        with self.repo.graph.pinned() as graph:
            yield _Sources(
                index=index,
                graph=graph,
                checkout=self.repo.checkout,
                reads=reads,
                interpreter=interpreter,
            )

    def _editing_graph(
        self,
        session: ExitStack,
        status: WorktreeStatus,
        *,
        view: IndexView,
        claim: _PreparedIndex | None,
        collection: PytestDiscovery | Miscollected,
    ) -> GraphRead:
        shared = (
            _claim_sources(self.repo, status=status)
            if claim is not None and claim.pending is not None
            else None
        )
        with pending_graph(
            shared, status=status, collection=_fixtures(collection)
        ) as pending:
            if pending is not None and claim is not None:
                if claim.superseded():
                    raise _SupersededClaimError
                if borrowed := pending.read(session):
                    return borrowed
            _ = self.refreshed(
                status, view=view, collection=collection, claim=claim
            )
            graph = session.enter_context(self.repo.graph.pinned())
            match self.repo.graph:
                case GraphStore() as store if pending is not None:
                    pending.remember(store, root=graph.root)
                case _:
                    pass
            return graph

    @contextmanager
    def editing(
        self,
        view: IndexView,
        *,
        claim: _PreparedIndex | None = None,
    ) -> Generator[tuple[_Sources, WorktreeStatus]]:
        with ExitStack() as session:
            if claim is not None and claim.pending is not None:
                status = self.repo.checkout.status()
                reads = ConfigReads(
                    self.repo.checkout.contents, tracked=status.tracked
                )
                graph = self._editing_graph(
                    session,
                    status,
                    view=view,
                    claim=claim,
                    collection=reads.collection,
                )
            else:
                opening = _editing_refresh(self.repo, view=view, claim=claim)
                status, reads = raised(opening > run)
                graph = session.enter_context(self.repo.graph.pinned())
            yield (
                _Sources(
                    index=view.state,
                    graph=graph,
                    checkout=self.repo.checkout,
                    reads=reads,
                    interpreter=InterpreterEvidence.OMIT,
                    untracked=status.untracked,
                ),
                status,
            )

    def snapshot(self) -> WorkspaceRead[Snapshot]:
        with self.editing(self.repo.index.view()) as (sources, status):
            match sources.tree():
                case InvalidPath() as invalid:
                    return invalid
                case tree:
                    linked = _Snapshots(
                        repo=self.repo, tracked=sources.reads.tracked
                    ).linked(tree, sources=sources, status=status)
        match _validated(linked):
            case Opened() as opened:
                return opened.session
            case problem:
                return problem

    def test_candidates(
        self,
        symbols: OrderedSequence[Symbol],
        *,
        inventory: TestInventory,
    ) -> FrozenOrderedSet[SymbolId]:
        checkout = self.repo.checkout
        files = (
            classify(path)
            for name in checkout.tracked_files(status=checkout.status())
            if isinstance(path := parse_path(name), RepoPath)
        )
        reads = self.config_reads()
        available = FrozenList.of(files)
        settings = reads.collection
        by_id = FrozenOrderedDict.of_pairs(
            (symbol.id, symbol) for symbol in symbols
        )
        discovered = (
            collection_ignores(settings, files=available, reads=reads)
            if isinstance(settings, PytestDiscovery)
            else DEFAULT_DISCOVERY
        )
        return FrozenOrderedSet.of(
            test_candidates(by_id, discovery=discovered, inventory=inventory)
        )

    def _committed_changes(
        self,
        base: str,
        *,
        path_names: Iterable[str],
    ) -> Iterator[Change]:
        checkout = self.repo.checkout
        for path in path_names:
            yield from _diff(
                path,
                old=checkout.read_revision(path, revision=base),
                new=checkout.read_revision(path),
            )

    def counts(
        self,
        symbols: OrderedSequence[Symbol],
        *,
        measures: Measures | None,
    ) -> FrozenOrderedDict[str, Counts]:
        if measures is None:
            return FrozenOrderedDict()
        paths = FrozenOrderedSet.of(str(symbol.id.path) for symbol in symbols)
        sources = self.repo.checkout.contents(paths)
        return FrozenOrderedDict.of_pairs(
            source_counts(sources, measures=measures)
        )

    def map_relationships(self, codemap: CodeMap) -> CodeMap:
        view = self.repo.index.view()
        reads = self.config_reads()
        plan = _index_plan(self.repo.indexers, reads=reads)
        with self.sources(
            view.state, reads=reads, interpreter=InterpreterEvidence.OMIT
        ) as sources:
            result = _Snapshots(repo=self.repo, tracked=reads.tracked).opened(
                sources, status=self.repo.checkout.status()
            )
        match result:
            case Snapshot() as opened:
                pass
            case failure:
                return amend(
                    codemap,
                    to(CodeMap, limitations=FrozenList(str(failure))),
                )
        problem = _unindexed(opened, plan=plan, index=view.state)
        match read_declarations(reads.value(PYPROJECT_PATH)):
            case Misdeclared() as invalid:
                snapshot, declared = opened, invalid
            case declarations:
                snapshot = amend(
                    opened, to(Snapshot, declarations=declarations)
                )
                declared = misdeclared(snapshot)
        graph = dependency_graph((), snapshot=snapshot)
        limitations = FrozenList(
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
        )
        new_relationships = FrozenList.of(relationships(graph))
        return amend(
            codemap,
            to(
                CodeMap,
                relationships=new_relationships,
                limitations=limitations,
                files=FrozenList.of(opened.files),
                packages=opened.graph.packages,
            ),
        )

    def changes_since(self, base: str | None) -> MapChanges | NoMergeBase:
        if base is None:
            return MapChanges()
        match self.repo.checkout.merge_base(base):
            case NoMergeBase() as unrelated:
                return unrelated
            case shared:
                paths = FrozenList.of(self.repo.checkout.changed_paths(shared))
                committed_changes = self._committed_changes(
                    shared, path_names=graphed(paths)
                )
                changes = FrozenList.of(committed_changes)
                mapped = FrozenOrderedSet.of(
                    str(change.symbol_id.path) for change in changes
                )
                return MapChanges(
                    changes=changes,
                    unmapped=FrozenList.of(
                        path for path in paths if path not in mapped
                    ),
                    paths=FrozenList.of(map(MapFile, paths)),
                )


def _configurations(
    digests: OrderedMapping[RepoPath, FileDigest],
    *,
    reads: ConfigReads,
) -> ConfigFiles:
    return ConfigFiles(
        settings=FrozenOrderedDict.of_pairs(
            (
                path,
                config_settings(reads.value(path), content=digest.content),
            )
            for path, digest in digests.items()
        ),
        manifests=FrozenOrderedDict.of_pairs(
            (path, manifest)
            for path in digests
            if (manifest := reads.manifest(path)) is not None
        ),
    )


@final
class _CheckoutInputs:
    def __init__(
        self,
        *,
        repo: _Repository,
        tracked: OrderedSet[str],
        directories: DirectoryReads | None = None,
    ) -> None:
        self.repo = repo
        self.tracked = tracked
        self.directories = directories
        self._inventory: Inventory | None = None

    @do
    def scanning(self) -> Steps[Inventory, InstallationError]:
        if self._inventory is not None:
            return self._inventory
        found = yield from Inventory.for_checkout(
            self.repo.checkout.root / VENV,
            tracked=self.tracked,
            details=PackageDetails.PROVIDERS,
            reads=self.directories,
        )
        self._inventory = found
        return found

    @property
    def inventory(self) -> Inventory:
        if self._inventory is not None:
            return self._inventory
        if not uses_python(self.tracked):
            return NOTHING_INSTALLED
        return raised(self.scanning() > run)

    def pins(
        self,
        digests: OrderedMapping[RepoPath, FileDigest],
        *,
        reads: ConfigReads,
        built: IndexInfo | None,
        interpreter: InterpreterEvidence,
    ) -> Pins:
        return Pins(
            key_format=KEY_FORMAT,
            librarian=VERSION,
            python=python_pin(reads.data(PYTHON_VERSION)),
            interpreter=self.repo.tree.interpreter()
            if LOCKFILE in digests and interpreter is InterpreterEvidence.PROBE
            else None,
            indexers=built.indexers if built is not None else FrozenList(),
            index=_indexed(built),
        )

    def refused(
        self,
        snapshot: Snapshot,
        *,
        reads: ConfigReads,
        index: IndexState | None,
    ) -> KeyingRefused | None:
        if issue := self.unready(snapshot, reads=reads, index=index):
            return issue
        tested = (
            raised(self.repo.tree.provenance() > run)
            if LOCKFILE in snapshot.files
            else ()
        )
        return self.unlocked(snapshot, reads=reads, tested=tested)

    def unready(
        self,
        snapshot: Snapshot,
        *,
        reads: ConfigReads,
        index: IndexState | None,
    ) -> KeyingRefused | None:
        if lag := interpreter_lags(snapshot.pins):
            return lag
        if index is None:
            return None
        lock = ProjectLock.of(reads.lock, versions=snapshot.lock)
        wanted = dependencies(lock.sources, installed=self.inventory.packages)
        return dependency_refused(
            wanted,
            indexes=index.dependency_indexes(wanted),
            files=snapshot.files,
        )

    def unlocked(
        self,
        snapshot: Snapshot,
        *,
        reads: ConfigReads,
        tested: Iterable[Installed],
    ) -> KeyingRefused | None:
        lock = ProjectLock.of(reads.lock, versions=snapshot.lock)
        found = FrozenList.of(tested)
        return lock.refused(self.inventory.packages) or (
            lock.refused(found) if found else None
        )

    @catching(InstallationError)
    def projected(
        self,
        reads: ConfigReads,
    ) -> Snapshot | KeyingRefused | None:
        if read_declarations(reads.value(PYPROJECT_PATH)) != NO_DECLARATIONS:
            return None
        if self.repo.collection_error is not None and uses_python(self.tracked):
            return self.repo.collection_error
        match self.repo.tree.synced():
            case EnvironmentFailed() as failed:
                return failed
            case _:
                pass
        checkout = self.repo.checkout
        status = checkout.status()
        if status.tracked != self.tracked:
            return GraphChanged()
        match mounted_tree(self.tracked, mounted=()):
            case InvalidPath() as invalid:
                return invalid
            case tree:
                pass
        return self._snapshot(tree, reads=reads, status=status)

    def _snapshot(
        self,
        tree: FileTree,
        *,
        reads: ConfigReads,
        status: WorktreeStatus,
    ) -> Snapshot | KeyingRefused:
        files = FrozenOrderedDict.of(
            self.repo.checkout.digests(tree, status=status)
        )
        settings = config_digests(files)
        reads.load(settings)
        configs = _configurations(settings, reads=reads)
        match package_graph(
            configs.manifests.values(),
            tree=tree,
            python_roots=_fixtures(reads.collection).python_roots,
        ):
            case DuplicatePackage() as duplicate:
                return duplicate
            case packages:
                pass
        snapshot = Snapshot(
            tree=tree,
            files=files,
            scope=AnalysisScope.PROJECTED,
            graph=Graph.of(
                symbols=FrozenList(),
                edges=FrozenList(),
                packages=packages,
                configs=Configs.of(configs.settings),
            ),
            pins=self.pins(
                files,
                reads=reads,
                built=None,
                interpreter=InterpreterEvidence.PROBE,
            ),
            manifests=configs.manifests,
            lock=lock_of(reads.lock.sources),
        )
        if issue := self.refused(snapshot, reads=reads, index=None):
            return issue
        return _discovered(snapshot, collection=reads.collection, reads=reads)

    @cached_property
    def environment(self) -> Environment:
        providers = Providers(distributions=self.inventory.providers)
        return self.repo.graph.environment(
            providers.listing(),
            digest=providers.digest(),
            scan=providers.environment,
        )


@final
@record
class _Layout:
    files: FrozenOrderedDict[RepoPath, FileDigest]
    configs: ConfigFiles
    packages: PackageGraph
    unlinked: DuplicatePackage | None


@final
@record
class _Resync:
    digests: FrozenOrderedDict[RepoPath, FileDigest]
    configs: ConfigFiles
    packages: PackageGraph


@do
def _merged(
    first: Effect[OrderedMapping[str, bytes]],
    second: Effect[OrderedMapping[str, bytes]],
) -> Steps[OrderedMapping[str, bytes], Never]:
    found = yield from first
    more = yield from second
    return FrozenOrderedDict.of(found) | more


@do
def _present(
    repo: _Repository,
    status: WorktreeStatus,
    *,
    mounted: InstalledFiles,
) -> Steps[OrderedMapping[str, FileStat], Never]:
    paths = repo.checkout.tracked_files(status=status)
    tracked = yield from repo.checkout.reads.stats(graphed(paths))
    installed = yield from mounted.stats()
    return FrozenOrderedDict.of(tracked) | installed


@do
def _collected(
    repo: _Repository,
    status: WorktreeStatus,
) -> Steps[PytestDiscovery | Miscollected, Never]:
    reads = ConfigReads(repo.checkout.contents, tracked=status.tracked)
    yield from _tracked_loaded(reads.collecting(), repo=repo, reads=reads)
    return reads.collection


@do
def _reindexed(
    writer: GraphUpdate,
    *,
    view: IndexView,
) -> Steps[bool, OSError]:
    stamp = view.state.stamp
    if writer.wants_index(stamp):
        yield from view.loading()
    return writer.load_index(stamp, contents=view.load)


@do
def _changed_files(
    repo: _Repository,
    stale: OrderedMapping[str, FileStat],
    *,
    mounted: InstalledFiles,
) -> Steps[ReadChanges, Never]:
    local = FrozenList.of(path for path in stale if path not in mounted.files)
    contents = yield from _merged(
        mounted.reading(stale), repo.checkout.reads.contents(local)
    )
    return partial(read_files, contents=contents)


@do
def _refreshing(
    repo: _Repository,
    status: WorktreeStatus,
    *,
    view: IndexView,
    collection: PytestDiscovery | Miscollected | None,
    claim: _PreparedIndex | None,
) -> Steps[Refresh, OSError]:
    mounted = InstalledFiles(view.state.dependencies)
    present = yield from _present(repo, status, mounted=mounted)
    selected = (
        collection
        if collection is not None
        else (yield from _collected(repo, status))
    )
    parser = yield from parser_digested()
    with repo.graph.update(parser) as writer:
        replaced = claim is not None and (yield from claim.superseding())
        if replaced:
            raise _SupersededClaimError
        reindexed = yield from _reindexed(writer, view=view)
        stale = writer.unread(present, status=status)
        read = yield from _changed_files(repo, stale, mounted=mounted)
        files = writer.store(
            present,
            read=read,
            prepared=view.working,
            collection=_fixtures(selected),
            status=status,
        )
        after = yield from parser_digested()
        if parser is not None and parser != after:
            raise parser_changed()
    return Refresh(
        files=files,
        index=IndexRefresh.PERFORMED if reindexed else IndexRefresh.UNCHANGED,
    )


@do
def _refreshed_now(
    repo: _Repository,
    *,
    view: IndexView,
    collection: PytestDiscovery | Miscollected | None,
) -> Steps[Refresh, OSError]:
    status = yield from repo.checkout.reads.status()
    refreshed = yield from _refreshing(
        repo, status, view=view, collection=collection, claim=None
    )
    return refreshed


@do
def _editing_refresh(
    repo: _Repository,
    *,
    view: IndexView,
    claim: _PreparedIndex | None,
) -> Steps[tuple[WorktreeStatus, ConfigReads], OSError]:
    status = yield from repo.checkout.reads.status()
    reads = ConfigReads(repo.checkout.contents, tracked=status.tracked)
    yield from _tracked_loaded(reads.collecting(), repo=repo, reads=reads)
    yield from _refreshing(
        repo, status, view=view, collection=reads.collection, claim=claim
    )
    return status, reads


@do
def _refresh(repo: _Repository) -> Steps[Refresh, OSError]:
    status = yield from repo.checkout.reads.status()
    view = yield from repo.index.viewing()
    refreshed = yield from _refreshing(
        repo, status, view=view, collection=None, claim=None
    )
    return refreshed


@do
def _refreshed_view(repo: _Repository) -> Steps[IndexView, OSError]:
    view = yield from repo.index.viewing()
    status = yield from repo.checkout.reads.status()
    yield from _refreshing(repo, status, view=view, collection=None, claim=None)
    return view


def _tracked_loaded(
    paths: Iterable[RepoPath],
    *,
    repo: _Repository,
    reads: ConfigReads,
) -> Effect[None]:
    tracked = FrozenList.of(
        path for path in paths if str(path) in reads.tracked
    )
    return reads.loading(tracked, contents=repo.checkout.reads.contents)


@final
class _Snapshots:
    def __init__(
        self,
        *,
        repo: _Repository,
        tracked: OrderedSet[str],
        directories: DirectoryReads | None = None,
    ) -> None:
        self.repo = repo
        self.tracked = tracked
        self.inputs = _CheckoutInputs(
            repo=repo, tracked=tracked, directories=directories
        )

    def keyed(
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
        new_configs = Configs.of(
            configs.settings,
            imports=third_party_paths(rows.third_party),
            environment=self.inputs.environment,
        )
        return Snapshot(
            tree=tree,
            graph=Graph.of(
                import_graph(rows.files, tree=tree),
                symbols=sources.graph.stored_symbols(),
                edges=sources.graph.symbol_edges(),
                packages=packages,
                configs=new_configs,
            ),
            files=FrozenOrderedDict.of(digests),
            pins=self.pins(
                digests,
                sources=sources,
            ),
            lock=lock_of(sources.reads.lock.sources),
            manifests=configs.manifests,
            syntax_errors=FrozenOrderedSet.of(
                built.syntax_errors if built is not None else ()
            ),
            indexed_sources=_indexed_sources(sources.index, files=digests),
            literals=mentions.literals,
            position_readers=mentions.position_readers,
        )

    def pins(
        self,
        digests: OrderedMapping[RepoPath, FileDigest],
        *,
        sources: _Sources,
    ) -> Pins:
        return self.inputs.pins(
            digests,
            reads=sources.reads,
            built=sources.index.built,
            interpreter=sources.interpreter,
        )

    def matches(self, snapshot: Snapshot, *, sources: _Sources) -> bool:
        built = sources.index.built
        return (
            snapshot.pins == self.pins(snapshot.files, sources=sources)
            and snapshot.indexed_sources
            == _indexed_sources(sources.index, files=snapshot.files)
            and snapshot.syntax_errors
            == FrozenOrderedSet.of(
                built.syntax_errors if built is not None else ()
            )
            and snapshot.graph.configs.environment == self.inputs.environment
            and snapshot.lock == lock_of(sources.reads.lock.sources)
        )

    def _layout(
        self,
        tree: FileTree,
        *,
        sources: _Sources,
        status: WorktreeStatus,
    ) -> _Layout:
        return self.laid_out(
            tree,
            sources=sources,
            digests=sources.digests(tree, status=status),
        )

    def laid_out(
        self,
        tree: FileTree,
        *,
        sources: _Sources,
        digests: OrderedMapping[RepoPath, FileDigest],
    ) -> _Layout:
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
        return _Layout(
            files=FrozenOrderedDict.of(digests),
            configs=configs,
            packages=packages,
            unlinked=unlinked,
        )

    @catching(InstallationError)
    def holding(
        self,
        tree: FileTree,
        *,
        sources: _Sources,
        status: WorktreeStatus,
        request: ClaimRequest,
    ) -> _HoldView:
        layout = self._layout(tree, sources=sources, status=status)
        _ = self.inputs.inventory
        graph = Graph.of(
            symbols=sources.graph.definitions(request.targets),
            edges=FrozenList(),
            configs=Configs.of(layout.configs.settings),
        )
        return _HoldView(
            scope=EditScope(tree=tree, graph=graph, files=layout.files),
            pins=self.pins(layout.files, sources=sources),
            unlinked=layout.unlinked,
        )

    @catching(InstallationError)
    def linked(
        self,
        tree: FileTree,
        *,
        sources: _Sources,
        status: WorktreeStatus,
    ) -> Opened:
        layout = self._layout(tree, sources=sources, status=status)
        return Opened(
            session=self.keyed(
                tree,
                sources=sources,
                packages=layout.packages,
                digests=layout.files,
                configs=layout.configs,
            ),
            unlinked=layout.unlinked,
        )

    def opened(
        self,
        sources: _Sources,
        *,
        status: WorktreeStatus,
    ) -> WorkspaceRead[Snapshot | DuplicatePackage | GraphChanged]:
        match sources.tree():
            case InvalidPath() as invalid:
                return invalid
            case tree:
                linked = self.linked(tree, sources=sources, status=status)
        match _validated(linked):
            case EnvironmentFailed() as failure:
                return failure
            case opened:
                if not sources.reads.matches(opened.session.files):
                    return GraphChanged()
                return opened.unlinked or without_names(opened.session)

    def contents(
        self,
        path_names: OrderedSequence[str],
        *,
        mounted: InstalledFiles,
    ) -> FrozenOrderedDict[str, bytes]:
        return mounted.contents(path_names) | self.repo.checkout.contents(
            FrozenList.of(
                path for path in path_names if path not in mounted.files
            )
        )

    def _decoded(
        self,
        digests: OrderedMapping[RepoPath, FileDigest],
        *,
        sources: _Sources,
    ) -> ConfigFiles:
        reads = sources.reads
        contents = partial(
            self.contents,
            mounted=InstalledFiles(sources.index.dependencies),
        )
        reads.load(
            digests,
            contents=contents,
        )
        return _configurations(digests, reads=reads)


@final
class _Keying:
    def __init__(self, snapshots: _Snapshots) -> None:
        self.snapshots: Final = snapshots
        self.repo: Final = snapshots.repo
        self.inputs: Final = snapshots.inputs
        self.tracked: Final = snapshots.tracked

    def _scanned(self) -> Effect[Inventory | None]:
        return self.inputs.scanning() | Ok(None)

    @do
    def _digests(
        self,
        tree: FileTree,
        *,
        sources: _Sources,
        status: WorktreeStatus,
    ) -> Steps[OrderedMapping[RepoPath, FileDigest], Never]:
        tracked = yield from self.repo.checkout.reads.digests(
            tree, status=status
        )
        return sources.with_mounted(tracked)

    def _contents(
        self,
        sources: _Sources,
        path_names: OrderedSequence[str],
    ) -> Effect[OrderedMapping[str, bytes]]:
        mounted = InstalledFiles(sources.index.dependencies)
        local = FrozenList.of(
            name for name in path_names if name not in mounted.files
        )
        return _merged(
            mounted.reading(path_names),
            self.repo.checkout.reads.contents(local),
        )

    def _loaded(
        self,
        paths: Iterable[RepoPath],
        *,
        sources: _Sources,
    ) -> Effect[None]:
        contents = partial(self._contents, sources)
        return sources.reads.loading(paths, contents=contents)

    @do
    def reading(
        self,
        since: Since | None,
        *,
        sources: _Sources,
        prepared: _Verification,
    ) -> Steps[Snapshot | KeyingRefused, OSError | Malformed]:
        if self.repo.collection_error is not None and uses_python(self.tracked):
            return self.repo.collection_error
        match (yield from self.repo.tree.syncing()):
            case EnvironmentFailed() as failed:
                return failed
            case _:
                pass
        status = yield from self.repo.checkout.reads.status()
        if status.tracked != sources.reads.tracked:
            return GraphChanged()
        match since:
            case Since(session=snapshot, changed=changed) if sources.same_files(
                snapshot.tree,
                status=status,
            ):
                found = yield from self._resyncing(
                    Since(session=snapshot, changed=changed),
                    sources=sources,
                    status=status,
                )
            case _:
                found = yield from self._opening(sources, status=status)
        match found:
            case Snapshot() as snapshot:
                checked = yield from self._verifying(
                    snapshot,
                    sources=sources,
                    prepared=prepared,
                )
                return checked
            case failed:
                return failed

    @do
    def _opening(
        self,
        sources: _Sources,
        *,
        status: WorktreeStatus,
    ) -> Steps[
        WorkspaceRead[Snapshot | DuplicatePackage | GraphChanged], Never
    ]:
        match sources.tree():
            case InvalidPath() as invalid:
                return invalid
            case tree:
                pass
        digests = yield from self._digests(tree, sources=sources, status=status)
        _ = yield from self._loaded(config_digests(digests), sources=sources)
        _ = yield from _tracked_loaded(
            (PYTHON_VERSION, LOCKFILE), repo=self.repo, reads=sources.reads
        )
        inventory = yield from self._scanned()
        if inventory is None:
            return INVALID_INSTALLATION
        layout = self.snapshots.laid_out(tree, sources=sources, digests=digests)
        session = self.snapshots.keyed(
            tree,
            sources=sources,
            packages=layout.packages,
            digests=layout.files,
            configs=layout.configs,
        )
        if not sources.reads.matches(session.files):
            return GraphChanged()
        return layout.unlinked or without_names(session)

    @do
    def _verifying(
        self,
        snapshot: Snapshot,
        *,
        sources: _Sources,
        prepared: _Verification,
    ) -> Steps[Snapshot | KeyingRefused, Never]:
        reads = sources.reads
        if problem := _unindexed(
            snapshot, plan=prepared.plan, index=sources.index
        ) or self.inputs.unready(snapshot, reads=reads, index=sources.index):
            return problem
        tested = yield from self._tested(snapshot)
        if tested is None:
            return INVALID_INSTALLATION
        if problem := self.inputs.unlocked(
            snapshot, reads=reads, tested=tested
        ) or sources.changed(
            snapshot, collection=_fixtures(prepared.collection)
        ):
            return problem
        declared = _declared(snapshot, reads=reads)
        match declared:
            case Misdeclared():
                return declared
            case _:
                pass
        files = tree_files(declared.tree)
        _ = yield from _tracked_loaded(
            conftest_paths(files), repo=self.repo, reads=reads
        )
        match _discovered(
            declared, collection=prepared.collection, reads=reads
        ):
            case Snapshot() as collected:
                return amend(
                    collected,
                    to(
                        Snapshot,
                        uncertain_imports=sources.uncertain_imports(collected),
                    ),
                )
            case failed:
                return failed

    def _tested(
        self,
        snapshot: Snapshot,
    ) -> Effect[OrderedSequence[Installed] | None]:
        if LOCKFILE not in snapshot.files:
            return settled(NOTHING_TESTED)
        return self.repo.tree.provenance() | Ok(None)

    @do
    def _resyncing(
        self,
        since: Since,
        *,
        sources: _Sources,
        status: WorktreeStatus,
    ) -> Steps[
        Snapshot | DuplicatePackage | GraphChanged | EnvironmentFailed, Never
    ]:
        snapshot, changed = since.session, since.changed
        tree = snapshot.tree
        reads = sources.reads
        digests = yield from self._digests(tree, sources=sources, status=status)
        _ = yield from _tracked_loaded(
            (PYTHON_VERSION, LOCKFILE), repo=self.repo, reads=reads
        )
        if not reads.matches(digests):
            return GraphChanged()
        if not changed and digests == snapshot.files:
            inventory = yield from self._scanned()
            if inventory is None:
                return INVALID_INSTALLATION
            if self.snapshots.matches(snapshot, sources=sources):
                return snapshot
        refreshed = yield from self._refreshing(
            since, sources=sources, digests=digests
        )
        return refreshed

    @do
    def _refreshing(
        self,
        since: Since,
        *,
        sources: _Sources,
        digests: OrderedMapping[RepoPath, FileDigest],
    ) -> Steps[
        Snapshot | DuplicatePackage | GraphChanged | EnvironmentFailed, Never
    ]:
        snapshot, changed = since.session, since.changed
        reads = sources.reads
        inputs = config_digests(digests)
        stale = stale_configs(snapshot, configs=inputs)
        _ = yield from self._loaded(stale, sources=sources)
        configs = carried(
            snapshot,
            fresh=_configurations(stale, reads=reads),
            paths=inputs.keys(),
        )
        if not reads.matches(digests):
            return GraphChanged()
        match package_graph(
            configs.manifests.values(),
            tree=snapshot.tree,
            python_roots=_fixtures(reads.collection).python_roots,
        ):
            case DuplicatePackage() as duplicate:
                return duplicate
            case packages:
                pass
        inventory = yield from self._scanned()
        if inventory is None:
            return INVALID_INSTALLATION
        return self._resynced(
            snapshot,
            changed=changed,
            sources=sources,
            current=_Resync(
                digests=FrozenOrderedDict.of(digests),
                configs=configs,
                packages=packages,
            ),
        )

    def _resynced(
        self,
        snapshot: Snapshot,
        *,
        changed: OrderedSet[RepoPath],
        sources: _Sources,
        current: _Resync,
    ) -> Snapshot:
        built = sources.index.built
        tree, digests = snapshot.tree, current.digests
        packages, configs = current.packages, current.configs
        if (
            packages != snapshot.graph.packages
            or snapshot.syntax_errors
            or (built is not None and built.syntax_errors)
        ):
            return without_names(
                self.snapshots.keyed(
                    tree,
                    sources=sources,
                    packages=packages,
                    digests=digests,
                    configs=configs,
                )
            )
        return resynced(
            snapshot,
            rows=sources.graph.changed_rows(changed, packages=packages),
            current=Current(
                files=FrozenOrderedDict.of(digests),
                pins=self.snapshots.pins(digests, sources=sources),
                lock=lock_of(sources.reads.lock.sources),
                indexed_sources=_indexed_sources(sources.index, files=digests),
            ),
            configs=configs,
            environment=self.inputs.environment,
        )


def _snapshot(
    repo: _Repository,
    since: Since | None,
    *,
    sources: _Sources,
    prepared: _Verification,
    directories: DirectoryReads | None = None,
) -> Effect[Snapshot | KeyingRefused, OSError | Malformed]:
    snapshots = _Snapshots(
        repo=repo, tracked=sources.reads.tracked, directories=directories
    )
    return _Keying(snapshots).reading(since, sources=sources, prepared=prepared)


@final
@stateful
class _Capture:
    repo: _Repository
    sources: _Sources
    prepared: _Verification
    directories: DirectoryReads | None

    def __call__(self, since: Since | None) -> Snapshot | KeyingRefused:
        capturing = _snapshot(
            self.repo,
            since,
            sources=self.sources,
            prepared=self.prepared,
            directories=self.directories,
        )
        return raised(capturing > run)


def _coverage_gap(
    request: ClaimRequest,
    *,
    sources: _Sources,
) -> str | None:
    built = sources.index.built
    if built is None or RUST_ANALYZER not in built.indexers:
        return None
    targets = FrozenOrderedSet.of(
        item
        for item in request.targets.symbols
        if language_of(item.path) is Language.RUST
    )
    if not targets:
        return None
    missing = targets - sources.graph.covered(targets)
    if not missing:
        return None
    first = min(missing)
    if first.rust_macro:
        return (
            f"The Rust index cannot confirm dependencies generated by {first}."
        )
    return f"Rust index lacks a confirmed definition for {first}."


def _confirm_definitions(
    prepared: _PreparedIndex,
    *,
    request: ClaimRequest,
    sources: _Sources,
    scope: EditScope,
) -> Result[_PreparedIndex, str]:
    gap = _coverage_gap(request, sources=sources)
    if gap is None:
        return Ok(prepared)
    if prepared.policy is not ClaimPolicy.WARN_ON_RUST_GAPS:
        return Err(gap)
    if changed := _recheck_sources(prepared, sources=sources, scope=scope):
        return Err(str(changed))
    warning = (
        f"{gap} Using source names for uncovered declarations. "
        "Name matching can miss aliases or flag unrelated symbols. "
        "Declare critical reads explicitly."
    )
    return Ok(amend(prepared, to(_PreparedIndex, warning=warning)))


@final
@stateful
class _Edits:
    repo: _Repository

    def confirmed(
        self,
        prepared: _PreparedIndex,
        *,
        request: ClaimRequest,
        sources: _Sources,
        opened: _HoldView,
    ) -> Result[_PreparedIndex, str]:
        if prepared.warning is not None:
            indexes = _Indexes(repo=self.repo)
            problem = indexes.changed_attempt(
                prepared, sources=sources, scope=opened.scope
            )
            return Err(str(problem)) if problem else Ok(prepared)
        if not prepared.plan.commands:
            return Ok(prepared)
        collection = _fixtures(sources.reads.collection)
        if stale := sources.changed(
            opened.scope, collection=collection
        ) or _unindexed(opened, plan=prepared.plan, index=sources.index):
            return Err(str(stale))
        return _confirm_definitions(
            prepared, request=request, sources=sources, scope=opened.scope
        )

    def claim(
        self,
        agent: Identity,
        *,
        request: ClaimRequest,
        prepared: _PreparedIndex,
        sources: _Sources,
        status: WorktreeStatus,
    ) -> ClaimResult:
        match sources.tree():
            case InvalidPath() as invalid:
                return amend(_NOTHING, to(ClaimResult, error=str(invalid)))
            case tree:
                snapshots = _Snapshots(
                    repo=self.repo, tracked=sources.reads.tracked
                )
                held = snapshots.holding(
                    tree, sources=sources, status=status, request=request
                )
        match _validated(held):
            case EnvironmentFailed() as failure:
                return amend(_NOTHING, to(ClaimResult, error=str(failure)))
            case opened:
                pass
        match request.terms(opened.scope.graph):
            case Err(unknown):
                return amend(_NOTHING, to(ClaimResult, error=str(unknown)))
            case resolved:
                terms = resolved.value
        match self.confirmed(
            prepared, request=request, sources=sources, opened=opened
        ):
            case Err(error):
                return amend(_NOTHING, to(ClaimResult, error=error))
            case accepted:
                checked = accepted.value

        def scope(needed: EditSources) -> EditScope:
            return opened.scope.with_uses(sources.graph.direct_uses(needed))

        result = self.held(
            agent,
            terms=terms,
            scope=scope,
            source=checked,
        )
        return self.tested(
            amend(result, to(ClaimResult, unlinked=opened.unlinked)),
            snapshot=opened.scope,
            graph=sources.graph,
        )

    def held(
        self,
        agent: Identity,
        *,
        terms: Terms,
        scope: Callable[[EditSources], EditScope],
        source: _PreparedIndex | None = None,
    ) -> ClaimResult:
        name = name_of(agent)
        workspace = _Workspace(repo=self.repo)

        def session_plan(live: OrderedSequence[Held], cap: int) -> ClaimPlan:
            sources = edit_sources(terms, live=live)
            planned = plan_claim(
                name, terms=terms, snapshot=scope(sources), live=live, cap=cap
            )
            check_request()
            if source is None:
                return planned
            if source.superseded():
                problem = IndexFailure(stage=IndexStage.INPUTS)
                return amend(
                    planned, to(ClaimPlan, grant=None, error=str(problem))
                )
            return amend(planned, to(ClaimPlan, warning=source.warning))

        return self.repo.holds.claim(
            agent,
            plan=session_plan,
            base=workspace.base(),
            worktree=workspace.worktree(),
        )

    def tested(
        self,
        result: ClaimResult,
        *,
        snapshot: EditScope,
        graph: GraphRead,
    ) -> ClaimResult:
        writes = granted_writes(result.granted, snapshot=snapshot)
        if not writes:
            return result
        recorded = self.repo.graph.recorded_tests(writes)
        reads = _Workspace(repo=self.repo).config_reads()
        match _discovery(snapshot, collection=reads.collection, reads=reads):
            case PytestDiscovery() as resolved:
                collection = resolved
            case _:
                collection = DEFAULT_DISCOVERY
        return amend(
            result,
            to(
                ClaimResult,
                tests=hold_tests(
                    writes,
                    recorded=recorded,
                    snapshot=snapshot,
                    callers=graph.caller_ids,
                    collection=collection,
                ),
            ),
        )

    def planned(self, agent: Identity, *, terms: Terms) -> ClaimResult:
        view = raised(_refreshed_view(self.repo) > run)
        match self.repo.checkout.tree(mounted=view.state.mounted()):
            case InvalidPath() as invalid:
                return amend(_NOTHING, to(ClaimResult, error=str(invalid)))
            case tree:
                pass

        def scope(needed: EditSources) -> EditScope:
            return EditScope(
                tree=tree, graph=self.repo.graph.direct_uses(needed)
            )

        return self.held(agent, terms=terms, scope=scope)

    def check(self, agent: Identity, *, change: Proposed) -> Decision:
        if not change.edits:
            return decide(change.changes, result=_NOTHING)
        result = self.planned(agent, terms=change.automatic())
        return decide(
            change.changes,
            result=result,
        )

    def gate(
        self,
        author: Author,
        *,
        change: Proposed,
        notify: Notification,
    ) -> Decision:
        if not change.edits:
            return decide(change.changes, result=_NOTHING)
        workspace = _Workspace(repo=self.repo)
        match workspace.snapshot():
            case InvalidPath() | EnvironmentFailed() as invalid:
                failed = amend(_NOTHING, to(ClaimResult, error=str(invalid)))
                return decide(change.changes, result=failed)
            case snapshot:
                pass
        terms = change.automatic()
        checked = check_commit(
            author.agent,
            owner=author.owner,
            terms=terms,
            snapshot=snapshot,
            live=self.repo.holds.active(),
        )
        if author.base != workspace.base():
            return decide(
                change.changes,
                result=amend(
                    _NOTHING,
                    to(
                        ClaimResult,
                        error="HEAD moved while checking staged changes. Retry the commit.",
                    ),
                ),
            )
        if checked.ok and notify is Notification.SEND and change.changes:
            notify_others = partial(
                by_others,
                author=author,
                terms=terms,
                snapshot=snapshot,
            )
            _ = self.repo.holds.drift(notify_others)
        return decide(change.changes, result=checked)

    def check_edit(
        self,
        request: WriteRequest,
        *,
        path_text: str,
        current: bytes | None,
    ) -> Decision | None:
        match new_content(
            request.tool, tool_input=request.tool_input, current=current
        ):
            case None:
                return None
            case content:
                return self.check(
                    request.agent,
                    change=_proposed(path_text, old=current, new=content),
                )

    def staged(self) -> Iterator[Proposed]:
        for file in self.repo.checkout.staged():
            name = file.path.as_posix()
            yield _proposed(name, old=file.old, new=file.new)


@stream.step
def worker_status(
    current: IndexStatus,
    *,
    worker: PrepareGraph | None,
) -> IndexStatus:
    match worker:
        case ClaimWorker() if current.activity is None:
            return amend(current, to(IndexStatus, activity=worker.activity))
        case _:
            return current


def _claim_status(index: Index, *, worker: PrepareGraph | None) -> IndexStatus:
    return value(index.status() >> worker_status(worker=worker))


def _compiler_lock(indexer: Indexer, plan: IndexPlan) -> Path | None:
    match indexer:
        case ProcessIndexer(claim_lock=lock) if RUST_ANALYZER in indexer_pins(
            plan.commands
        ):
            return lock
        case _:
            return None


def _refresh_in_background(repo: _Repository, *, plan: IndexPlan) -> None:
    root = repo.checkout.root
    match repo:
        case Librarian(claim_worker=ClaimWorker() as worker):
            if _claim_status(repo.index, worker=worker).activity is not None:
                return
            worker.background(
                root, compiler_lock=_compiler_lock(repo.indexer, plan)
            )
        case _:
            _ = repo.index.rebuild(root)


def _prepare_claim(
    indexes: _Indexes,
    worker: PrepareGraph,
    *,
    selected: _PreparedIndex,
    trigger: IndexTrigger,
) -> _PreparedIndex | EnvironmentFailed | IndexFailure | IndexPending:
    request = Analysis(root=indexes.repo.checkout.root, trigger=trigger)
    lock = _compiler_lock(indexes.repo.indexer, selected.plan)
    match worker:
        case ClaimWorker() if (
            trigger is IndexTrigger.AUTOMATIC
            and lock is not None
            and _first_rust_index(indexes, selected) is not None
        ):
            worker.background(request.root, compiler_lock=lock)
            return IndexPending(activity="Preparing the first Rust index")
        case _:
            pass
    match worker(request, compiler_lock=lock):
        case PreparedGraph() as answer:
            reopening = _reopening(indexes, answer, plan=selected.plan)
            return raised(_installed(reopening) > run)
        case failure:
            return failure


def _first_rust_index(
    indexes: _Indexes,
    selected: _PreparedIndex,
) -> _FirstIndex | None:
    if indexes.claim_policy is not ClaimPolicy.WARN_ON_RUST_GAPS:
        return None
    repo = indexes.repo
    if (
        indexes.worker is None
        or repo.indexers != Detect()
        or RUST_ANALYZER not in indexer_pins(selected.plan.commands)
    ):
        return None
    match repo.index, repo.graph:
        case IndexFiles() as index, GraphStore() as graph if first_compilation(
            index, state=selected.view.state
        ) and graph.index_stamp() in {None, NO_INDEX}:
            return _FirstIndex(
                graph=graph,
                index=index,
                worker=indexes.worker,
                state=selected.view.state,
            )
        case _:
            return None


@do
def _pending_claim(
    indexes: _Indexes,
    waiting: IndexPending,
) -> Steps[_PreparedIndex | IndexPending, OSError]:
    selected = yield from indexes.needs.selecting(DependencyCheck.BEFORE_BUILD)
    pending = _first_rust_index(indexes, selected)
    if (
        pending is None
        or not (yield from pending.active())
        or (yield from selected.view.superseding())
    ):
        return waiting
    warning = (
        "Source-only claim while the first Rust index is pending. "
        "Name matching can miss aliases or flag unrelated symbols. "
        "Declare critical reads explicitly. Keep this session open for indexing."
    )
    return amend(selected, to(_PreparedIndex, pending=pending, warning=warning))


def _complete_inputs(scope: EditScope) -> bool:
    for file in tree_files(scope.tree):
        path = str(file.path)
        if not (indexed(path) or index_setting(path)):
            continue
        digest = scope.files.get(file.path)
        if digest is None or digest.mode is Mode.SYMLINK:
            return False
    return True


def _recheck_sources(
    prepared: _PreparedIndex,
    *,
    sources: _Sources,
    scope: EditScope,
) -> GraphChanged | None:
    status = sources.checkout.status()
    if (
        sources.untracked != status.untracked
        or not sources.same_files(scope.tree, status=status)
        or not _complete_inputs(scope)
    ):
        return GraphChanged()
    if (
        not sources.reads.matches(scope.files)
        or not prepared.reads.matches(scope.files)
        or sources.digests(scope.tree, status=status) != scope.files
        or prepared.superseded()
    ):
        return GraphChanged()
    return None


@stream.step
def _locked(
    inventory: Inventory,
    *,
    reads: ConfigReads,
) -> OrderedSequence[Dependency]:
    return dependencies(reads.lock.sources, installed=inventory.packages)


@final
@stateful
class _Checked:
    selected: _PreparedIndex
    needed: bool | InstallationError

    def ready(self, policy: IndexPolicy) -> _PreparedIndex:
        if policy is IndexPolicy.EXISTING:
            return amend(
                self.selected,
                to(_PreparedIndex, check=DependencyCheck.BEFORE_BUILD),
            )
        return self.selected


@final
@stateful
class _IndexNeeds:
    repo: _Repository
    directories: DirectoryReads | None
    policy: ClaimPolicy

    @do
    def selecting(
        self,
        check: DependencyCheck,
    ) -> Steps[_PreparedIndex, Never]:
        repo = self.repo
        reads = _Workspace(repo=repo).config_reads()
        planning = _planning(repo.indexers, reads=reads)
        yield from _tracked_loaded(planning, repo=repo, reads=reads)
        plan = _index_plan(repo.indexers, reads=reads)
        view = yield from repo.index.viewing()
        return _PreparedIndex(
            reads=reads, plan=plan, view=view, check=check, policy=self.policy
        )

    @do
    def checking(
        self,
        check: DependencyCheck,
        *,
        policy: IndexPolicy,
    ) -> Steps[_Checked, Never]:
        selected = yield from self.selecting(check)
        if policy is IndexPolicy.EXISTING:
            return _Checked(selected=selected, needed=False)
        needed = yield from self.needing(selected).merged()
        return _Checked(selected=selected, needed=needed)

    @do
    def preparing(
        self,
        trigger: IndexTrigger,
        *,
        policy: IndexPolicy,
        claiming: PrepareGraph | None,
    ) -> Steps[_Checked | IndexPending, OSError]:
        if claiming is not None:
            status = yield from self.repo.index.reading_status() >> (
                worker_status(worker=claiming)
            )
            if status.activity:
                return IndexPending(activity=status.activity.stage)
        selected = yield from self.selecting(DependencyCheck.BEFORE_BUILD)
        if policy is IndexPolicy.EXISTING:
            return _Checked(selected=selected, needed=False)
        needed = yield from self.needing(selected, trigger=trigger).merged()
        return _Checked(selected=selected, needed=needed)

    @do
    def depending(
        self,
        reads: ConfigReads,
    ) -> Steps[OrderedSequence[Dependency], InstallationError]:
        yield from _tracked_loaded((LOCKFILE,), repo=self.repo, reads=reads)
        if not uses_python(reads.tracked):
            return dependencies(
                reads.lock.sources, installed=NOTHING_INSTALLED.packages
            )
        scanning = Inventory.for_checkout(
            self.repo.checkout.root / VENV,
            tracked=reads.tracked,
            details=PackageDetails.CONTENTS,
            reads=self.directories,
        )
        found = yield from scanning >> _locked(reads=reads)
        return found

    @do
    def sourcing(
        self,
        reads: ConfigReads,
    ) -> Steps[BuildSources, InstallationError]:
        checkout = self.repo.checkout
        settings = FrozenList.of(
            path
            for name in filter(index_setting, reads.tracked)
            if isinstance(path := parse_path(name), RepoPath)
        )
        yield from _tracked_loaded(settings, repo=self.repo, reads=reads)
        contents = yield from checkout.reads.contents(
            filter(indexed, reads.tracked)
        )
        wanted = yield from self.depending(reads)
        return BuildSources(
            commit=checkout.head_commit(),
            sources=FrozenOrderedDict.of(contents),
            tracked=reads.tracked,
            settings=FrozenOrderedDict.of_pairs(
                (str(path), data)
                for path in settings
                if (data := reads.data(path)) is not None
            ),
            dependencies=FrozenList.of(wanted),
        )

    @do
    def _dependencies_behind(
        self,
        tracked: OrderedMapping[RepoPath, FileDigest],
        *,
        selected: _PreparedIndex,
    ) -> Steps[bool, InstallationError]:
        state = selected.view.state
        wanted = (
            (yield from self.depending(selected.reads))
            if selected.check is DependencyCheck.BEFORE_BUILD
            else state.dependencies
        )
        found = yield from mounted_digested(state.dependencies)
        mounted = FrozenOrderedDict.of_pairs(
            (path, FileDigest(content=digest, mode=Mode.REGULAR))
            for path, digest in found.items()
        )
        refused = dependency_refused(
            wanted,
            indexes=state.dependency_indexes(wanted),
            files=FrozenOrderedDict.of(tracked) | mounted,
        )
        return refused is not None

    @do
    def _unbuilt_behind(
        self,
        selected: _PreparedIndex,
    ) -> Steps[bool, InstallationError]:
        previous = selected.view.state.failed_inputs
        if previous is None:
            if selected.check is DependencyCheck.BEFORE_BUILD:
                yield from self.depending(selected.reads)
            return False
        taken = yield from self.sourcing(selected.reads)
        return attempted_inputs(taken, plan=selected.plan) != previous

    @do
    def _behind(
        self,
        selected: _PreparedIndex,
    ) -> Steps[bool, InstallationError]:
        built = selected.view.state.built
        if built is None:
            unbuilt = yield from self._unbuilt_behind(selected)
            return unbuilt
        checkout = self.repo.checkout
        match checkout.tree(mounted=()):
            case InvalidPath():
                return False
            case tree:
                status = yield from checkout.reads.status()
                tracked = yield from checkout.reads.digests(tree, status=status)
        behind = index_behind(built, files=tracked) is not None or (
            yield from self._dependencies_behind(tracked, selected=selected)
        )
        return behind

    @do
    def needing(
        self,
        selected: _PreparedIndex,
        *,
        trigger: IndexTrigger = IndexTrigger.AUTOMATIC,
    ) -> Steps[bool, InstallationError]:
        view, chosen = selected.view, selected.plan
        if trigger is IndexTrigger.RETRY_FAILED:
            return isinstance(view.state.last, FailedBuild)
        built = view.state.built
        empty = not chosen.commands and (built is None or bool(built.commands))
        stale = empty or _index_stale(
            self.repo.checkout, built=view.state.last, plan=chosen
        )
        needed = stale or (yield from self._behind(selected))
        return needed


@final
@stateful
class _Location:
    checkout: Checkout
    places: Places
    index: IndexFiles


@do
def _located(
    start: Path,
    *,
    environment: EnvironmentVariables,
    discovery: Discovery,
) -> Steps[_Location | None, OSError]:
    checkout = yield from opening(start, environment=environment)
    if checkout is None:
        return None
    if discovery is Discovery.ROOT:
        here = yield from (start >> resolved_path)
        if checkout.root != here:
            return None
    places = yield from checkout.places(environment.get(DB_ENV))
    index = yield from IndexFiles.beside(
        places.graph,
        override=environment.get(INDEX_ENV),
        cache=dependency_cache(environment),
    )
    return _Location(checkout=checkout, places=places, index=index)


@final
class _Captured:
    def __init__(
        self,
        sourcing: Effect[BuildSources, InstallationError],
    ) -> None:
        self._sourcing: Final = sourcing
        self.taken: BuildSources | None = None

    def _keep(self, taken: BuildSources) -> BuildSources:
        self.taken = taken
        return taken

    def capturing(self) -> Effect[BuildSources, InstallationError]:
        return self._sourcing >> self._keep

    def recheck(self, check: Callable[[BuildSources], None]) -> None:
        report("Rechecking compiler inputs after waiting")
        if self.taken is not None:
            check(self.taken)


@final
@stateful
class _Unviewed:
    selected: _PreparedIndex


type _Unbuilt = InstallationError | OSError | Malformed


def _building(
    indexes: _Indexes,
    root: Path,
    *,
    selected: _PreparedIndex,
    policy: IndexPolicy,
) -> Effect[IndexView | None, _Unbuilt]:
    sourcing = indexes.needs.sourcing(selected.reads)
    if indexes.recheck is None:
        capture, resumed = sourcing, None
    else:
        sources = _Captured(sourcing)
        capture = sources.capturing()
        resumed = partial(sources.recheck, indexes.recheck)
    match indexes.repo.indexer:
        case ProcessIndexer() as process:
            indexer = amend(
                process,
                to(
                    ProcessIndexer,
                    policy=policy,
                    directories=indexes.directories,
                    resumed=resumed,
                ),
            )
        case other:
            indexer = other
    request = BuildRequest(root=root, plan=selected.plan, indexer=indexer)
    return indexes.repo.index.building(request, sourcing=capture)


@do
def _locked_rebuild(
    indexes: _Indexes,
    initial: _PreparedIndex,
    *,
    policy: IndexPolicy,
) -> Steps[_PreparedIndex | EnvironmentFailed | _Unviewed, _Unbuilt]:
    check_request()
    needs = indexes.needs
    if (yield from initial.view.superseding()):
        selected = yield from needs.selecting(initial.check)
        if not (yield from needs.needing(selected)):
            return selected
    else:
        selected = initial
    match (yield from indexes.repo.tree.preparing(policy)):
        case EnvironmentFailed() as failure:
            return failure
        case synced:
            updated = yield from _building(
                indexes, synced.root, selected=selected, policy=policy
            )
    if updated is None:
        return _Unviewed(selected=selected)
    return amend(
        selected,
        to(_PreparedIndex, view=updated, check=DependencyCheck.BEFORE_BUILD),
    )


@do
def _rebuilding(
    indexes: _Indexes,
    initial: _PreparedIndex,
    *,
    policy: IndexPolicy,
) -> Steps[_PreparedIndex | EnvironmentFailed, _Unbuilt]:
    report("Preparing the tracked worktree for compiler indexing")
    work = _locked_rebuild(indexes, initial, policy=policy)
    match (yield from indexes.repo.tree.admitted(work, policy=policy)):
        case _Unviewed(selected=selected):
            view = yield from indexes.repo.index.viewing()
            return amend(
                selected,
                to(
                    _PreparedIndex,
                    view=view,
                    check=DependencyCheck.BEFORE_BUILD,
                ),
            )
        case done:
            return done


def _installed[T, E](
    work: Effect[T, E | InstallationError],
) -> Effect[T | EnvironmentFailed, E]:
    return work.on(InstallationError) | Ok(INVALID_INSTALLATION)


@final
@stateful
class _Delegated:
    selected: _PreparedIndex
    worker: PrepareGraph


@do
def _ensuring(
    indexes: _Indexes,
    trigger: IndexTrigger,
    *,
    policy: IndexPolicy,
) -> Steps[
    _PreparedIndex | EnvironmentFailed | IndexPending | _Delegated, _Unbuilt
]:
    report("Checking the worktree's compiler index")
    claiming = indexes.worker if policy is IndexPolicy.CLAIM else None
    preparing = indexes.needs.preparing(
        trigger, policy=policy, claiming=claiming
    )
    match (yield from preparing):
        case IndexPending() as pending:
            return pending
        case checked:
            selected = checked.selected
    match checked.needed:
        case InstallationError():
            return INVALID_INSTALLATION
        case True:
            pass
        case _:
            return checked.ready(policy)
    if (
        claiming is not None
        and indexes.repo.indexers == Detect()
        and selected.plan.commands
    ):
        return _Delegated(selected=selected, worker=claiming)
    built = yield from _rebuilding(indexes, selected, policy=policy)
    return built


@do
def _reopening(
    indexes: _Indexes,
    answer: PreparedGraph,
    *,
    plan: IndexPlan,
) -> Steps[_PreparedIndex | IndexFailure, InstallationError]:
    needs = indexes.needs
    current = yield from needs.selecting(DependencyCheck.BEFORE_BUILD)
    state = current.view.state
    if state.failure is not None:
        return state.failure
    if state.built is None or state.stamp != answer.stamp:
        return IndexFailure(stage=IndexStage.PUBLICATION)
    if (
        current.plan != plan
        or (yield from needs.needing(current))
        or (yield from current.view.superseding())
    ):
        return IndexFailure(stage=IndexStage.INPUTS)
    return current


@do
def _source_claim(
    indexes: _Indexes,
    failure: IndexFailure,
) -> Steps[_PreparedIndex | IndexFailure, OSError]:
    current = yield from indexes.needs.selecting(DependencyCheck.BEFORE_BUILD)
    state = current.view.state
    if (
        state.stamp != NO_INDEX
        or state.built is not None
        or state.failure != failure
    ):
        return failure
    match state.last:
        case FailedBuild(commands=commands) if (
            commands == current.plan.commands
            and state.failed_inputs is not None
        ):
            pass
        case _:
            return failure
    status = yield from indexes.repo.index.reading_status()
    if (
        status.last_generation is not None
        or status.activity is not None
        or status.last_error != str(failure)
    ):
        return failure
    if not current.plan.commands or (yield from current.view.superseding()):
        return failure
    warning = (
        f"Source-only claim. {failure}. Name matching can miss aliases or flag "
        "unrelated symbols. Declare any missing reads explicitly. After fixing "
        "the compiler, run retry_index."
    )
    return amend(current, to(_PreparedIndex, warning=warning))


@do
def _attempt_problem(
    indexes: _Indexes,
    prepared: _PreparedIndex,
) -> Steps[IndexFailure | None, InstallationError | OSError]:
    needs = indexes.needs
    current = yield from needs.selecting(DependencyCheck.BEFORE_BUILD)
    if (
        (yield from prepared.superseding())
        or current.plan != prepared.plan
        or current.view.state != prepared.view.state
    ):
        return IndexFailure(stage=IndexStage.INPUTS)
    if prepared.pending is None and (
        (yield from needs.needing(current))
        or (yield from current.view.superseding())
    ):
        return IndexFailure(stage=IndexStage.INPUTS)
    return None


@do
def _key_inputs(
    indexes: _Indexes,
    *,
    policy: IndexPolicy,
    check: DependencyCheck,
    indexing: Callable[[], AbstractContextManager[None]],
) -> Steps[_KeyInputs, OSError | Malformed]:
    with indexing():
        checked = yield from indexes.needs.checking(check, policy=policy)
        initial = checked.selected
        match checked.needed:
            case InstallationError():
                built = INVALID_INSTALLATION
            case True:
                rebuilding = _rebuilding(indexes, initial, policy=policy)
                built = yield from _installed(rebuilding)
            case _:
                built = checked.ready(policy)
    match built:
        case EnvironmentFailed() as failure:
            return _KeyInputs(
                reads=initial.reads,
                plan=initial.plan,
                index=failure,
                check=check,
            )
        case selected:
            _ = yield from _refreshed_now(
                indexes.repo,
                view=selected.view,
                collection=selected.reads.collection,
            )
            return _KeyInputs(
                reads=selected.reads,
                plan=selected.plan,
                index=selected.view.state,
                check=selected.check,
            )


@final
@stateful
class _Indexes:
    repo: _Repository
    directories: DirectoryReads | None = None
    worker: PrepareGraph | None = None
    claim_policy: ClaimPolicy = ClaimPolicy.REQUIRE_INDEX
    recheck: Callable[[BuildSources], None] | None = None

    @property
    def needs(self) -> _IndexNeeds:
        return _IndexNeeds(
            repo=self.repo,
            directories=self.directories,
            policy=self.claim_policy,
        )

    def dependencies(self, reads: ConfigReads) -> OrderedSequence[Dependency]:
        return raised(self.needs.depending(reads) > run)

    def _prepared(
        self,
        trigger: IndexTrigger,
        *,
        policy: IndexPolicy,
    ) -> _PreparedIndex | EnvironmentFailed | IndexFailure | IndexPending:
        ensuring = _ensuring(self, trigger, policy=policy)
        match raised(followed(_installed(ensuring)) > run):
            case _Delegated(selected=selected, worker=worker):
                return _prepare_claim(
                    self, worker, selected=selected, trigger=trigger
                )
            case prepared:
                return prepared

    def for_claim(self) -> _PreparedIndex | EnvironmentFailed | IndexProblem:
        match self._prepared(IndexTrigger.AUTOMATIC, policy=IndexPolicy.CLAIM):
            case _PreparedIndex() as selected:
                missing = selected.unavailable()
                if missing is None:
                    return selected
                problem = missing
            case failure:
                problem = failure
        match problem:
            case IndexFailure(
                stage=IndexStage.PREPARATION
                | IndexStage.COMMAND
                | IndexStage.OUTPUT
                | IndexStage.COLUMNS
            ) if self.claim_policy is not ClaimPolicy.REQUIRE_INDEX:
                return raised(_source_claim(self, problem) > run)
            case IndexPending() if (
                self.claim_policy is ClaimPolicy.WARN_ON_RUST_GAPS
            ):
                return raised(_pending_claim(self, problem) > run)
            case _:
                return problem

    def changed_attempt(
        self,
        prepared: _PreparedIndex,
        *,
        sources: _Sources,
        scope: EditScope,
    ) -> IndexFailure | EnvironmentFailed | GraphChanged | None:
        collection = _fixtures(sources.reads.collection)
        if sources.graph.root.index != NO_INDEX or sources.changed(
            scope, collection=collection
        ):
            return GraphChanged()
        comparing = _installed(_attempt_problem(self, prepared))
        problem = raised(comparing > run)
        if problem is not None or prepared.pending is None:
            return problem
        return _recheck_sources(prepared, sources=sources, scope=scope)

    def result(
        self,
        trigger: IndexTrigger,
        *,
        policy: IndexPolicy,
    ) -> IndexResult:
        match self._prepared(trigger, policy=policy):
            case (
                EnvironmentFailed() | IndexFailure() | IndexPending()
            ) as failure:
                return failure
            case prepared:
                return prepared.unavailable() or prepared.plan

    def key_inputs(
        self,
        *,
        policy: IndexPolicy,
        check: DependencyCheck,
        indexing: Callable[[], AbstractContextManager[None]],
    ) -> _KeyInputs:
        work = _key_inputs(self, policy=policy, check=check, indexing=indexing)
        return raised(followed(work) > run)


@catching(_SupersededClaimError)
def _resolve_claim(
    repo: _Repository,
    agent: Identity,
    *,
    request: ClaimRequest,
    prepared: _PreparedIndex,
) -> ClaimResult:
    workspace = _Workspace(repo=repo)
    with workspace.editing(prepared.view, claim=prepared) as (sources, status):
        return _Edits(repo=repo).claim(
            agent,
            request=request,
            prepared=prepared,
            sources=sources,
            status=status,
        )


class _Repository(ABC):
    checkout: Worktree
    holds: Holds
    graph: SymbolGraph
    notes: Notes
    outcomes: OutcomeStore
    index: Index
    indexer: Indexer
    tree: Tree
    indexers: Indexing
    collection_error: Miscollected | None
    inventory_path: Path | None

    @property
    def _workspace(self) -> _Workspace:
        return _Workspace(repo=self)

    @property
    def _edits(self) -> _Edits:
        return _Edits(repo=self)

    @property
    @abstractmethod
    def _indexes(self) -> _Indexes: ...

    def build_index(
        self,
        *,
        policy: IndexPolicy = IndexPolicy.BUILD_IF_NEEDED,
    ) -> IndexResult:
        return self._indexes.result(IndexTrigger.AUTOMATIC, policy=policy)

    def retry_index(self) -> IndexResult:
        return self._indexes.result(
            IndexTrigger.RETRY_FAILED, policy=IndexPolicy.CLAIM
        )

    def refresh(self) -> Refresh:
        return raised(_refresh(self) > run)

    def claim(self, agent: Identity, *, request: ClaimRequest) -> ClaimResult:
        for _ in range(2):
            match self._indexes.for_claim():
                case _PreparedIndex() as prepared:
                    if prepared.warning:
                        report(prepared.warning)
                case IndexPending() as pending:
                    return amend(
                        _NOTHING,
                        to(ClaimResult, pending=pending, error=str(pending)),
                    )
                case failure:
                    return amend(_NOTHING, to(ClaimResult, error=str(failure)))
            report("Resolving the claim against the current graph and holds")
            match _resolve_claim(
                self, agent, request=request, prepared=prepared
            ):
                case Err():
                    report("The compiler index changed. Checking the new index")
                case result:
                    return result.value
        return amend(_NOTHING, to(ClaimResult, error=str(GraphChanged())))

    def renew(self, agent: AgentName) -> int:
        return self.holds.renew(agent, renewable=renewable)

    def release(
        self,
        agent: AgentName,
        *,
        symbols: Iterable[SymbolId] = (),
    ) -> int:
        selected = FrozenOrderedSet.of(symbols)
        if not selected:
            return self.holds.release(agent, revise=dropped)
        match self._workspace.snapshot():
            case InvalidPath() | EnvironmentFailed():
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

    def who_owns(self, owned: Owned) -> WorkspaceRead[OrderedSequence[Held]]:
        match self._workspace.snapshot():
            case Snapshot() as snapshot:
                return touching(
                    owned, live=self.holds.active(), snapshot=snapshot
                )
            case problem:
                return problem

    def notices(self, agent: AgentName) -> FrozenList[Notice]:
        workspace = self._workspace
        holder = AgentAt(
            agent=agent, worktree=workspace.worktree(), head=workspace.base()
        )
        mine = self.held(agent)
        if any(map(holder.behind, mine)):
            match workspace.snapshot():
                case Snapshot() as snapshot if workspace.base() == holder.head:
                    _ = self.holds.drift(
                        partial(holder.since_base, snapshot=snapshot)
                    )
                case _:
                    pass
        return self.holds.notices(agent)

    def dependents(
        self,
        symbol: SymbolId,
        *,
        kinds: Iterable[EdgeKind] | None = None,
    ) -> FrozenList[Edge]:
        return FrozenList.of(
            self._workspace.current().edges_to(symbol, kinds=kinds)
        )

    def dependencies(
        self,
        symbol: SymbolId,
        *,
        kinds: Iterable[EdgeKind] | None = None,
    ) -> FrozenList[Edge]:
        return FrozenList.of(
            self._workspace.current().edges_from(symbol, kinds=kinds)
        )


@final
@stateful
class _ClaimGraph:
    repo: Librarian
    trigger: IndexTrigger = IndexTrigger.AUTOMATIC

    def _claim_workspace(
        self,
        status: WorktreeStatus,
        *,
        view: IndexView,
    ) -> _Workspace:
        match (
            self.repo.graph,
            _claim_sources(self.repo, status=status),
        ):
            case GraphStore() as graph, ClaimSources() as shared if (
                not view.state.dependencies
            ):
                pass
            case _:
                return _Workspace(repo=self.repo)
        match view.state.built:
            case (
                IndexMeta(
                    commit=str() as commit, revision=IndexRevision() as revision
                ) as built
            ):
                pass
            case _:
                return _Workspace(repo=self.repo)
        if (
            commit != shared.commit
            or any(
                status.unchanged.get(str(ref.path)) != ref.hash
                for ref in built.files
            )
            or any(
                status.unchanged.get(path) != digest
                for path, digest in revision.settings.items()
            )
        ):
            return _Workspace(repo=self.repo)
        path = shared.path.with_name("claim-resolution.zst")
        cached = amend(graph, to(GraphStore, claim_cache=path))
        return _Workspace(repo=amend(self.repo, to(Librarian, graph=cached)))

    def _repository(self, index: IndexFiles) -> Librarian:
        match self.repo.indexer:
            case ProcessIndexer() if (
                self.repo.indexers == Detect()
                and not index.store.catalog().recent
            ):
                cache = _claim_sources(
                    self.repo, status=self.repo.checkout.status()
                )
            case _:
                return self.repo
        if cache is None:
            return self.repo
        return amend(
            self.repo,
            to(
                Librarian,
                index=amend(index, to(IndexFiles, claim_sources=cache)),
            ),
        )

    def prepare(self) -> Preparation:
        match self.repo.index:
            case IndexFiles() as index:
                with index.store.monitor.recording():
                    return self._prepare_current(index)
            case _:
                return self.build()

    def _prepare_current(self, index: IndexFiles) -> Preparation:
        match self._attempt(index):
            case Err():
                report("Refreshing compiler inputs changed while queued")
            case initial:
                return initial.value
        match self._attempt(index):
            case Err():
                return IndexFailure(stage=IndexStage.INPUTS)
            case current:
                return current.value

    @catching(_SupersededClaimError)
    def _attempt(self, index: IndexFiles) -> Preparation:
        return amend(
            self, to(_ClaimGraph, repo=self._repository(index))
        ).build()

    def _recheck(self, taken: BuildSources) -> None:
        checkout = self.repo.checkout
        if (
            taken.commit != checkout.head_commit()
            or taken.tracked != FrozenOrderedSet.of(checkout.tracked_files())
        ):
            raise _SupersededClaimError
        paths = (
            name
            for name in taken.tracked
            if indexed(name) or index_setting(name)
        )
        if checkout.contents(paths) != (taken.sources | taken.settings):
            raise _SupersededClaimError

    @do
    def _remember(
        self,
        workspace: _Workspace,
        *,
        view: IndexView,
    ) -> Steps[None, Never]:
        match workspace.repo.graph, self.repo.index:
            case GraphStore(claim_cache=Path()), IndexFiles(
                claim_sources=ClaimSources() as cache
            ) as index if view.working:
                parser = parser_digested()
                current = yield from index.store.analyses.current(parser=parser)
            case _:
                return
        if (
            current is None
            or current.entry.generation != view.state.stamp
            or current.dependencies
        ):
            return
        saving = blocking.call(partial(cache.save, current.stored))
        _ = yield from saving.merged()

    @do
    def _built(
        self,
    ) -> Steps[_PreparedIndex | EnvironmentFailed, _Unbuilt]:
        indexes = _Indexes(repo=self.repo, recheck=self._recheck)
        needs = indexes.needs
        selected = yield from needs.selecting(DependencyCheck.BEFORE_BUILD)
        if not (yield from needs.needing(selected, trigger=self.trigger)):
            return selected
        built = yield from _rebuilding(
            indexes, selected, policy=IndexPolicy.CLAIM
        )
        return built

    @do
    def _building(self) -> Steps[Preparation, OSError | Malformed]:
        match (yield from _installed(self._built())):
            case EnvironmentFailed() as failure:
                return failure
            case prepared:
                view = prepared.view
        if view.state.failure is not None:
            return view.state.failure
        if view.state.built is None or (yield from view.superseding()):
            return IndexFailure(stage=IndexStage.PUBLICATION)
        report("Preparing the compiler graph for the claim")
        status = yield from self.repo.checkout.reads.status()
        workspace = self._claim_workspace(status, view=view)
        _ = yield from _refreshing(
            workspace.repo,
            status,
            view=view,
            collection=prepared.reads.collection,
            claim=None,
        )
        if (yield from view.superseding()):
            return IndexFailure(stage=IndexStage.INPUTS)
        yield from self._remember(workspace, view=view)
        return PreparedGraph(stamp=view.state.stamp)

    def build(self) -> Preparation:
        return raised(followed(self._building()) > run)


@final
@stateful
class Librarian(_Repository):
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
    claim_worker: PrepareGraph | None = None
    claim_policy: ClaimPolicy = ClaimPolicy.REQUIRE_INDEX

    @classmethod
    def at(
        cls,
        start: Path,
        *,
        environment: EnvironmentVariables,
        discovery: Discovery = Discovery.ENCLOSING,
    ) -> Librarian | None:
        locating = _located(start, environment=environment, discovery=discovery)
        found = raised(locating > run)
        if found is None:
            return None
        checkout, places = found.checkout, found.places
        path = places.graph
        tree = tree_under(checkout.repository, git_dir=places.git_dir)
        holds = HoldStore(path=places.holds)
        indexer = ProcessIndexer.beside(
            path,
            installs=indexer_cache(environment),
            venv=tree.venv,
            search=environment.get("PATH") or "",
            claim_lock=holds.path.with_name(
                f"{holds.path.name}.rust-analyzer.lock"
            ),
        )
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
            holds=holds,
            graph=GraphStore.open(path),
            notes=RecordingNotes(repository=checkout.repository),
            outcomes=outcomes_at(checkout.repository, environment=environment),
            index=found.index,
            indexer=indexer,
            tree=tree,
        )

    def prepare_claim_graph(
        self,
        trigger: IndexTrigger = IndexTrigger.AUTOMATIC,
    ) -> Preparation:
        return _ClaimGraph(repo=self, trigger=trigger).prepare()

    def index_status(self) -> Effect[IndexStatus, OSError]:
        return self.index.reading_status() >> worker_status(
            worker=self.claim_worker
        )

    def symbols(self, path_text: str) -> FrozenList[Symbol]:
        match parse_path(path_text), self.checkout.read(path_text):
            case RepoPath() as found, bytes() as data:
                return FrozenList.of(extract(found, source=data).values())
            case _:
                return FrozenList()

    def diff(
        self,
        path_text: str,
        *,
        revision: str = "HEAD",
    ) -> FrozenList[Change]:
        return _diff(
            path_text,
            old=self.checkout.read_revision(path_text, revision=revision),
            new=self.checkout.read(path_text),
        )

    def impact(
        self,
        symbols: Iterable[SymbolId],
        *,
        depth: int | None = None,
        inventory: str = DEFAULT_INVENTORY,
    ) -> Impact:
        graph = self._workspace.current()
        stored = graph.stored_symbols()
        observed = saved_inventory(self, stored, name=inventory)
        return affected(
            symbols,
            users=graph.edges_to,
            depth=depth,
            candidates=self._workspace.test_candidates(
                stored, inventory=observed
            ),
            inventory=observed,
        )

    def projected(
        self,
        *,
        directories: DirectoryReads | None,
    ) -> Snapshot | KeyingRefused | None:
        reads = self._workspace.config_reads()
        inputs = _CheckoutInputs(
            repo=self, tracked=reads.tracked, directories=directories
        )
        return _validated(inputs.projected(reads))

    @contextmanager
    def verification(
        self,
        *,
        policy: IndexPolicy = IndexPolicy.EXISTING,
        check: DependencyCheck = DependencyCheck.BEFORE_BUILD,
        indexing: Callable[[], AbstractContextManager[None]] = nullcontext,
        directories: DirectoryReads | None = None,
    ) -> Generator[KeyView]:
        inputs = _Indexes(repo=self, directories=directories).key_inputs(
            policy=policy, check=check, indexing=indexing
        )
        match inputs.index:
            case EnvironmentFailed() as failure:

                def unavailable(_since: Since | None) -> EnvironmentFailed:
                    return failure

                yield KeyView(
                    synced=self.graph.synced(),
                    plan=inputs.plan,
                    check=inputs.check,
                    snapshot=unavailable,
                )
                return
            case state:
                pass
        prepared = _Verification(
            plan=inputs.plan, collection=inputs.reads.collection
        )
        with self._workspace.sources(state, reads=inputs.reads) as sources:
            yield KeyView(
                synced=sources.graph.root,
                plan=prepared.plan,
                check=inputs.check,
                snapshot=_Capture(
                    repo=self,
                    sources=sources,
                    prepared=prepared,
                    directories=directories,
                ),
            )

    def keys(self, *, since: Since | None = None) -> Snapshot | KeyingRefused:
        return raised(reading_keys(self, since=since) > run)

    def check_write(self, request: WriteRequest) -> Decision | None:
        mounted = InstalledFiles(self.index.mounted_dependencies())
        target = request.target
        match mounted.mounted(target), self.checkout.relative(target):
            case str() as path, _:
                return self._edits.check_edit(
                    request,
                    path_text=path,
                    current=mounted.contents((path,)).get(path),
                )
            case None, str() as path:
                return self._edits.check_edit(
                    request, path_text=path, current=self.checkout.read(path)
                )
            case _:
                return None

    def gate(self, committer: Identity, *, notify: Notification) -> Decision:
        worktree = self._workspace.worktree()
        author = Author(
            agent=name_of(committer),
            owner=owner_of(committer, worktree=worktree),
            worktree=worktree,
            base=self._workspace.base(),
        )
        proposals = FrozenList.of(self._edits.staged())
        change = combined(proposals)
        return self._edits.gate(author, change=change, notify=notify)

    def codemap(
        self,
        base: str | None = None,
        *,
        inventory: str = DEFAULT_INVENTORY,
        measures: Measures | None = None,
    ) -> CodeMap | NoMergeBase:
        match self._workspace.changes_since(base):
            case NoMergeBase() as unrelated:
                return unrelated
            case compared:
                _ = self.refresh()
                stored = self.graph.stored_symbols()
                observed = saved_inventory(self, stored, name=inventory)
                candidates = self._workspace.test_candidates(
                    stored, inventory=observed
                )
                impact = affected(
                    (change.symbol_id for change in compared.changes),
                    users=self.graph.edges_to,
                    candidates=candidates,
                    inventory=observed,
                )
                symbols = code_symbols(stored)
                codemap = CodeMap(
                    base=base,
                    symbols=symbols,
                    changes=compared.changes,
                    impact=impact,
                    unmapped=compared.unmapped,
                    test_units=observed.units,
                    candidates=candidates,
                    changed_files=compared.paths,
                    counts=self._workspace.counts(symbols, measures=measures),
                )
                return self._workspace.map_relationships(codemap)

    @property
    @override
    def _indexes(self) -> _Indexes:
        return _Indexes(
            repo=self, worker=self.claim_worker, claim_policy=self.claim_policy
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
        uses = chain.from_iterable(map(users, walk.frontier))
        return step(
            walk,
            users=(edge.src for edge in uses),
            depth=depth,
        )

    initial = start_walk(FrozenList.of(symbols), depth=depth)
    walks = accumulate(repeat(None), advance, initial=initial)
    result = next(walk for walk in walks if not walk.frontier)
    return Impact(
        reach=result.reached,
        tests=FrozenOrderedDict.of_pairs(
            (test, cases)
            for test, cases in inventory.units.items()
            if test in result.seen
        ),
        candidates=FrozenList.of(sorted(result.seen & candidates)),
        collection=inventory.report,
    )


def collection_snapshot(
    checkout: Worktree,
    *,
    expected: Snapshot | None = None,
) -> Digest | None:
    status = checkout.status()
    paths = parse_paths(checkout.tracked_files(status=status))
    match paths:
        case InvalidPath():
            return None
        case _:
            pass
    tree = file_tree(
        FrozenList.of(
            path
            for path in paths
            if str(path) not in status.untracked
            or not (is_bytecode(path) or PYTEST_CACHE in path.parts)
        )
    )
    noticed = amend(
        status, to(WorktreeStatus, tracked=status.tracked | status.untracked)
    )
    digests = FrozenOrderedDict.of(checkout.digests(tree, status=noticed))
    if (expected is not None and digests != expected.project_files) or not (
        tree_id := tree_ids(digests).get(ROOT)
    ):
        return None
    head = checkout.head_commit()
    root_chunks = source_chunks("root", data=str(checkout.root).encode())
    tree_chunks = source_chunks("tree", data=tree_id.encode())
    combined_source_chunks = chain(
        root_chunks,
        source_chunks("head", data=head.encode() if head is not None else None),
        tree_chunks,
    )
    return chunks_digest(combined_source_chunks)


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
        else amend(inventory, to(RunnerInventory, snapshot=STALE_SNAPSHOT))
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
    results = Results(repository=checkout.repository, environment=environment)
    match operation:
        case int():
            return results.retire(number=operation)
        case _:
            pass
    return results.publish(operation)


def sync_notes(
    start: Path,
    *,
    remote: str,
    environment: ProcessEnvironment,
    prune_before: int | None = None,
) -> Synced | Refused | None:
    checkout = Checkout.at(start, environment=environment)
    if checkout is None:
        return None
    results = Results(
        repository=checkout.repository, remote=remote, environment=environment
    )
    if prune_before is not None:
        return results.prune_runs(before=prune_before)
    return results.sync()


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


def local_claim_policy(
    repo: Librarian,
    *,
    environment: EnvironmentVariables,
    pending: str | None,
) -> ClaimPolicy:
    if not pending or environment.get(DB_ENV) or environment.get(INDEX_ENV):
        return ClaimPolicy.WARN_ON_FIRST_FAILURE
    match repo.checkout:
        case Checkout() as checkout if checkout.shared_dir() == Path(pending):
            return ClaimPolicy.WARN_ON_RUST_GAPS
        case _:
            return ClaimPolicy.WARN_ON_FIRST_FAILURE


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


def _planning(
    indexers: Indexing,
    *,
    reads: ConfigReads,
) -> OrderedSet[RepoPath]:
    match indexers:
        case Disabled() | Commands():
            return reads.collecting()
        case _:
            return reads.collecting() | DETECTION_SETTINGS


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
) -> bool:
    changed = checkout.changed_since(
        built.commit if built is not None else None
    )
    return stale(
        built,
        source=IndexSource(
            commands=plan.commands,
            changed=FrozenList.of(changed) if changed is not None else None,
        ),
    )


def _sources(
    checkout: Worktree,
    *,
    codes: Iterable[Code],
) -> Iterator[tuple[str, RepoPath]]:
    tracked_files = checkout.tracked_files(status=checkout.status())
    input_graphed = graphed(tracked_files)
    tracked = FrozenOrderedSet.of(input_graphed)
    for filename in FrozenOrderedSet.of(code.co_filename for code in codes):
        relative = checkout.relative(Path(filename))
        if relative is not None and relative in tracked:
            match parse_path(relative):
                case RepoPath() as path:
                    yield filename, path
                case _:
                    pass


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
    tracked_files = checkout.tracked_files(status=checkout.status())
    tracked = FrozenOrderedSet.of(tracked_files)
    for filename in FrozenOrderedSet.of(opened):
        if path := _datum(checkout, tracked=tracked, filename=filename):
            yield filename, path


def _ran(
    codes: Iterable[Code],
    *,
    found: Recorded,
) -> FrozenOrderedSet[SymbolId]:
    input_ran_by = ran_by(
        found.started, starts=_starts(codes, sources=found.sources)
    )
    return FrozenOrderedSet.of(input_ran_by)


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
            opened = FrozenOrderedSet.of(_data_opened(run.opened, found=found))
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
            opened = FrozenOrderedSet.of(
                _data_opened(module.opened, found=found)
            )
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
            return FrozenList(unknown)
        case module:
            pass
    cases = FrozenList.of(
        _case(run, path=path, found=found)
        for run in runs.cases
        if run.path == test
    )
    return FrozenList(
        Recording(
            test=path,
            content=content,
            commit=found.commit,
            module=module,
            cases=FrozenList.of(
                each for each in cases if isinstance(each, CaseRecording)
            ),
        ),
        *(each for each in cases if not isinstance(each, CaseRecording)),
    )


def recorded(librarian: Librarian, *, runs: SessionRuns) -> RunRecordings:
    match librarian.checkout.head_commit():
        case None:
            return RunRecordings(
                recordings=FrozenList(), unrecorded=FrozenList()
            )
        case head:
            commit = Commit(head)
    checkout = librarian.checkout
    codes = FrozenList(
        *(code for each in runs.modules for code in each.codes),
        *(code for each in runs.cases for code in each.codes),
    )
    sources = FrozenOrderedDict.of_pairs(_sources(checkout, codes=codes))
    tests = FrozenOrderedSet.of(each.path for each in runs.cases)
    symbols = FrozenList.of(
        symbol
        for path in FrozenOrderedSet.of(sources.values())
        for symbol in librarian.symbols(str(path))
    )
    held = declared(symbols)
    input_data = _data(
        checkout,
        opened=chain(
            (path for each in runs.modules for path in each.opened),
            (path for each in runs.cases for path in each.opened),
        ),
    )
    data = FrozenOrderedDict.of_pairs(input_data)
    found = Recorded(
        commit=commit,
        started=started(held, starts=_starts(codes, sources=sources)),
        symbols=FrozenOrderedDict.of_pairs(
            (symbol.id, symbol) for symbol in symbols
        ),
        sources=sources,
        data=data,
    )
    results = FrozenList.of(
        each
        for test in tests
        for each in _recording(librarian, test=test, runs=runs, found=found)
    )
    return RunRecordings(
        recordings=FrozenList.of(
            each for each in results if isinstance(each, Recording)
        ),
        unrecorded=FrozenList.of(
            each for each in results if not isinstance(each, Recording)
        ),
    )


def share_run(librarian: Librarian, *, run: str) -> None:
    share(librarian.graph.shared_of(run), notes=librarian.notes)


def record_run(
    librarian: Librarian,
    *,
    run: str,
    recordings: Iterable[Recording],
) -> None:
    librarian.graph.record(run, recordings=recordings)
    share_run(librarian, run=run)


@do
def reading_keys(
    librarian: Librarian,
    *,
    since: Since | None = None,
) -> Steps[Snapshot | KeyingRefused, OSError | Malformed]:
    reads = ConfigReads(
        librarian.checkout.contents,
        tracked=librarian.checkout.tracked_files(),
    )
    planning = _planning(librarian.indexers, reads=reads)
    _ = yield from _tracked_loaded(planning, repo=librarian, reads=reads)
    prepared = _Verification(
        plan=_index_plan(librarian.indexers, reads=reads),
        collection=reads.collection,
    )
    view = yield from librarian.index.viewing()
    with librarian.graph.pinned() as graph:
        sources = _Sources(
            index=view.state,
            graph=graph,
            checkout=librarian.checkout,
            reads=reads,
        )
        found = yield from _snapshot(
            librarian, since, sources=sources, prepared=prepared
        )
    return found
