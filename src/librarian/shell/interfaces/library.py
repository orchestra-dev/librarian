import os
from abc import ABC, abstractmethod
from contextlib import AbstractContextManager
from functools import partial
from typing import Protocol, final, override
lazy from collections.abc import Iterable
lazy from pathlib import Path

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.record import amend, field, record, stateful, to

from librarian.core import keys, mutants, symbols, verification
from librarian.core.analyzers import subject_path
from librarian.core.capabilities import (
    BuildEvidence,
    index_evidence,
    language_capability,
    restrictions,
)
from librarian.core.codebase import Codebase, TestCoverage
from librarian.core.codemap import (
    CodeMap,
    MapFile,
    code_symbols,
    map_check,
    removed_check,
    review_relationships,
)
from librarian.core.dependencies import DependencyBehind, DependencyUnindexed
from librarian.core.dependency_graph import (
    NO_ANNOTATIONS,
    Annotations,
    DependencyGraph,
    dependency_graph,
    planned_graph,
)
from librarian.core.diff import diff_symbols
from librarian.core.explanations import (
    UnitPair,
    explained,
    explaining,
    key_change,
    support_changes,
)
from librarian.core.graph import test_candidates
from librarian.core.hermetic import TRACKED_PROCESS, InstallationScope
from librarian.core.inventory import DEFAULT_INVENTORY, NO_INVENTORY
from librarian.core.keys import AnalysisScope, GraphChanged, Snapshot
from librarian.core.mutants import kept, keyed_mutants, noting
from librarian.core.outcomes import Observed
from librarian.core.reaches import ReadAnalysis
from librarian.core.resync import (
    IndexPolicy,
    Since,
    Synced,
    SyncedFilePath,
    resync_paths,
)
from librarian.core.tree import FileTree
from librarian.shell import pytest_audit
from librarian.shell.application import (
    DependencyCheck,
    Librarian,
    affected,
    saved_inventory,
)
from librarian.shell.file_reads import DirectoryReads
lazy from librarian.core.capabilities import LanguageCapability
lazy from librarian.core.cargo import CargoBuild
lazy from librarian.core.declarations import AlwaysRuns
lazy from librarian.core.digests import Digest
lazy from librarian.core.edges import Edge
lazy from librarian.core.explanations import (
    CheckExplanation,
    Explaining,
    KeyChange,
    SupportChanges,
)
lazy from librarian.core.hermetic import (
    ProcessProfile,
    PytestResult,
    RunnerProfile,
    TreeRun,
    Unrunnable,
)
lazy from librarian.core.holds import Commit
lazy from librarian.core.indexers import Build, IndexPlan
lazy from librarian.core.keys import KeyingRefused
lazy from librarian.core.mutants import Fate, Kept, MutantKeys
lazy from librarian.core.outcomes import Noted
lazy from librarian.core.reaches import Keyed, UnitKey, Unkeyable
lazy from librarian.core.recordings import Recording
lazy from librarian.core.symbols import SymbolId
lazy from librarian.core.tree import File, RepoPath, Untracked
lazy from librarian.core.units import (
    Change,
    Mutation,
    NamedTest,
    TestCase,
    Unit,
)
lazy from librarian.shell.application import Index, Tree
lazy from librarian.shell.history import (
    Advance,
    HistoricalView,
    History,
    Observation,
    RevisionInfo,
)
lazy from librarian.shell.process_environment import EnvironmentVariables
lazy from librarian.shell.results import OutcomeStore
lazy from librarian.shell.tracked_files import source_files


def mutations(changes: Iterable[Change]) -> OrderedSequence[Mutation]:
    return mutants.mutations(FrozenList.of(changes))


def _eligible[V](
    keyed: OrderedMapping[Unit, V],
    *,
    blocked: OrderedMapping[Unit, AlwaysRuns],
) -> OrderedMapping[Unit, V | AlwaysRuns]:
    return FrozenOrderedDict.of_pairs(
        (unit, blocked.get(unit, key)) for unit, key in keyed.items()
    )


