import os
from contextlib import AbstractContextManager
from functools import partial
from typing import Protocol, final
lazy from collections.abc import Callable, Iterable
lazy from pathlib import Path

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.record import stateful

from librarian.core import keys, mutants, selection, symbols
from librarian.core.declarations import AlwaysRuns
from librarian.core.hermetic import TRACKED_PYTEST
from librarian.core.keys import Snapshot
from librarian.core.mutants import kept, mutant_keys, noting
from librarian.core.reaches import execution_required, unit_keys
from librarian.core.resync import Since, resync_paths
from librarian.core.tree import FileTree
from librarian.shell.application import Librarian
lazy from librarian.core.hermetic import (
    PytestProfile,
    PytestResult,
    RunnerProfile,
    TreeRun,
    Unrunnable,
)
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
lazy from librarian.shell.application import OutcomeStore
lazy from librarian.shell.process_environment import EnvironmentVariables


def mutations(changes: Iterable[Change]) -> OrderedSequence[Mutation]:
    return mutants.mutations(FrozenList(changes))


def _eligible[V](
    units: Iterable[Unit],
    *,
    enforced: Iterable[RunnerProfile],
    key: Callable[[Iterable[Unit]], OrderedMapping[Unit, V]],
) -> OrderedMapping[Unit, V | AlwaysRuns]:
    available = FrozenOrderedSet(enforced)
    decisions = FrozenOrderedDict(
        (unit, execution_required(unit.check, enforced=available))
        for unit in FrozenOrderedSet(units)
    )
    eligible = FrozenList(
        unit for unit, blocked in decisions.items() if blocked is None
    )
    keyed = key(eligible) if eligible else FrozenOrderedDict[Unit, V]()
    return FrozenOrderedDict[Unit, V | AlwaysRuns](
        (unit, found)
        for unit, blocked in decisions.items()
        if (found := blocked if blocked is not None else keyed.get(unit))
        is not None
    )


class SyncedGraph(Protocol):
    def synced(self) -> Synced: ...


class Tree(Protocol):
    def run(
        self, *, profile: PytestProfile
    ) -> AbstractContextManager[TreeRun | Unrunnable]: ...

    def pytest(
        self, arguments: Iterable[str], *, profile: PytestProfile
    ) -> PytestResult | Unrunnable: ...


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
@stateful
class Keys:
    session: Snapshot
    synced: Synced
    application: Application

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
        _ = application.build_index()
        _ = application.refresh()
        synced = application.graph.synced()
        match application.keys():
            case Snapshot() as snapshot:
                return cls(
                    session=snapshot, synced=synced, application=application
                )
            case failed:
                return failed

    def refreshed(self) -> Keys | KeyingRefused:
        _ = self.application.build_index()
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
                    session=snapshot,
                    synced=synced,
                    application=self.application,
                )
            case failed:
                return failed

    def tree_run(
        self, *, profile: PytestProfile = TRACKED_PYTEST
    ) -> AbstractContextManager[TreeRun | Unrunnable]:
        return self.application.tree.run(profile=profile)

    def run_pytest(
        self,
        arguments: Iterable[str],
        *,
        profile: PytestProfile = TRACKED_PYTEST,
    ) -> PytestResult | Unrunnable:
        return self.application.tree.pytest(arguments, profile=profile)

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
        return _eligible(units, enforced=enforced, key=self.static_unit_keys)

    def static_unit_keys(
        self, units: Iterable[Unit]
    ) -> FrozenOrderedDict[Unit, UnitKey]:
        return unit_keys(FrozenList(units), snapshot=self.session)

    def mutant_keys(
        self, units: Iterable[Unit], *, enforced: Iterable[RunnerProfile] = ()
    ) -> OrderedMapping[Unit, MutantKeys | Unkeyable]:
        return _eligible(
            units,
            enforced=enforced,
            key=partial(mutant_keys, snapshot=self.session),
        )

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
