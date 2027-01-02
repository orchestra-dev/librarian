from abc import ABC, abstractmethod
from contextlib import AbstractContextManager, nullcontext
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Final, final, override
lazy from collections.abc import Callable, Iterable
lazy from pathlib import PurePath

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.effect import do, settled
from std.record import field, stateful
from std.result import Ok
lazy from std.effect import Effect, Steps

from librarian.core.affects import RecordedTest
from librarian.core.agents import ToolUseId
from librarian.core.check import Decision, DecisionStatus
from librarian.core.claims import ClaimResult, Held
from librarian.core.codemap import CodeMap, NoMergeBase
from librarian.core.digests import Digest
from librarian.core.graph import Impact
from librarian.core.hermetic import EnvironmentFailed, TreeSync
from librarian.core.index_view import IndexStatus
from librarian.core.indexers import Commands, Disabled, IndexPlan
from librarian.core.notices import Notice
from librarian.core.outcomes import OutcomeValues, agreed
from librarian.core.resync import IndexPolicy, Synced
from librarian.core.symbols import SymbolId
from librarian.core.tree import Fault, InvalidPath, InvalidSegment, RepoPath
from librarian.core.writes import Caller, Notification
from tests.calls import Call, CallLog
lazy from librarian.core.agents import AgentName, Identity
lazy from librarian.core.claims import ClaimRequest, Owned
lazy from librarian.core.dependencies import Installed
lazy from librarian.core.diff import Change
lazy from librarian.core.edges import Edge, EdgeKind
lazy from librarian.core.hermetic import (
    InstallationScope,
    ProcessProfile,
    PytestResult,
    TreeRun,
    Unrunnable,
)
lazy from librarian.core.keys import Interpreter, Key, Snapshot
lazy from librarian.core.measures import Measures
lazy from librarian.core.outcomes import Noted, Observed
lazy from librarian.core.recordings import Recording
lazy from librarian.core.resync import Since
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.writes import WriteRequest


def configured(steps: Iterable[str]) -> Commands | Disabled:
    commands = FrozenList.of(steps)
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
NOTHING_SYNCED: Final = Synced(
    index=None, parser=Digest("parser"), files=FrozenOrderedDict()
)
UNTRACKED: Final = InvalidPath(
    text="..", segment=InvalidSegment(text="..", fault=Fault.PARENT)
)