def _environment(provided: EnvironmentVariables | None) -> EnvironmentVariables:
    return provided if provided is not None else os.environ


class Recordings(Protocol):
    def shared_of(self, test: RepoPath, /) -> FrozenList[Recording]: ...


class KeyView(Protocol):
    @property
    def synced(self) -> Synced: ...

    @property
    def plan(self) -> IndexPlan: ...

    def snapshot(self, since: Since | None, /) -> Snapshot | KeyingRefused: ...


class Application(Protocol):
    @property
    def graph(self) -> Recordings: ...

    @property
    def outcomes(self) -> OutcomeStore: ...

    def verification(
        self,
        *,
        policy: IndexPolicy = IndexPolicy.EXISTING,
    ) -> AbstractContextManager[KeyView]: ...

    @property
    def tree(self) -> Tree: ...


class Opener(Protocol):
    def __call__(
        self,
        start: Path,
        *,
        environment: EnvironmentVariables,
    ) -> Application | None: ...


@final
@record
class UnitComparison:
    before: CheckExplanation | None
    after: CheckExplanation | None
    key_change: KeyChange
    changes: SupportChanges | None


@final
@record
class _Comparison:
    before: Explaining
    after: Explaining
    units: FrozenList[UnitComparison]


def _compared(
    before: CheckExplanation | None,
    after: CheckExplanation | None,
) -> UnitComparison:
    return UnitComparison(
        before=before,
        after=after,
        key_change=key_change(before, after),
        changes=support_changes(before, after),
    )


@final
class _Keying:
    def __init__(self, current: ReadAnalysis | None = None) -> None:
        self._current = current

    def fork(self) -> _Keying:
        return _Keying(self._current)

    def at(self, snapshot: Snapshot) -> ReadAnalysis:
        current = self._current
        found = (
            current.refreshed(snapshot)
            if current is not None
            else ReadAnalysis(snapshot)
        )
        self._current = found
        return found


@final
@stateful
class _Checkpoint:
    root: Path
    store: Recordings
    index: Index | None
    synced: Synced
    session: Snapshot
    index_plan: IndexPlan
    keying: _Keying

    def matches(self, repo: Librarian) -> bool:
        return self.root == repo.checkout.root and self.store == repo.graph


@final
class CommandGraph:
    def __init__(
        self,
        *,
        policy: IndexPolicy = IndexPolicy.BUILD_IF_NEEDED,
        marker: Path | None = None,
    ) -> None:
        self.policy = policy
        self.directories = (
            DirectoryReads(marker)
            if marker is not None and policy is IndexPolicy.LOCAL
            else None
        )
        self._latest: _Checkpoint | None = None

    def reopened(self, application: Application) -> Application:
        match application, self._latest:
            case Librarian() as repo, _Checkpoint() as latest if (
                self.policy is IndexPolicy.LOCAL
                and latest.matches(repo)
                and latest.index is not None
                and latest.index == repo.index
                and latest.index is not repo.index
            ):
                return amend(repo, to(Librarian, index=latest.index))
            case _:
                return application

    def previous(
        self,
        application: Application,
        *,
        plan: IndexPlan,
    ) -> _Checkpoint | None:
        match application, self._latest:
            case Librarian() as repo, _Checkpoint() as latest if (
                latest.matches(repo) and plan == latest.index_plan
            ):
                return latest
            case _:
                return None

    def remember(self, current: Keys) -> None:
        match current.application, current.index_plan:
            case Librarian() as repo, plan if plan is not None:
                self._latest = _Checkpoint(
                    root=repo.checkout.root,
                    store=repo.graph,
                    index=repo.index
                    if self.policy is IndexPolicy.LOCAL
                    else None,
                    synced=current.synced,
                    session=current.session,
                    index_plan=plan,
                    keying=current.keying,
                )
            case _:
                pass


