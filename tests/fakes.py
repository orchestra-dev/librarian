from contextlib import AbstractContextManager, nullcontext
from dataclasses import field, replace
from enum import Enum
from hashlib import sha256
from itertools import chain
from pathlib import Path, PurePosixPath
from typing import Final, final, override
lazy from collections.abc import Callable, Iterable, Iterator
lazy from pathlib import PurePath

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.record import record, stateful
lazy from std.collections import OrderedSet

from librarian.core.affects import RecordedTest
from librarian.core.check import Decision, DecisionStatus
from librarian.core.claims import (
    DEFAULT_MAX_PER_AGENT,
    DEFAULT_TTL,
    ClaimResult,
    Held,
    Terms,
    UnknownSymbol,
)
from librarian.core.codemap import CodeMap, NoMergeBase
from librarian.core.collection import (
    DEFAULT_DISCOVERY,
    PytestDiscovery,
    fixture_config,
)
from librarian.core.digests import Digest, FileDigest, Mode, blob_id
from librarian.core.fixtures import fixture_edges, plugin_imports
from librarian.core.graph import Impact, import_rows
from librarian.core.hermetic import EnvironmentFailed
from librarian.core.holds import HoldId
from librarian.core.imports import Anchor
from librarian.core.indexers import Commands, Disabled, IndexPlan
from librarian.core.languages import parser_for
from librarian.core.lockfiles import Environment
from librarian.core.notices import Notice
from librarian.core.outcomes import OutcomeValues, agreed
from librarian.core.resync import ChangedRows, Mentions, Synced, SyncedFilePath
from librarian.core.selection import Graph, ImportRows
from librarian.core.symbols import SymbolId
from librarian.core.sync import (
    FileStat,
    SyncReport,
    WorktreeStatus,
    parsed,
    to_read,
)
from librarian.core.tree import (
    Fault,
    File,
    InvalidPath,
    InvalidSegment,
    RepoPath,
    file_tree,
    mounted_tree,
    parse_path,
)
from librarian.shell.application import IndexPolicy, KeyView, Notification
from librarian.shell.index_inputs import resolved_contents
from librarian.shell.infrastructure.index import (
    NO_ENVIRONMENT,
    IndexView,
    PythonEnvironment,
)
from librarian.shell.infrastructure.trees import TreeSync
lazy from librarian.core.agents import Identity
lazy from librarian.core.claims import ClaimPlan, EditSources, Owned, Target
lazy from librarian.core.dependencies import (
    Dependency,
    IndexedDependencies,
    Installed,
)
lazy from librarian.core.diff import Change
lazy from librarian.core.edges import Edge, EdgeKind
lazy from librarian.core.hermetic import (
    PytestProfile,
    PytestResult,
    TreeRun,
    Unrunnable,
)
lazy from librarian.core.holds import AgentName, Commit, WorktreeRoot
lazy from librarian.core.imports import ImportedPath
lazy from librarian.core.indexers import Build, BuildSources, FailedBuild
lazy from librarian.core.keys import Interpreter, Key, Snapshot
lazy from librarian.core.notices import Drift
lazy from librarian.core.outcomes import Noted, Observed
lazy from librarian.core.packages import PackageGraph
lazy from librarian.core.recordings import Recording
lazy from librarian.core.resync import Since
lazy from librarian.core.scip import IndexContents, IndexMeta
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.sync import ParsedFile, ReadFile
lazy from librarian.core.tree import FileTree
lazy from librarian.core.writes import WriteRequest
lazy from librarian.shell.index_inputs import IndexInput
lazy from librarian.shell.process_environment import EnvironmentVariables


def configured(steps: Iterable[str]) -> Commands | Disabled:
    commands = FrozenList(steps)
    return Commands(steps=commands) if commands else Disabled()