def recorded_tests_for(
    recordings: OrderedMapping[RepoPath, Recording],
    *,
    symbol_ids: Iterable[SymbolId],
) -> OrderedSequence[RecordedTest]:
    wanted = FrozenOrderedSet.of(symbol_ids)
    return FrozenList.of(
        RecordedTest(
            test=each.test,
            content=each.content,
            ran=FrozenOrderedSet.of(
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
        return FrozenList(found) if found is not None else FrozenList()

    def recorded_tests(
        self,
        symbol_ids: Iterable[SymbolId],
        /,
    ) -> OrderedSequence[RecordedTest]:
        wanted = FrozenList.of(symbol_ids)
        self.log.add("recorded_tests", wanted)
        return recorded_tests_for(self.found, symbol_ids=wanted)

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
        self._shared = FrozenList(*self._shared, *recordings)


@final
class FakeOutcomes:
    __slots__ = ("_observed", "_rejected")

    def __init__(self) -> None:
        self._observed = FrozenOrderedDict[Key, FrozenList[Observed]]()
        self._rejected = FrozenOrderedSet[Key]()

    def put(self, observed: OutcomeValues) -> None:
        self._observed |= FrozenOrderedDict.of_pairs(
            (key, FrozenList(*self._observed.get(key, ()), found))
            for key, found in observed.items()
        )

    def reject_reads(self, keys: Iterable[Key]) -> None:
        self._rejected |= FrozenOrderedSet.of(keys)

    def rejected_reads(self, keys: Iterable[Key]) -> FrozenOrderedSet[Key]:
        return self._rejected & FrozenOrderedSet.of(keys)

    def noted(self, keys: Iterable[Key]) -> OrderedMapping[Key, Noted | None]:
        return FrozenOrderedDict.of_pairs(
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
@stateful
class FakeTree:
    root: PurePosixPath
    tested: FrozenList[Installed] = field(default_factory=FrozenList)
    resolved: Interpreter | None = None
    failed: EnvironmentFailed = UNSYNCED
    on_indexing: Callable[[], None] | None = None
    preparations: CallLog = field(default_factory=CallLog)

    def synced(self) -> TreeSync:
        return TreeSync(root=Path(self.root), copied=0, removed=0)

    def syncing(self) -> Effect[TreeSync]:
        found = self.synced()
        return settled(Ok(found))

    def _prepared(self, policy: IndexPolicy) -> TreeSync:
        self.preparations.add("prepare", policy)
        return self.synced()

    def preparing(self, policy: IndexPolicy, /) -> Effect[TreeSync]:
        return settled(Ok(policy)) >> self._prepared

    @do
    def admitted[T, E](
        self,
        work: Effect[T, E],
        /,
        *,
        policy: IndexPolicy,
    ) -> Steps[T, E]:
        _ = policy
        if self.on_indexing is not None:
            self.on_indexing()
        done = yield from work
        return done

    def run(
        self,
        _snapshot: Snapshot,
        /,
        *,
        profile: ProcessProfile,
        installation: InstallationScope,
    ) -> AbstractContextManager[TreeRun | Unrunnable]:
        _ = profile, installation
        return nullcontext(self.failed)

    def pytest(
        self,
        _snapshot: Snapshot,
        arguments: Iterable[str],
        /,
        *,
        profile: ProcessProfile,
    ) -> PytestResult | Unrunnable:
        _ = arguments, profile
        return self.failed

    def provenance(self) -> Effect[FrozenList[Installed]]:
        return settled(Ok(self.tested))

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
class FakeKeyView:
    synced: Synced
    plan: IndexPlan
    snapshot: Callable[[Since | None], Snapshot | InvalidPath]


class _FakeCommands(ABC):
    log: CallLog
    unverified: EnvironmentFailed | None
    decision: Decision
    checked: Decision | None
    codemapped: CodeMap | NoMergeBase
    claimed: ClaimResult
    count: int
    holds: FrozenList[Held]
    posted: FrozenList[Notice]
    listed: FrozenList[Symbol]
    edges: FrozenList[Edge]
    reached: Impact
    changes: FrozenList[Change]
    plan: IndexPlan
    snapshot: Snapshot | InvalidPath
    stored: Synced
    recordings: FrozenOrderedDict[RepoPath, Recording]
    notes: FakeNotes
    outcomes: FakeOutcomes
    tree: FakeTree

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
    ) -> AbstractContextManager[FakeKeyView]:
        plan = (
            self.build_index()
            if policy is not IndexPolicy.EXISTING
            else self.plan
        )
        self._called("refresh")
        return nullcontext(
            FakeKeyView(
                synced=self.graph.synced(), plan=plan, snapshot=self._keys
            )
        )

    def _keys(self, since: Since | None) -> Snapshot | InvalidPath:
        self._called("keys", since)
        return self.snapshot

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
        measures: Measures | None = None,
    ) -> CodeMap | NoMergeBase:
        self._called("codemap", base, inventory, *_measured(measures))
        return self.codemapped

    @property
    def checkout(self) -> FakePaths:
        return FakePaths(log=self.log)

    def symbols(self, path_text: str) -> FrozenList[Symbol]:
        self._called("symbols", path_text)
        return self.listed

    def diff(self, path_text: str) -> FrozenList[Change]:
        self._called("diff", path_text)
        return self.changes

    @abstractmethod
    def build_index(self) -> IndexPlan: ...


def _measured(measures: Measures | None) -> FrozenList[str]:
    return FrozenList.of(measures) if measures is not None else FrozenList()


@final
@stateful
class FakeApplication(_FakeCommands):
    log: CallLog = field(default_factory=CallLog)
    unverified: EnvironmentFailed | None = None
    decision: Decision = ALLOWED
    checked: Decision | None = ALLOWED
    codemapped: CodeMap | NoMergeBase = EMPTY_MAP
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
    tree: FakeTree = field(default_factory=partial(FakeTree, root=TREE_ROOT))

    @override
    def build_index(
        self,
        *,
        policy: IndexPolicy = IndexPolicy.BUILD_IF_NEEDED,
    ) -> IndexPlan:
        self._called("build_index", policy)
        return self.plan

    def index_status(self) -> Effect[IndexStatus, OSError]:
        self._called("index_status")
        return settled(Ok(IndexStatus()))

    def retry_index(self) -> IndexPlan | EnvironmentFailed:
        self._called("retry_index")
        return self.unverified or self.plan

    def claim(self, agent: Identity, *, request: ClaimRequest) -> ClaimResult:
        self._called("claim", agent, request)
        return self.claimed

    def renew(self, agent: AgentName) -> int:
        self._called("renew", agent)
        return self.count

    def release(self, agent: AgentName, *, symbols: Iterable[SymbolId]) -> int:
        self._called("release", agent, FrozenList.of(symbols))
        return self.count

    def held(self, agent: AgentName) -> FrozenList[Held]:
        self._called("held", agent)
        return self.holds

    def who_owns(self, owned: Owned) -> FrozenList[Held] | EnvironmentFailed:
        self._called("who_owns", owned)
        if self.unverified is not None:
            return self.unverified
        return self.holds

    def notices(self, agent: AgentName) -> FrozenList[Notice]:
        self._called("notices", agent)
        return self.posted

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
        self._called("impact", FrozenList.of(symbols), depth, inventory)
        return self.reached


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
        environment: object,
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


@final
class FakeCallers:
    def __init__(self) -> None:
        self.pending = FrozenOrderedDict[ToolUseId, Caller]()

    def record_caller(self, caller: Caller) -> None:
        self.pending |= FrozenOrderedDict((caller.tool_use, caller))

    def caller(self, tool_use: ToolUseId) -> Caller | None:
        found = self.pending.get(tool_use)
        self.pending = FrozenOrderedDict.of_pairs(
            (key, caller)
            for key, caller in self.pending.items()
            if key != tool_use
        )
        return found