def _since(
    synced: Synced,
    *,
    previous: Keys | _Checkpoint | None,
    view: HistoricalView | None,
    plan: IndexPlan,
) -> Since | None:
    if (
        view is not None
        and view.projection is not None
        and view.projection == synced.projection
        and view.plan == plan
    ):
        return Since(session=view.session, changed=FrozenOrderedSet())
    if previous is not None:
        match resync_paths(previous.synced, after=synced):
            case FrozenOrderedSet() as changed:
                return Since(session=previous.session, changed=changed)
            case _:
                pass
    return None


class VerificationPlans(ABC):
    session: Snapshot
    synced: Synced
    application: Application
    index_plan: IndexPlan | None
    keying: _Keying

    @property
    def reads(self) -> ReadAnalysis:
        return self.keying.at(self.session)

    def outcomes(
        self,
        wanted: Iterable[keys.Key],
    ) -> OrderedMapping[keys.Key, Noted | None]:
        return self.application.outcomes.noted(wanted)

    def observe_all(self, observed: OrderedMapping[keys.Key, Observed]) -> None:
        self.application.outcomes.put(observed)

    def plan(
        self,
        requests: OrderedMapping[str, verification.Request],
        *,
        part: keys.Part,
        enforced: Iterable[RunnerProfile] = (),
    ) -> verification.Plan:
        profiles = FrozenOrderedSet.of(enforced)
        work = verification.targets(requests, part=part, enforced=profiles)
        keyed = self.reads.key(verification.required(work))
        resolved = verification.Resolution(
            part=part,
            pins=self.session.pins,
            tree=self.session.tree,
            fingerprints=keyed.fingerprints,
            blocked=FrozenOrderedDict.of(
                self.analysis.restrictions(keyed, enforced=profiles)
            ),
        )
        planned = resolved.plan(work, requests=requests)
        audited = FrozenOrderedSet.of(planned.audited_keys())
        if not audited:
            return planned
        return planned.demoted(
            self.application.outcomes.rejected_reads(audited)
        )

    def decisions(
        self,
        plan: verification.Plan,
        *,
        purpose: verification.Purpose,
    ) -> OrderedMapping[str, FrozenList[verification.Decision]]:
        wanted = FrozenOrderedSet.of(plan.keys())
        return verification.decisions(
            plan,
            purpose=purpose,
            noted=self.outcomes(wanted) if wanted else FrozenOrderedDict(),
        )

    def unit_keys(
        self,
        units: Iterable[Unit],
        *,
        enforced: Iterable[RunnerProfile] = (),
    ) -> OrderedMapping[Unit, UnitKey]:
        keyed = self.reads.key(units)
        return _eligible(
            keyed.keys,
            blocked=self.analysis.restrictions(keyed, enforced=enforced),
        )

    def mutant_keys(
        self,
        units: Iterable[Unit],
        *,
        enforced: Iterable[RunnerProfile] = (),
    ) -> OrderedMapping[Unit, MutantKeys | Unkeyable]:
        keyed = self.reads.key(units)
        return _eligible(
            keyed_mutants(keyed, units=keyed.keys, pins=self.session.pins),
            blocked=self.analysis.restrictions(keyed, enforced=enforced),
        )

    def kept(
        self,
        keyed: OrderedMapping[Unit, MutantKeys],
    ) -> OrderedMapping[Unit, Kept | None]:
        noted = self.outcomes(
            key for keys in keyed.values() for key in keys.noted
        )
        rejected = self.application.outcomes.rejected_reads(
            key for keys in keyed.values() for key in keys.tests.values()
        )
        return FrozenOrderedDict.of_pairs(
            (unit, kept(keys, noted=noted, rejected=rejected))
            for unit, keys in keyed.items()
        )

    def observe_fates(
        self,
        fates: OrderedMapping[MutantKeys, Fate],
        *,
        commit: Commit,
    ) -> None:
        self.observe_all(noting(fates, commit=commit))

    @property
    def key_format(self) -> str:
        return self.session.pins.key_format

    @property
    @abstractmethod
    def analysis(self) -> CheckAnalysis: ...


