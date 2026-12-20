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
from librarian.core.capabilities import language_capability
from librarian.core.codemap import (
    CodeMap,
    MapFile,
    code_edges,
    code_symbols,
    map_check,
    relationships,
)
from librarian.core.dependency_graph import (
    NO_ANNOTATIONS,
    Annotations,
    DependencyGraph,
    dependency_graph,
)
from librarian.core.diff import diff_symbols
from librarian.core.explanations import (
    UnitPair,
    explained,
    explaining,
    key_change,
    support_changes,
)
from librarian.core.graph import Impact
from librarian.core.keys import Snapshot
from librarian.core.mutants import kept, mutant_keys, noting
from librarian.core.reaches import unit_keys
from librarian.core.resync import Since, resync_paths
from librarian.core.tree import FileTree
from librarian.shell.application import Librarian
lazy from librarian.core.capabilities import LanguageCapability
lazy from librarian.core.explanations import (
    CheckExplanation,
    KeyChange,
    SupportChanges,
)
lazy from librarian.core.hermetic import TreeRun, Unrunnable
lazy from librarian.core.holds import Commit
lazy from librarian.core.indexers import IndexPlan
lazy from librarian.core.keys import KeyingRefused
lazy from librarian.core.mutants import Fate, Kept, MutantKeys
lazy from librarian.core.outcomes import Noted, Observed
lazy from librarian.core.reaches import UnitKey, Unkeyable
lazy from librarian.core.resync import Synced
lazy from librarian.core.sync import Refresh
lazy from librarian.core.tree import File, Untracked
lazy from librarian.core.units import Change, Mutation, Unit
lazy from librarian.shell.application import OutcomeStore, Tree
lazy from librarian.shell.process_environment import EnvironmentVariables


def mutations(changes: Iterable[Change]) -> OrderedSequence[Mutation]:
    return mutants.mutations(FrozenList(changes))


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

    def tree_run(self) -> AbstractContextManager[TreeRun | Unrunnable]:
        return self.application.tree.run(self.session)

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
        self, units: Iterable[Unit]
    ) -> FrozenOrderedDict[Unit, UnitKey]:
        return unit_keys(FrozenList(units), snapshot=self.session)

    def language_capability(self, unit: Unit) -> LanguageCapability:
        return language_capability(
            unit, snapshot=self.session, plan=self.index_plan
        )

    def explain(
        self, units: Iterable[Unit]
    ) -> OrderedMapping[Unit, CheckExplanation]:
        requested = FrozenList(units)
        if not requested:
            return FrozenOrderedDict()
        plan = explaining(requested, snapshot=self.session)
        wanted = FrozenOrderedSet(plan.observation_keys())
        noted = (
            self.outcomes(wanted)
            if wanted
            else FrozenOrderedDict[keys.Key, Noted | None]()
        )
        return explained(plan, noted=noted)

    def compare(
        self, after: Keys, *, units: Iterable[Unit | UnitPair]
    ) -> OrderedSequence[UnitComparison]:
        pairs = FrozenList(
            unit
            if isinstance(unit, UnitPair)
            else UnitPair(before=unit, after=unit)
            for unit in units
        )
        before_explained = self.explain(
            pair.before for pair in pairs if pair.before is not None
        )
        after_explained = after.explain(
            pair.after for pair in pairs if pair.after is not None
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

    def mutant_keys(
        self, units: Iterable[Unit]
    ) -> OrderedMapping[Unit, MutantKeys | Unkeyable]:
        return mutant_keys(FrozenList(units), snapshot=self.session)

    def kept(
        self, keyed: OrderedMapping[Unit, MutantKeys]
    ) -> OrderedMapping[Unit, Kept | None]:
        noted = self.outcomes(
            key for keys in keyed.values() for key in keys.noted
        )
        return FrozenOrderedDict(
            (unit, kept(keys, noted=noted)) for unit, keys in keyed.items()
        )

    def observe_fates(
        self, fates: OrderedMapping[MutantKeys, Fate], *, commit: Commit
    ) -> None:
        self.observe_all(noting(fates, commit=commit))


def dependencies(
    session: Keys,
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
    reusable: FrozenOrderedDict[keys.Key, Observed]


def verification_map(
    before: Keys,
    after: Keys,
    *,
    run: MapRun,
) -> CodeMap:
    comparisons = before.compare(after, units=run.units)
    previous = before.session
    current = after.session
    changes = diff_symbols(previous.graph.by_id, new=current.graph.by_id)
    paths = FrozenList(
        str(path)
        for path in sorted(
            previous.files.keys() | current.files.keys(), key=str
        )
        if previous.files.get(path) != current.files.get(path)
    )
    mapped = FrozenOrderedSet(str(change.symbol_id.path) for change in changes)
    checked = FrozenList(
        map_check(
            explanation,
            reusable=run.reusable.get(explanation.key)
            if isinstance(explanation.key, str)
            and current.pins.interpreter is not None
            else None,
            previous=comparison.before,
            changes=comparison.changes,
        )
        for comparison in comparisons
        if (explanation := comparison.after) is not None
    )
    graph = dependencies(
        after,
        (each.after.unit for each in comparisons if each.after is not None),
    )
    symbols_in_map = code_symbols(current.graph.symbols)
    return CodeMap(
        base=run.base,
        symbols=symbols_in_map,
        edges=FrozenList(
            code_edges(
                symbols_in_map,
                edges=(
                    edge
                    for edges in current.graph.uses.values()
                    for edge in edges
                ),
            )
        ),
        changes=changes,
        impact=Impact(reach=FrozenOrderedDict()),
        unmapped=FrozenList(path for path in paths if path not in mapped),
        relationships=FrozenList(relationships(graph)),
        changed_files=FrozenList(map(MapFile, paths)),
        verification=FrozenList()
        if checked
        else FrozenList(("The runner supplied no current checks.",)),
        checks=checked,
        files=FrozenList(current.files),
        packages=current.graph.packages,
    )
