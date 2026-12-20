import os
from contextlib import AbstractContextManager
from typing import Protocol, final
lazy from collections.abc import Iterable
lazy from pathlib import Path

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.record import record, stateful

from librarian.core import keys, mutants, selection, symbols
from librarian.core.capabilities import (
    BuildEvidence,
    language_capability,
    restrictions,
)
from librarian.core.dependency_graph import (
    NO_ANNOTATIONS,
    Annotations,
    DependencyGraph,
    dependency_graph,
)
from librarian.core.explanations import (
    UnitPair,
    explained,
    explaining,
    key_change,
    support_changes,
)
from librarian.core.hermetic import TRACKED_PYTEST
from librarian.core.keys import Snapshot
from librarian.core.mutants import kept, keyed_mutants, noting
from librarian.core.outcomes import Evidence, Observed, Passed
from librarian.core.reaches import keyed_units, unit_keys
from librarian.core.resync import Since, resync_paths
from librarian.core.tree import FileTree
from librarian.shell import pytest_audit
from librarian.shell.application import Librarian
lazy from librarian.core.capabilities import LanguageCapability
lazy from librarian.core.cargo import CargoBuild
lazy from librarian.core.declarations import AlwaysRuns
lazy from librarian.core.explanations import (
    CheckExplanation,
    KeyChange,
    SupportChanges,
)
lazy from librarian.core.hermetic import (
    PytestProfile,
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
lazy from librarian.core.resync import Synced
lazy from librarian.core.sync import Refresh
lazy from librarian.core.tree import File, Untracked
lazy from librarian.core.units import Change, Mutation, Unit
lazy from librarian.shell.application import OutcomeStore, Tree
lazy from librarian.shell.process_environment import EnvironmentVariables


def mutations(changes: Iterable[Change]) -> OrderedSequence[Mutation]:
    return mutants.mutations(FrozenList(changes))


def _eligible[V](
    keyed: OrderedMapping[Unit, V], *, blocked: OrderedMapping[Unit, AlwaysRuns]
) -> OrderedMapping[Unit, V | AlwaysRuns]:
    return FrozenOrderedDict[Unit, V | AlwaysRuns](
        (unit, blocked.get(unit, key)) for unit, key in keyed.items()
    )


class SyncedGraph(Protocol):
    def synced(self) -> Synced: ...


class Application(Protocol):
    @property
    def graph(self) -> SyncedGraph: ...

    @property
    def outcomes(self) -> OutcomeStore: ...

    def refresh(self) -> Refresh: ...

    def build_index(self) -> IndexPlan: ...

    def keys(
        self, *, since: Since | None = None
    ) -> Snapshot | KeyingRefused: ...

    @property
    def tree(self) -> Tree: ...


class Opener(Protocol):
    def __call__(
        self, start: Path, *, environment: EnvironmentVariables
    ) -> Application | None: ...


@final
@record
class UnitComparison:
    before: CheckExplanation | None
    after: CheckExplanation | None
    key_change: KeyChange
    changes: SupportChanges | None


def _compared(
    before: CheckExplanation | None, after: CheckExplanation | None
) -> UnitComparison:
    return UnitComparison(
        before=before,
        after=after,
        key_change=key_change(before, after),
        changes=support_changes(before, after),
    )


@final
@stateful
class Keys:
    session: Snapshot
    synced: Synced
    application: Application
    index_plan: IndexPlan | None = None

    @classmethod
    def at(
        cls,
        repo: Path,
        *,
        environment: EnvironmentVariables | None = None,
        open_application: Opener = Librarian.at,
    ) -> Keys | KeyingRefused | None:
        supplied = environment if environment is not None else os.environ
        match open_application(repo, environment=supplied):
            case None:
                return None
            case application:
                return cls.opened(application)

    @classmethod
    def opened(cls, application: Application) -> Keys | KeyingRefused:
        plan = application.build_index()
        _ = application.refresh()
        synced = application.graph.synced()
        match application.keys():
            case Snapshot() as snapshot:
                return cls(
                    session=keys.without_names(snapshot),
                    synced=synced,
                    application=application,
                    index_plan=plan,
                )
            case failed:
                return failed

    def refreshed(self) -> Keys | KeyingRefused:
        plan = self.application.build_index()
        _ = self.application.refresh()
        synced = self.application.graph.synced()
        match resync_paths(self.synced, after=synced):
            case FrozenOrderedSet() as changed:
                since = Since(session=self.session, changed=changed)
            case _:
                since = None
        match self.application.keys(since=since):
            case Snapshot() as snapshot:
                return Keys(
                    session=keys.without_names(snapshot),
                    synced=synced,
                    application=self.application,
                    index_plan=plan,
                )
            case failed:
                return failed

    def tree_run(
        self, *, profile: PytestProfile = TRACKED_PYTEST
    ) -> AbstractContextManager[TreeRun | Unrunnable]:
        return self.application.tree.run(self.session, profile=profile)

    @property
    def analysis(self) -> CheckAnalysis:
        return CheckAnalysis(keys=self)

    @property
    def pytest(self) -> PytestRunner:
        return PytestRunner(keys=self)

    @property
    def key_format(self) -> str:
        return self.session.pins.key_format

    @property
    def tree(self) -> FileTree:
        return self.session.tree

    @property
    def all_symbols(self) -> selection.Defines:
        return selection.all_symbols(self.tree)

    def symbols_in(self, file: File) -> FrozenList[symbols.Symbol] | Untracked:
        return self.session.symbols_in(file)

    def owner(self, file: File, *, line: int) -> symbols.Symbol | Untracked:
        return self.session.owner(file, line=line)

    def outcomes(
        self, wanted: Iterable[keys.Key]
    ) -> OrderedMapping[keys.Key, Noted | None]:
        return self.application.outcomes.noted(wanted)

    def outcome(self, key: keys.Key) -> Noted | None:
        return self.outcomes((key,)).get(key)

    def observe(self, key: keys.Key, *, observed: Observed) -> None:
        self.observe_all(FrozenOrderedDict(((key, observed),)))

    def observe_all(self, observed: OrderedMapping[keys.Key, Observed]) -> None:
        self.application.outcomes.put(observed)

    def unit_keys(
        self, units: Iterable[Unit], *, enforced: Iterable[RunnerProfile] = ()
    ) -> OrderedMapping[Unit, UnitKey]:
        keyed = keyed_units(units, snapshot=self.session)
        return _eligible(
            keyed.keys,
            blocked=self.analysis.restrictions(keyed, enforced=enforced),
        )

    def mutant_keys(
        self, units: Iterable[Unit], *, enforced: Iterable[RunnerProfile] = ()
    ) -> OrderedMapping[Unit, MutantKeys | Unkeyable]:
        keyed = keyed_units(units, snapshot=self.session)
        return _eligible(
            keyed_mutants(keyed, units=keyed.keys, pins=self.session.pins),
            blocked=self.analysis.restrictions(keyed, enforced=enforced),
        )

    def kept(
        self, keyed: OrderedMapping[Unit, MutantKeys]
    ) -> OrderedMapping[Unit, Kept | None]:
        noted = self.outcomes(
            key for keys in keyed.values() for key in keys.noted
        )
        rejected = self.application.outcomes.rejected_reads(
            key for keys in keyed.values() for key in keys.tests.values()
        )
        return FrozenOrderedDict(
            (unit, kept(keys, noted=noted, rejected=rejected))
            for unit, keys in keyed.items()
        )

    def observe_fates(
        self, fates: OrderedMapping[MutantKeys, Fate], *, commit: Commit
    ) -> None:
        self.observe_all(noting(fates, commit=commit))


@final
@stateful
class CheckAnalysis:
    keys: Keys

    def restrictions(
        self, keyed: Keyed, *, enforced: Iterable[RunnerProfile]
    ) -> OrderedMapping[Unit, AlwaysRuns]:
        return restrictions(
            keyed,
            snapshot=self.keys.session,
            plan=self.keys.index_plan,
            enforced=FrozenOrderedSet(enforced),
        )

    def static_unit_keys(
        self, units: Iterable[Unit]
    ) -> FrozenOrderedDict[Unit, UnitKey]:
        return unit_keys(FrozenList(units), snapshot=self.keys.session)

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
        self, units: Iterable[Unit], *, enforced: Iterable[RunnerProfile] = ()
    ) -> OrderedMapping[Unit, CheckExplanation]:
        requested = FrozenList(units)
        if not requested:
            return FrozenOrderedDict()
        plan = explaining(requested, snapshot=self.keys.session)
        wanted = FrozenOrderedSet(plan.observation_keys())
        noted = (
            self.keys.outcomes(wanted)
            if wanted
            else FrozenOrderedDict[keys.Key, Noted | None]()
        )
        return explained(
            plan,
            noted=noted,
            rejected=self.keys.application.outcomes.rejected_reads(
                plan.test_keys()
            ),
            blocked=self.restrictions(plan.keyed, enforced=enforced),
        )

    def compare(
        self,
        after: Keys,
        *,
        units: Iterable[Unit | UnitPair],
        enforced: Iterable[RunnerProfile] = (),
    ) -> OrderedSequence[UnitComparison]:
        pairs = FrozenList(
            unit
            if isinstance(unit, UnitPair)
            else UnitPair(before=unit, after=unit)
            for unit in units
        )
        available = FrozenOrderedSet(enforced)
        before_explained = self.explain(
            (pair.before for pair in pairs if pair.before is not None),
            enforced=available,
        )
        after_explained = after.analysis.explain(
            (pair.after for pair in pairs if pair.after is not None),
            enforced=available,
        )
        return FrozenList(
            _compared(
                before_explained.get(pair.before)
                if pair.before is not None
                else None,
                after_explained.get(pair.after)
                if pair.after is not None
                else None,
            )
            for pair in pairs
        )


@final
@stateful
class PytestRunner:
    keys: Keys

    def run(
        self,
        arguments: Iterable[str],
        *,
        profile: PytestProfile = TRACKED_PYTEST,
    ) -> PytestResult | Unrunnable:
        return self.keys.application.tree.pytest(
            self.keys.session, arguments, profile=profile
        )

    def audited_outcomes(
        self, wanted: Iterable[keys.Key]
    ) -> OrderedMapping[keys.Key, Observed | None]:
        return FrozenOrderedDict(
            (
                key,
                note
                if (
                    isinstance(note, Observed)
                    and isinstance(note.outcome, Passed)
                    and note.evidence is Evidence.PYTEST_READS
                )
                else None,
            )
            for key, note in self.keys.outcomes(wanted).items()
        )

    def prepare_audit(
        self, units: Iterable[Unit], *, root: Path, directory: Path
    ) -> pytest_audit.PytestAudit:
        return pytest_audit.prepare(
            units, snapshot=self.keys.session, root=root, directory=directory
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
    session: Keys,
    units: Iterable[Unit],
    *,
    annotations: Annotations = NO_ANNOTATIONS,
) -> DependencyGraph:
    return dependency_graph(
        units, snapshot=session.session, annotations=annotations
    )