@final
@stateful
class Keys(VerificationPlans):
    session: Snapshot
    synced: Synced
    application: Application
    index_plan: IndexPlan | None = None
    keying: _Keying = field(default_factory=_Keying, repr=False)
    command: CommandGraph | None = field(default=None, repr=False)

    @classmethod
    def at(
        cls,
        repo: Path,
        *,
        environment: EnvironmentVariables | None = None,
        open_application: Opener = Librarian.at,
        command: CommandGraph | None = None,
        view: HistoricalView | AnalysisScope | None = None,
    ) -> Keys | KeyingRefused | None:
        match open_application(repo, environment=_environment(environment)):
            case None:
                return None
            case application:
                return cls.opened(application, view=view, command=command)

    @classmethod
    def opened(
        cls,
        application: Application,
        *,
        command: CommandGraph | None = None,
        view: HistoricalView | AnalysisScope | None = None,
    ) -> Keys | KeyingRefused:
        match view:
            case AnalysisScope.PROJECTED:
                result = cls._projected(application, command=command)
                if result is not None:
                    return result
                history = None
            case AnalysisScope.SEMANTIC:
                history = None
            case history:
                pass
        active = (
            command.reopened(application)
            if command is not None
            else application
        )
        return cls._prepared(
            active, previous=None, view=history, command=command
        )

    @classmethod
    def _projected(
        cls,
        application: Application,
        *,
        command: CommandGraph | None,
    ) -> Keys | KeyingRefused | None:
        match application, command:
            case Librarian(), CommandGraph(policy=IndexPolicy.LOCAL):
                pass
            case _:
                return None
        match application.projected(directories=command.directories):
            case Snapshot() as snapshot:
                return cls(
                    application=application,
                    command=command,
                    session=snapshot,
                    synced=Synced(
                        index=None,
                        parser=None,
                        files=FrozenOrderedDict.of_pairs(
                            (SyncedFilePath(str(path)), entry.content)
                            for path, entry in snapshot.files.items()
                        ),
                    ),
                )
            case failed:
                return failed

    def refreshed(
        self,
        *,
        view: HistoricalView | None = None,
    ) -> Keys | KeyingRefused:
        if self.session.scope is AnalysisScope.PROJECTED:
            if view is not None:
                return GraphChanged()
            result = self._projected(self.application, command=self.command)
            match result:
                case None:
                    return GraphChanged()
                case Keys() if result.session.files != self.session.files:
                    return GraphChanged()
                case _:
                    return result
        return self._prepared(
            self.application, previous=self, view=view, command=self.command
        )

    @classmethod
    def _prepared(
        cls,
        application: Application,
        *,
        previous: Keys | None,
        command: CommandGraph | None,
        view: HistoricalView | None,
    ) -> Keys | KeyingRefused:
        policy = (
            command.policy
            if command is not None
            else IndexPolicy.BUILD_IF_NEEDED
        )
        checked = partial(
            cls._checked,
            application=application,
            previous=previous,
            command=command,
            view=view,
        )
        match application:
            case Librarian() if (
                command is not None and policy is IndexPolicy.LOCAL
            ):
                with application.verification(
                    policy=policy,
                    check=DependencyCheck.AT_SNAPSHOT,
                    directories=command.directories,
                ) as candidate:
                    result = checked(candidate)
                match result:
                    case DependencyBehind() | DependencyUnindexed() if (
                        candidate.check is DependencyCheck.AT_SNAPSHOT
                    ):
                        pass
                    case decided:
                        return decided
                with application.verification(
                    policy=policy, directories=command.directories
                ) as rebuilt:
                    return checked(rebuilt)
            case _:
                pass
        with application.verification(policy=policy) as current:
            return checked(current)

    @classmethod
    def _checked(
        cls,
        current: KeyView,
        *,
        application: Application,
        previous: Keys | None,
        command: CommandGraph | None,
        view: HistoricalView | None,
    ) -> Keys | KeyingRefused:
        synced = current.synced
        prior = (
            command.previous(application, plan=current.plan)
            if command is not None and previous is None
            else previous
        )
        since = _since(synced, previous=prior, view=view, plan=current.plan)
        match current.snapshot(since):
            case Snapshot() as snapshot:
                prepared = cls(
                    command=command,
                    session=snapshot
                    if prior is not None
                    and snapshot.graph is prior.session.graph
                    else keys.without_names(snapshot),
                    synced=synced,
                    application=application,
                    index_plan=current.plan,
                    keying=prior.keying.fork()
                    if prior is not None
                    else _Keying(),
                )
                if command is not None:
                    command.remember(prepared)
                return prepared
            case failed:
                return failed

    def record_revision(
        self,
        history: History,
        *,
        root: Path,
        advance: Advance,
        info: RevisionInfo,
        context: str,
    ) -> Digest:
        return history.record(
            advance,
            info=info,
            files=source_files(root, self.session.project_files),
            observation=Observation(
                context=context,
                snapshot=self.session,
                plan=self.index_plan,
                projection=self.synced.projection,
            ),
        )

    def tree_run(
        self,
        *,
        profile: ProcessProfile = TRACKED_PROCESS,
        installation: InstallationScope = InstallationScope.RUN,
    ) -> AbstractContextManager[TreeRun | Unrunnable]:
        return self.application.tree.run(
            self.session, profile=profile, installation=installation
        )

    @property
    def tree(self) -> FileTree:
        return self.session.tree

    def symbols_in(self, file: File) -> FrozenList[symbols.Symbol] | Untracked:
        return self.session.symbols_in(file)

    def owner(self, file: File, *, line: int) -> symbols.Symbol | Untracked:
        return self.session.owner(file, line=line)

    @property
    def codebase(self) -> Codebase:
        return Codebase(snapshot=self.session)

    @property
    @override
    def analysis(self) -> CheckAnalysis:
        return CheckAnalysis(keys=self)

    @property
    def pytest(self) -> PytestRunner:
        return PytestRunner(keys=self)