ALLOWED: Final = Decision(
    status=DecisionStatus.ALLOWED,
    changes=FrozenList(),
    conflicts=FrozenList(),
    message="",
)
NO_IMPACT: Final = Impact(reach=FrozenOrderedDict())
EMPTY_MAP: Final = CodeMap(
    base=None,
    symbols=FrozenList(),
    changes=FrozenList(),
    impact=NO_IMPACT,
)
GRANTED: Final = ClaimResult(
    granted=FrozenList(), conflicts=FrozenList(), error=None
)
NO_PLAN: Final = IndexPlan(
    project="app",
    setup=FrozenList(),
    commands=FrozenList(),
    environment=None,
    tsconfig=None,
)
NOTHING_SYNCED: Final = Synced(index=None, files=FrozenOrderedDict())
HEAD: Final = "HEAD"
INDEX_STAMP: Final = "recorded"
UNTRACKED: Final = InvalidPath(
    text="..", segment=InvalidSegment(text="..", fault=Fault.PARENT)
)


@final
@stateful
class Call:
    method: str
    arguments: FrozenList[object]

    @override
    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Call)
            and self.method == other.method
            and self.arguments == other.arguments
        )

    @override
    def __hash__(self) -> int:
        return hash((self.method, self.arguments))


def call(method: str, *arguments: object) -> Call:
    return Call(method=method, arguments=FrozenList(arguments))


@final
class CallLog:
    __slots__ = ("_calls",)

    def __init__(self) -> None:
        self._calls: FrozenList[Call] = FrozenList()

    @property
    def calls(self) -> FrozenList[Call]:
        return self._calls

    def add(self, method: str, *arguments: object) -> None:
        self._calls = FrozenList((*self._calls, call(method, *arguments)))


def _recorded_tests(
    recordings: OrderedMapping[RepoPath, Recording],
    *,
    symbol_ids: Iterable[SymbolId],
) -> OrderedSequence[RecordedTest]:
    wanted = FrozenOrderedSet(symbol_ids)
    return FrozenList(
        RecordedTest(
            test=each.test,
            content=each.content,
            ran=FrozenOrderedSet(
                ran
                for part in (each.module, *each.cases)
                for ran in part.symbols
                if ran in wanted
            ),
        )
        for each in recordings.values()
    )


@final
@stateful
class FakeRecordings:
    log: CallLog
    found: FrozenOrderedDict[RepoPath, Recording]
    stored: Synced

    def shared_of(self, test: RepoPath, /) -> FrozenList[Recording]:
        self.log.add("recording", test)
        found = self.found.get(test)
        return FrozenList((found,)) if found is not None else FrozenList()

    def recorded_tests(
        self,
        symbol_ids: Iterable[SymbolId],
        /,
    ) -> OrderedSequence[RecordedTest]:
        wanted = FrozenList(symbol_ids)
        self.log.add("recorded_tests", wanted)
        return _recorded_tests(self.found, symbol_ids=wanted)

    def synced(self) -> Synced:
        self.log.add("synced")
        return self.stored


@final
class FakeNotes:
    __slots__ = ("_shared",)

    def __init__(self) -> None:
        self._shared = FrozenList[Recording]()

    @property
    def shared(self) -> FrozenList[Recording]:
        return self._shared

    def put(self, recordings: Iterable[Recording]) -> None:
        self._shared = FrozenList((*self._shared, *recordings))


@final
class FakeOutcomes:
    __slots__ = ("_observed", "_rejected")

    def __init__(self) -> None:
        self._observed = FrozenOrderedDict[Key, FrozenList[Observed]]()
        self._rejected = FrozenOrderedSet[Key]()

    def put(self, observed: OutcomeValues) -> None:
        self._observed |= FrozenOrderedDict(
            (key, FrozenList((*self._observed.get(key, ()), found)))
            for key, found in observed.items()
        )

    def reject_reads(self, keys: Iterable[Key]) -> None:
        self._rejected |= FrozenOrderedSet(keys)

    def rejected_reads(self, keys: Iterable[Key]) -> FrozenOrderedSet[Key]:
        return self._rejected & FrozenOrderedSet(keys)

    def noted(self, keys: Iterable[Key]) -> OrderedMapping[Key, Noted | None]:
        return FrozenOrderedDict(
            (
                key,
                None
                if key in self._rejected
                else agreed(self._observed.get(key, ())),
            )
            for key in keys
        )


TREE_ROOT: Final = PurePosixPath("/trees/tree")
UNSYNCED: Final = EnvironmentFailed(command=FrozenList())