@final
@stateful
class CheckAnalysis:
    keys: Keys

    def warm_reachability(self) -> None:
        reach = self.keys.reads.reach
        _ = reach.forward, reach.backward

    def test_coverage(
        self,
        targets: Iterable[symbols.Symbol],
        *,
        part: keys.Part,
    ) -> OrderedMapping[symbols.Symbol, FrozenList[TestCoverage]]:
        codebase = self.keys.codebase
        covering = codebase.covering_tests(targets, part=part)
        paths = FrozenOrderedSet.of(
            subject_path(test) for tests in covering.values() for test in tests
        )

        def latest(path: RepoPath) -> Recording | None:
            shared = self.keys.application.graph.shared_of(path)
            return next(iter(shared), None)

        recordings = FrozenOrderedDict.of_pairs(
            (path, latest(path)) for path in paths
        )

        def coverage(
            test: NamedTest | TestCase,
            *,
            symbol: SymbolId,
        ) -> TestCoverage:
            evidence = codebase.evidence(
                test, symbol=symbol, recordings=recordings
            )
            return TestCoverage(
                subject=test, evidence=FrozenOrderedSet.of(evidence)
            )

        return FrozenOrderedDict.of_pairs(
            (
                symbol,
                FrozenList.of(
                    coverage(test, symbol=symbol.id) for test in tests
                ),
            )
            for symbol, tests in covering.items()
        )

    def restrictions(
        self,
        keyed: Keyed,
        *,
        enforced: Iterable[RunnerProfile],
    ) -> OrderedMapping[Unit, AlwaysRuns]:
        return restrictions(
            keyed,
            snapshot=self.keys.session,
            plan=self.keys.index_plan,
            enforced=FrozenOrderedSet.of(enforced),
        )

    def static_unit_keys(
        self,
        units: Iterable[Unit],
    ) -> FrozenOrderedDict[Unit, UnitKey]:
        return self.keys.reads.key(units).keys

    def language_capability(
        self,
        unit: Unit,
        *,
        enforced: Iterable[RunnerProfile] = (),
        cargo: CargoBuild | None = None,
        built: Build | None = None,
    ) -> LanguageCapability:
        return language_capability(
            unit,
            snapshot=self.keys.session,
            plan=self.keys.index_plan,
            enforced=enforced,
            evidence=BuildEvidence(index=built, cargo=cargo),
        )

    def explain(
        self,
        units: Iterable[Unit],
        *,
        enforced: Iterable[RunnerProfile] = (),
    ) -> OrderedMapping[Unit, CheckExplanation]:
        return _results(
            self.keys,
            explaining(units, snapshot=self.keys.session),
            enforced=enforced,
        )

    def compare(
        self,
        after: Keys,
        *,
        units: Iterable[Unit | UnitPair],
        enforced: Iterable[RunnerProfile] = (),
    ) -> OrderedSequence[UnitComparison]:
        return _comparison(
            self.keys, after, units=units, enforced=enforced
        ).units


def _results(
    session: Keys,
    plan: Explaining,
    *,
    enforced: Iterable[RunnerProfile],
) -> OrderedMapping[Unit, CheckExplanation]:
    if not plan.keyed.keys:
        return FrozenOrderedDict()
    wanted = FrozenOrderedSet.of(plan.observation_keys())
    noted = (
        session.outcomes(wanted)
        if wanted
        else FrozenOrderedDict[keys.Key, Noted | None]()
    )
    rejected = session.application.outcomes.rejected_reads(plan.test_keys())
    return explained(
        plan,
        noted=noted,
        rejected=rejected,
        blocked=session.analysis.restrictions(plan.keyed, enforced=enforced),
    )


def _comparison(
    before: Keys,
    after: Keys,
    *,
    units: Iterable[Unit | UnitPair],
    enforced: Iterable[RunnerProfile],
) -> _Comparison:
    pairs = FrozenList.of(
        unit
        if isinstance(unit, UnitPair)
        else UnitPair(before=unit, after=unit)
        for unit in units
    )
    available = FrozenOrderedSet.of(enforced)
    left = explaining(
        (pair.before for pair in pairs if pair.before is not None),
        snapshot=before.session,
    )
    right = explaining(
        (pair.after for pair in pairs if pair.after is not None),
        snapshot=after.session,
    )
    before_explained = _results(before, left, enforced=available)
    after_explained = _results(after, right, enforced=available)
    comparisons = FrozenList.of(
        _compared(
            before_explained.get(pair.before)
            if pair.before is not None
            else None,
            after_explained.get(pair.after) if pair.after is not None else None,
        )
        for pair in pairs
    )
    return _Comparison(before=left, after=right, units=comparisons)


@final
@stateful
class PytestRunner:
    keys: Keys

    def run(
        self,
        arguments: Iterable[str],
        *,
        profile: ProcessProfile = TRACKED_PROCESS,
    ) -> PytestResult | Unrunnable:
        return self.keys.application.tree.pytest(
            self.keys.session, arguments, profile=profile
        )

    def audited_outcomes(
        self,
        wanted: Iterable[keys.Key],
    ) -> OrderedMapping[keys.Key, Observed | None]:
        return FrozenOrderedDict.of_pairs(
            (key, verification.audited(note))
            for key, note in self.keys.outcomes(wanted).items()
        )

    def prepare_audit(
        self,
        units: Iterable[Unit],
        *,
        root: Path,
        directory: Path,
        repository: Path | None = None,
    ) -> pytest_audit.PytestAudit:
        return pytest_audit.prepare(
            units,
            snapshot=self.keys.session,
            root=root,
            directory=directory,
            repository=repository,
        )

    def audit(
        self,
        execution: pytest_audit.PytestRun,
        *,
        commit: Commit,
        enforced: Iterable[RunnerProfile] = (),
    ) -> pytest_audit.AuditResult:
        result = pytest_audit.assess(
            execution,
            snapshot=self.keys.session,
            plan=self.keys.index_plan,
            enforced=enforced,
        )
        pytest_audit.publish(
            result, store=self.keys.application.outcomes, commit=commit
        )
        return result