@final
@record
class FakeTree:
    root: PurePosixPath
    tested: FrozenList[Installed] = field(default_factory=FrozenList)
    resolved: Interpreter | None = None
    failed: EnvironmentFailed = UNSYNCED

    def synced(self) -> TreeSync:
        return TreeSync(root=Path(self.root), copied=0, removed=0)

    def indexing(self) -> AbstractContextManager[TreeSync | EnvironmentFailed]:
        return nullcontext(self.synced())

    def run(
        self,
        _snapshot: Snapshot,
        /,
        *,
        profile: PytestProfile,
    ) -> AbstractContextManager[TreeRun | Unrunnable]:
        _ = profile
        return nullcontext(self.failed)

    def pytest(
        self,
        _snapshot: Snapshot,
        arguments: Iterable[str],
        /,
        *,
        profile: PytestProfile,
    ) -> PytestResult | Unrunnable:
        _ = arguments, profile
        return self.failed

    def installed(self) -> FrozenList[Installed]:
        return self.tested

    def interpreter(self) -> Interpreter | None:
        return self.resolved


@final
@stateful
class FakePaths:
    log: CallLog

    def relative(self, path: PurePath) -> str:
        self.log.add("relative", path)
        return path.name


@final
@stateful
class FakeApplication:
    log: CallLog = field(default_factory=CallLog)
    decision: Decision = ALLOWED
    checked: Decision | None = ALLOWED
    codemapped: CodeMap | NoMergeBase = EMPTY_MAP
    targets: (
        FrozenOrderedDict[SymbolId, Target] | UnknownSymbol | InvalidPath
    ) = field(default_factory=FrozenOrderedDict[SymbolId, "Target"])
    claimed: ClaimResult = GRANTED
    count: int = 0
    holds: FrozenList[Held] = field(default_factory=FrozenList[Held])
    posted: FrozenList[Notice] = field(default_factory=FrozenList["Notice"])
    listed: FrozenList[Symbol] = field(default_factory=FrozenList["Symbol"])
    edges: FrozenList[Edge] = field(default_factory=FrozenList["Edge"])
    reached: Impact = NO_IMPACT
    changes: FrozenList[Change] = field(default_factory=FrozenList["Change"])
    plan: IndexPlan = NO_PLAN
    snapshot: Snapshot | InvalidPath = UNTRACKED
    stored: Synced = NOTHING_SYNCED
    recordings: FrozenOrderedDict[RepoPath, Recording] = field(
        default_factory=FrozenOrderedDict["RepoPath", "Recording"]
    )
    notes: FakeNotes = field(default_factory=FakeNotes)
    outcomes: FakeOutcomes = field(default_factory=FakeOutcomes)
    tree: FakeTree = FakeTree(root=TREE_ROOT)

    def _called(self, method: str, *arguments: object) -> None:
        self.log.add(method, *arguments)

    @property
    def graph(self) -> FakeRecordings:
        return FakeRecordings(
            log=self.log, found=self.recordings, stored=self.stored
        )

    def verification(
        self,
        *,
        policy: IndexPolicy = IndexPolicy.EXISTING,
    ) -> AbstractContextManager[KeyView]:
        plan = (
            self.build_index()
            if policy is IndexPolicy.BUILD_IF_NEEDED
            else self.plan
        )
        self._called("refresh")
        return nullcontext(
            KeyView(synced=self.graph.synced(), plan=plan, snapshot=self._keys)
        )

    def _keys(self, since: Since | None) -> Snapshot | InvalidPath:
        self._called("keys", since)
        return self.snapshot

    def build_index(self) -> IndexPlan:
        self._called("build_index")
        return self.plan

    def check_write(self, request: WriteRequest) -> Decision | None:
        self._called("check_write", request)
        return self.checked

    def gate(self, committer: Identity, *, notify: Notification) -> Decision:
        self._called("gate", committer, notify)
        return self.decision

    def codemap(
        self,
        base: str | None,
        *,
        inventory: str,
    ) -> CodeMap | NoMergeBase:
        self._called("codemap", base, inventory)
        return self.codemapped

    @property
    def checkout(self) -> FakePaths:
        return FakePaths(log=self.log)

    def resolve(
        self,
        symbols: Iterable[SymbolId],
    ) -> FrozenOrderedDict[SymbolId, Target] | UnknownSymbol | InvalidPath:
        self._called("resolve", FrozenList(symbols))
        return self.targets

    def claim(self, agent: Identity, *, terms: Terms) -> ClaimResult:
        self._called("claim", agent, terms)
        return self.claimed

    def renew(self, agent: AgentName) -> int:
        self._called("renew", agent)
        return self.count

    def release(self, agent: AgentName, *, symbols: Iterable[SymbolId]) -> int:
        self._called("release", agent, FrozenList(symbols))
        return self.count

    def held(self, agent: AgentName) -> FrozenList[Held]:
        self._called("held", agent)
        return self.holds

    def who_owns(self, owned: Owned) -> FrozenList[Held]:
        self._called("who_owns", owned)
        return self.holds

    def notices(self, agent: AgentName) -> FrozenList[Notice]:
        self._called("notices", agent)
        return self.posted

    def symbols(self, path: str) -> FrozenList[Symbol]:
        self._called("symbols", path)
        return self.listed

    def dependents(
        self,
        symbol: SymbolId,
        *,
        kinds: Iterable[EdgeKind] | None,
    ) -> FrozenList[Edge]:
        self._called("dependents", symbol, kinds)
        return self.edges

    def dependencies(
        self,
        symbol: SymbolId,
        *,
        kinds: Iterable[EdgeKind] | None,
    ) -> FrozenList[Edge]:
        self._called("dependencies", symbol, kinds)
        return self.edges

    def impact(
        self,
        symbols: Iterable[SymbolId],
        *,
        depth: int | None,
        inventory: str,
    ) -> Impact:
        self._called("impact", FrozenList(symbols), depth, inventory)
        return self.reached

    def diff(self, path: str) -> FrozenList[Change]:
        self._called("diff", path)
        return self.changes