def dependencies(
    session: Keys | HistoricalView,
    units: Iterable[Unit],
    *,
    annotations: Annotations = NO_ANNOTATIONS,
) -> DependencyGraph:
    return dependency_graph(
        units, snapshot=session.session, annotations=annotations
    )


@final
@record
class MapRun:
    base: str
    units: FrozenList[Unit | UnitPair]
    reusable: FrozenOrderedDict[keys.Key, Observed | None] = FrozenOrderedDict()
    enforced: FrozenList[RunnerProfile] = FrozenList()
    inventory: str = DEFAULT_INVENTORY
    mutations: FrozenOrderedDict[Unit, Kept | None] = FrozenOrderedDict()

    def approved(self, explanation: CheckExplanation) -> Observed | Kept | None:
        if explanation.mutation is not None:
            return self.mutations.get(explanation.unit)
        return (
            self.reusable.get(explanation.key)
            if isinstance(explanation.key, str)
            else None
        )


def _index_limit(session: Keys) -> str | None:
    match index_evidence(session.session, plan=session.index_plan, built=None):
        case keys.Indexed():
            return None
        case keys.IndexerMissing():
            return "The available index uses a different analyzer invocation."
        case missing:
            return str(missing)


def verification_map(
    before: Keys,
    after: Keys,
    *,
    run: MapRun,
) -> CodeMap:
    compared = _comparison(
        before, after, units=run.units, enforced=run.enforced
    )
    comparisons = compared.units
    previous = before.session
    current = after.session
    changes = diff_symbols(previous.graph.by_id, new=current.graph.by_id)
    paths = FrozenList.of(
        str(path)
        for path in sorted(
            previous.files.keys() | current.files.keys(), key=str
        )
        if previous.files.get(path) != current.files.get(path)
    )
    mapped = FrozenOrderedSet.of(
        str(change.symbol_id.path) for change in changes
    )
    checked = FrozenList.of(
        map_check(
            comparison.after,
            reusable=run.approved(comparison.after),
            previous=comparison.before,
            changes=comparison.changes,
        )
        for comparison in comparisons
        if comparison.after is not None
    )
    removed = FrozenList.of(
        removed_check(each.before)
        for each in comparisons
        if each.before is not None and each.after is None
    )
    graph = planned_graph(compared.after)
    inventory = (
        saved_inventory(
            after.application,
            FrozenList.of(current.graph.symbols),
            name=run.inventory,
            expected=current,
        )
        if isinstance(after.application, Librarian)
        else NO_INVENTORY
    )
    candidates = FrozenOrderedSet.of(
        test_candidates(
            current.graph.by_id,
            discovery=current.collection,
            inventory=inventory,
        )
    )

    def users(symbol: SymbolId) -> Iterable[Edge]:
        return current.graph.users.get(symbol, ())

    input_review_relationships = review_relationships(
        graph,
        before=compared.before,
        paired=FrozenOrderedDict.of_pairs(
            (
                each.before.unit,
                each.after.unit if each.after is not None else None,
            )
            for each in comparisons
            if each.before is not None
        ),
    )
    return CodeMap(
        base=run.base,
        symbols=code_symbols(current.graph.symbols),
        changes=changes,
        impact=affected(
            (change.symbol_id for change in changes),
            users=users,
            inventory=inventory,
            candidates=candidates,
        ),
        candidates=candidates,
        test_units=inventory.units,
        limitations=FrozenList.of(
            str(error)
            for error in (_index_limit(after), graph.declaration_error)
            if error is not None
        ),
        unmapped=FrozenList.of(path for path in paths if path not in mapped),
        relationships=FrozenList.of(input_review_relationships),
        changed_files=FrozenList.of(map(MapFile, paths)),
        verification=FrozenList()
        if checked
        else FrozenList("The runner supplied no current checks."),
        checks=FrozenList(*checked, *removed),
        files=FrozenList.of(current.files),
        packages=current.graph.packages,
    )