@final
@stateful
class FakeOpener:
    application: FakeApplication | None
    log: CallLog = field(default_factory=CallLog)

    @property
    def opened(self) -> FrozenList[Call]:
        return self.log.calls

    def __call__(
        self,
        start: Path,
        *,
        environment: EnvironmentVariables,
    ) -> FakeApplication | None:
        self.log.add("open", start, environment)
        return self.application


@final
@stateful
class FakeWorktrees:
    found: FrozenOrderedDict[Path, FakeApplication] = field(
        default_factory=FrozenOrderedDict["Path", FakeApplication]
    )
    log: CallLog = field(default_factory=CallLog)

    def __call__(self, start: Path) -> FakeApplication | None:
        self.log.add("worktree", start)
        return self.found.get(start)


def _stamp(data: bytes) -> int:
    return int.from_bytes(sha256(data).digest()[:7])


def _digest(data: bytes | None) -> Digest | None:
    return blob_id(data) if data is not None else None


@final
class FakeWorktree:
    __slots__ = (
        "_commits",
        "_files",
        "_staged",
        "after_digests",
        "read_paths",
        "root",
    )

    def __init__(self, root: Path, files: OrderedMapping[str, str]) -> None:
        self.root = root
        encoded = FrozenOrderedDict(
            (path, text.encode()) for path, text in files.items()
        )
        self._files = encoded
        self._staged = encoded
        self._commits = FrozenList((encoded,))
        self.read_paths = FrozenList[str]()
        self.after_digests: Callable[[], None] | None = None

    def write(self, path: str, data: bytes | None) -> None:
        self._files = (
            FrozenOrderedDict((*self._files.items(), (path, data)))
            if data is not None
            else FrozenOrderedDict(
                (name, kept)
                for name, kept in self._files.items()
                if name != path
            )
        )

    def stage(self) -> None:
        self._staged = self._files

    def commit(self) -> None:
        self._commits = FrozenList((*self._commits, self._staged))

    def _revision(self, revision: str) -> FrozenOrderedDict[str, bytes]:
        found, *_ = self._commits[-1 if revision == HEAD else int(revision) :]
        return found

    def relative(self, path: PurePath) -> str | None:
        return (
            path.relative_to(self.root).as_posix()
            if path.is_relative_to(self.root)
            else None
        )

    def read(self, path: str) -> bytes | None:
        self.read_paths = FrozenList((*self.read_paths, path))
        return self._files.get(path)

    def read_revision(self, path: str, *, revision: str = HEAD) -> bytes | None:
        return self._revision(revision).get(path)

    def read_staged(self, path: str) -> bytes | None:
        return self._staged.get(path)

    def staged_paths(self) -> OrderedSequence[str]:
        head = self._revision(HEAD)
        return FrozenList(
            path
            for path, data in self._staged.items()
            if head.get(path) != data
        )

    def status(self) -> WorktreeStatus:
        staged = self._staged
        return WorktreeStatus(
            tracked=FrozenOrderedSet(staged),
            untracked=FrozenOrderedSet(
                path for path in self._files if path not in staged
            ),
            unchanged=FrozenOrderedDict(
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
        return FrozenList(self._files if status is not None else self._staged)

    def contents(self, paths: Iterable[str]) -> OrderedMapping[str, bytes]:
        wanted = FrozenList(paths)
        self.read_paths = FrozenList((*self.read_paths, *wanted))
        return FrozenOrderedDict(
            (path, data)
            for path in wanted
            if (data := self._files.get(path)) is not None
        )

    def stats(self, paths: Iterable[str]) -> OrderedMapping[str, FileStat]:
        return FrozenOrderedDict(
            (path, FileStat(mtime_ns=_stamp(data), size=len(data)))
            for path, data in self.contents(paths).items()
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
        found = FrozenOrderedDict(
            (node.path, FileDigest(content=digest, mode=Mode.REGULAR))
            for node in tree.nodes.values()
            if isinstance(node, File)
            and (
                digest := _digest(
                    (
                        self._files
                        if str(node.path) not in status.unchanged
                        else self._staged
                    ).get(str(node.path))
                )
            )
            is not None
        )
        if changed := self.after_digests:
            changed()
        return found

    def digest(self, path: str) -> Digest | None:
        return _digest(self._files.get(path))

    def head_commit(self) -> str | None:
        return str(len(self._commits) - 1)

    def merge_base(self, revision: str) -> str | NoMergeBase:
        return str(len(self._commits) - 1) if revision == HEAD else revision

    def changed_paths(self, base: str) -> OrderedSequence[str]:
        old = self._revision(base)
        new = self._revision(HEAD)
        return FrozenList(
            path
            for path in FrozenOrderedSet((*old, *new))
            if old.get(path) != new.get(path)
        )

    def changed_since(self, commit: str | None) -> OrderedSequence[str] | None:
        return self.changed_paths(commit) if commit is not None else None


@final
class FakeHolds:
    __slots__ = ("_holds", "_notices")

    def __init__(self) -> None:
        self._holds: FrozenList[Held] = FrozenList()
        self._notices: FrozenList[Notice] = FrozenList()

    def claim(
        self,
        agent: Identity,
        *,
        plan: Callable[[FrozenList[Held], int], ClaimPlan],
        base: Commit | None,
        worktree: WorktreeRoot,
    ) -> ClaimResult:
        planned = plan(self._holds, DEFAULT_MAX_PER_AGENT)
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
                self._holds = FrozenList((*self._holds, held))
                return ClaimResult(
                    granted=FrozenList((held,)),
                    conflicts=FrozenList(),
                    error=None,
                )

    def renew(
        self,
        agent: AgentName,
        *,
        renewable: Callable[[Held], bool],
    ) -> int:
        return len(FrozenList(filter(renewable, self.holds_for(agent))))

    def release(
        self,
        agent: AgentName,
        *,
        revise: Callable[[Held], Held | None],
    ) -> int:
        kept = FrozenList(
            revised
            for held in self._holds
            if (revised := revise(held) if held.agent == agent else held)
            is not None
        )
        released = len(self._holds) - len(kept)
        self._holds = kept
        return released

    def holds_for(self, agent: AgentName) -> OrderedSequence[Held]:
        return FrozenList(held for held in self._holds if held.agent == agent)

    def active(self) -> FrozenList[Held]:
        return self._holds

    def drift(self, plan: Callable[[FrozenList[Held]], Drift]) -> int:
        found = plan(self._holds)
        rebased = FrozenOrderedDict((each.hold, each) for each in found.rebased)
        self._holds = FrozenList(
            replace(held, fingerprint=moved.fingerprint, base=moved.base)
            if (moved := rebased.get(held.id)) is not None
            else held
            for held in self._holds
        )
        self._notices = FrozenList((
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
        ))
        return len(found.messages)

    def notices(self, agent: AgentName) -> FrozenList[Notice]:
        found = FrozenList(
            notice for notice in self._notices if notice.agent == agent
        )
        self._notices = FrozenList(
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

    def stored_symbols(self) -> OrderedSequence[Symbol]:
        return FrozenList(
            symbol for file in self.files.values() for symbol in file.symbols
        )

    def _fixtures(self) -> FrozenList[Edge]:
        sites = self.files.values()
        return FrozenList(
            fixture_edges(
                FrozenList(req for site in sites for req in site.requests),
                fixtures=FrozenList(
                    each for site in sites for each in site.fixtures
                ),
                tree=file_tree(FrozenList(self.files)),
                collection=self.collection,
                inherited=self.edges,
            )
        )

    def symbol_edges(self) -> FrozenList[Edge]:
        return FrozenList((*self.edges, *self._fixtures()))

    def mentions(self) -> Mentions:
        return Mentions(
            literals=FrozenOrderedDict(
                found
                for each in self.files.values()
                for found in each.literals.items()
            ),
            position_readers=FrozenOrderedSet(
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
        return import_rows(
            FrozenList(self._imports()),
            names=FrozenList(),
            files=FrozenList(map(str, self.files)),
            packages=packages,
        )

    def changed_rows(
        self,
        paths: OrderedSet[RepoPath],
        *,
        packages: PackageGraph,
    ) -> ChangedRows:
        named = FrozenOrderedSet(str(path) for path in paths)
        rows = self.file_imports(packages)
        mentions = self.mentions()
        return ChangedRows(
            paths=FrozenOrderedSet(paths),
            imports=ImportRows(
                files=FrozenList(
                    each for each in rows.files if each.owner.path in paths
                ),
                third_party=FrozenOrderedDict(
                    (path, parties)
                    for path, parties in rows.third_party.items()
                    if path in named
                ),
            ),
            symbols=FrozenList(
                symbol
                for symbol in self.stored_symbols()
                if symbol.id.path in paths
            ),
            mentions=Mentions(
                literals=FrozenOrderedDict(
                    (src, found)
                    for src, found in mentions.literals.items()
                    if src.path in paths
                ),
                position_readers=FrozenOrderedSet(
                    reader
                    for reader in mentions.position_readers
                    if reader.path in paths
                ),
            ),
            touching=FrozenList(
                edge
                for edge in self.edges
                if edge.src.path in paths or edge.dst.path in paths
            ),
            fixtures=self._fixtures(),
        )


@final
class FakeGraph:
    __slots__ = (
        "_collection",
        "_edges",
        "_environment",
        "_files",
        "_recordings",
        "_stamp",
    )

    def __init__(self) -> None:
        self._collection = DEFAULT_DISCOVERY
        self._stamp: str | None = None
        self._environment: tuple[Digest, Environment] | None = None
        self._edges: FrozenList[Edge] = FrozenList()
        self._files: FrozenOrderedDict[str, ReadFile] = FrozenOrderedDict()
        self._recordings: FrozenOrderedDict[RepoPath, Recording] = (
            FrozenOrderedDict()
        )

    def load_index(
        self,
        stamp: str,
        *,
        contents: Callable[[], IndexInput],
    ) -> bool:
        if self._stamp == stamp:
            return False
        self._stamp = stamp
        self._edges = resolved_contents(contents()).edges
        return True

    def stale(
        self,
        present: OrderedMapping[str, FileStat],
        *,
        status: WorktreeStatus,
    ) -> OrderedMapping[str, FileStat]:
        return to_read(self._files, present=present, status=status)

    def store(
        self,
        present: OrderedMapping[str, FileStat],
        *,
        read: Iterable[ReadFile],
        collection: PytestDiscovery,
        untracked: OrderedSet[str],
    ) -> SyncReport:
        _ = untracked
        self._collection = collection
        fresh = FrozenOrderedDict((file.path, file) for file in read)
        self._files = FrozenOrderedDict(
            (path, file)
            for path, file in (self._files | fresh).items()
            if path in present
        )
        return SyncReport(files=len(present), parsed=len(fresh), removed=0)

    def _reader(self) -> _GraphRead:
        return _GraphRead(
            root=self.synced(),
            files=FrozenOrderedDict(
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
        wanted = FrozenOrderedSet(symbol_ids)
        return FrozenOrderedDict(
            (symbol.id, symbol)
            for symbol in self.stored_symbols()
            if symbol.id in wanted
        )

    def direct_uses(self, sources: EditSources) -> Graph:
        reader = self._reader()
        return Graph.of(
            symbols=reader.stored_symbols(),
            edges=FrozenList(
                edge
                for edge in reader.symbol_edges()
                if edge.src in sources.symbols
                or edge.src.path in sources.modules
            ),
        )

    def environment(
        self,
        listing: Iterable[str],
        *,
        digest: Digest,
        scan: Callable[[], Environment],
    ) -> Environment:
        match self._environment:
            case (kept, found) if (
                kept == digest and found.listing == FrozenList(listing)
            ):
                return found
            case _:
                scanned = scan()
                self._environment = (digest, scanned)
                return scanned

    def pinned(self) -> AbstractContextManager[_GraphRead]:
        return nullcontext(self._reader())

    def synced(self) -> Synced:
        return Synced(
            index=self._stamp,
            projection=Digest(self._stamp) if self._stamp is not None else None,
            fixture_config=fixture_config(self._collection),
            files=FrozenOrderedDict(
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
        allowed = FrozenOrderedSet(kinds) if kinds is not None else None
        return FrozenList(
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
        allowed = FrozenOrderedSet(kinds) if kinds is not None else None
        return FrozenList(
            edge
            for edge in self._edges
            if edge.src == symbol_id
            and (allowed is None or edge.kind in allowed)
        )

    def record(self, _run: str, /, *, recordings: Iterable[Recording]) -> None:
        self._recordings = FrozenOrderedDict((
            *self._recordings.items(),
            *((each.test, each) for each in recordings),
        ))

    def shared_of(self, run: str | RepoPath, /) -> FrozenList[Recording]:
        if isinstance(run, RepoPath):
            found = self._recordings.get(run)
            return FrozenList((found,)) if found is not None else FrozenList()
        return FrozenList(self._recordings.values())

    def recorded_tests(
        self,
        symbol_ids: Iterable[SymbolId],
        /,
    ) -> OrderedSequence[RecordedTest]:
        return _recorded_tests(self._recordings, symbol_ids=symbol_ids)


def fixture_environment(
    _root: Path,
    /,
    *,
    plan: IndexPlan,
) -> PythonEnvironment:
    _ = plan
    return NO_ENVIRONMENT


@final
@record
class RecordedIndex:
    data: bytes
    prepare = staticmethod(fixture_environment)

    def index(
        self,
        _root: Path,
        /,
        *,
        output: Path,
        **_options: object,
    ) -> None:
        _ = output.write_bytes(self.data)

    def index_dependency(
        self,
        _root: Path,
        /,
        *,
        output: Path,
        **_options: object,
    ) -> None:
        _ = output.write_bytes(self.data)


EMPTY_INDEX: Final = RecordedIndex(data=b"")


class IndexPresence(Enum):
    PRESENT = "present"
    MISSING = "missing"


@final
@stateful
class FakeIndex:
    stored: IndexContents
    presence: IndexPresence = IndexPresence.PRESENT
    stamped: str = INDEX_STAMP
    failed: FailedBuild | None = None
    log: CallLog = field(default_factory=CallLog)
    mounted: FrozenList[Dependency] = field(default_factory=FrozenList)
    indexed: IndexedDependencies = field(default_factory=FrozenOrderedDict)

    def view(self) -> IndexView:
        return IndexView(
            stamp=self.stamped,
            dependencies=self.mounted,
            load=self.contents,
            built=self.built(),
            last=self.last_build(),
            indexed=self.indexed,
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

    def build(
        self,
        root: Path,
        /,
        *,
        snapshot: Callable[[], BuildSources],
        **_options: object,
    ) -> Build | None:
        self.log.add("build", root, snapshot())
        return self.last_build()
