from enum import StrEnum, auto
from itertools import chain
from secrets import token_hex
from typing import final, override
lazy from collections.abc import Iterable, Iterator
lazy from pathlib import Path

import std.files
from std.codec import decode, encode
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.consumers import related
from std.files import File
from std.record import record
from std.result import Ok, raised
lazy from std.collections import OrderedSet

from librarian.core.capabilities import restrictions
from librarian.core.declared_reads import Reach
from librarian.core.holds import Read
from librarian.core.outcomes import Evidence, Observed, Passed
from librarian.core.probes import Presence, lookup_presences
lazy from librarian.core.probes import Lookup
from librarian.core.reaches import ReadAnalysis
from librarian.core.read_audit import source_paths, uncovered
from librarian.core.settings import LOCKFILES
from librarian.core.tree import DEPENDENCIES
from librarian.core.units import Check, Recorded, TestCase, Tool, Unit
from librarian.shell.pytest_audit_trail import (
    AUDIT_INPUTS,
    READ_TRAIL,
    REPOSITORY,
    SESSION,
    TEST_RESULTS,
    TRAIL,
    AuditGap,
    AuditInputs,
    CaseResult,
    ReadTrail,
)
from librarian.shell.runtime import run
lazy from librarian.core.declarations import AlwaysRuns
lazy from librarian.core.hermetic import RunnerProfile
lazy from librarian.core.holds import Commit
lazy from librarian.core.indexers import IndexPlan
lazy from librarian.core.keys import Snapshot
lazy from librarian.core.reaches import Keyed, UnitKey
lazy from librarian.core.symbols import SymbolId
lazy from librarian.core.tree import RepoPath
lazy from librarian.shell.pytest_audit_trail import Case
lazy from librarian.shell.results import OutcomeStore


class AuditStatus(StrEnum):
    REUSABLE = auto()
    INCOMPLETE = auto()
    UNKEYABLE = auto()
    UNDECLARED_READS = auto()
    UNRESOLVED_READS = auto()
    FAILED = auto()


@final
@record
class AuditedUnit:
    key: UnitKey
    status: AuditStatus
    undeclared: FrozenOrderedSet[RepoPath] = FrozenOrderedSet()

    @override
    def __str__(self) -> str:
        if not self.undeclared:
            return str(self.status)
        paths = ", ".join(map(str, self.undeclared))
        return (
            f"undeclared file reads at {paths}. Add paths to [tool.librarian]"
            " data or declare the reader in [tool.librarian.reads]."
            " Use [tool.librarian] always for tests that must run every time."
        )


@final
@record
class AuditResult:
    units: FrozenOrderedDict[Unit, AuditedUnit]
    gaps: FrozenList[AuditGap]


@final
@record
class PytestAudit:
    snapshot: Snapshot
    keyed: Keyed
    root: Path
    trail: Path
    session: str
    repository: Path | None = None

    @property
    def tracked(self) -> Path:
        found = self.repository
        return found if found is not None else self.root

    @property
    def environment(self) -> FrozenOrderedDict[str, str]:
        return FrozenOrderedDict(
            (TRAIL, str(self.trail)),
            (SESSION, self.session),
            (REPOSITORY, str(self.tracked)),
        )


def _absent(keyed: Keyed, *, snapshot: Snapshot) -> OrderedSet[RepoPath]:
    lookups = lookup_presences(
        (each for each in keyed.digests if not isinstance(each, Read)),
        snapshot=snapshot,
    )
    return FrozenOrderedSet.of(
        path
        for paths in lookups.values()
        for path, state in paths.items()
        if state is Presence.ABSENT and DEPENDENCIES not in path.parts[:1]
    )


def prepare(
    units: Iterable[Unit],
    *,
    snapshot: Snapshot,
    root: Path,
    directory: Path,
    repository: Path | None = None,
) -> PytestAudit:
    session = token_hex(16)
    trail = directory.absolute() / f"librarian-reads-{session}.json"
    analysis = ReadAnalysis(snapshot)
    keyed = analysis.key(unit for unit in units if _identity(unit) is not None)
    inputs = AuditInputs(
        session=session,
        files=FrozenList.of(snapshot.project_files.items()),
        absent=FrozenList.of(_absent(keyed, snapshot=snapshot)),
    )
    _ = raised(inputs >> encode(AUDIT_INPUTS) >> File(trail) > run)
    return PytestAudit(
        snapshot=snapshot,
        keyed=keyed,
        root=root.absolute(),
        trail=trail,
        session=session,
        repository=repository.absolute() if repository is not None else None,
    )


@final
@record
class PytestRun:
    request: PytestAudit
    status: int


def _load(execution: PytestRun) -> ReadTrail:
    request = execution.request
    match request.trail >> std.files.read >> decode(READ_TRAIL) > run:
        case Ok(trail) if (
            trail.root == str(request.tracked)
            and trail.session == request.session
            and trail.status == execution.status
        ):
            return trail
        case _:
            pass
    return ReadTrail(
        version=1,
        root=str(request.tracked),
        session=request.session,
        status=execution.status,
        cases=FrozenList(),
        reads=FrozenList(),
        gaps=FrozenList(AuditGap.TRAIL_UNAVAILABLE),
    )


def _locked(unit: Unit) -> bool:
    return any(
        LOCKFILES.get(path.name or "") is not None
        for path in unit.check.profile_files()
    )


def _status(
    cases: OrderedSet[Case],
    *,
    trail: ReadTrail,
    gaps: OrderedSet[AuditGap],
) -> AuditStatus:
    if any(case.result is CaseResult.FAILED for case in cases):
        return AuditStatus.FAILED
    if (
        trail.status in TEST_RESULTS
        and not gaps
        and cases
        and all(case.result is CaseResult.PASSED for case in cases)
    ):
        return AuditStatus.REUSABLE
    return AuditStatus.INCOMPLETE


@final
@record
class _Evidence:
    trail: ReadTrail
    keyed: Keyed
    cases: FrozenOrderedDict[SymbolId, FrozenOrderedSet[Case]]
    opened: FrozenOrderedDict[SymbolId | None, FrozenOrderedSet[RepoPath]]
    loaded: FrozenOrderedDict[Unit, FrozenOrderedSet[RepoPath]]
    snapshot: Snapshot
    blocked: FrozenOrderedDict[Unit, AlwaysRuns]

    def _read_by_modules(
        self,
        inputs: Iterable[Read | Lookup],
    ) -> Iterator[RepoPath]:
        if not self.imported:
            return
        sources = FrozenOrderedSet.of(source_paths(inputs, reach=self.reach))
        yield from (
            path
            for module, paths in self.imported.items()
            if module in sources
            for path in paths
        )

    def test(
        self,
        unit: Unit,
        *,
        identity: SymbolId,
        key: UnitKey,
    ) -> AuditedUnit:
        inputs = self.keyed.plan.found.get(unit)
        match key, inputs:
            case str(), FrozenList():
                pass
            case _:
                return AuditedUnit(key=key, status=AuditStatus.UNKEYABLE)
        if AuditGap.TRAIL_UNAVAILABLE in self.trail.gaps:
            return AuditedUnit(key=key, status=AuditStatus.INCOMPLETE)
        opened = chain(
            self.opened.get(None, ()),
            self.opened.get(identity, ()),
            self.loaded.get(unit, ()),
        )
        if missing := uncovered(opened, inputs=inputs, snapshot=self.snapshot):
            return AuditedUnit(
                key=key, status=AuditStatus.UNDECLARED_READS, undeclared=missing
            )
        found_identity = self.cases.get(identity, FrozenOrderedSet())
        own = chain.from_iterable(case.gaps for case in found_identity)
        covered = (
            FrozenOrderedSet(AuditGap.INSTALLED_READS)
            if _locked(unit)
            else FrozenOrderedSet[AuditGap]()
        )
        seen = FrozenOrderedSet.of(chain(self.trail.gaps, own)) - covered
        if any(
            gap in seen
            for gap in (
                AuditGap.SUBPROCESS,
                AuditGap.NATIVE_IO,
                AuditGap.NETWORK,
                AuditGap.UNRESOLVED_PATH,
                AuditGap.CONCURRENT_IO,
                AuditGap.INSTALLED_READS,
            )
        ):
            return AuditedUnit(key=key, status=AuditStatus.UNRESOLVED_READS)
        if blocked := self.blocked.get(unit):
            return AuditedUnit(key=blocked, status=AuditStatus.UNKEYABLE)
        status = _status(
            found_identity,
            trail=self.trail,
            gaps=FrozenOrderedSet.of(self.trail.gaps) - covered,
        )
        return AuditedUnit(key=key, status=status)


def _identity(unit: Unit) -> SymbolId | None:
    match unit:
        case Unit(
            check=Check(tool=Tool(name="pytest"), reach=Recorded()),
            subject=TestCase(test=test, case=None),
        ):
            return test.id
        case _:
            return None


def _loaded(
    trail: ReadTrail,
    *,
    keyed: Keyed,
    snapshot: Snapshot,
) -> Iterator[tuple[Unit, FrozenOrderedSet[RepoPath]]]:
    imported = (
        (read.module, read.path)
        for read in trail.reads
        if read.module is not None
    ) ^ related()
    if not imported:
        return
    reach = Reach(snapshot)
    yield from (
        (
            unit,
            FrozenOrderedSet.of(
                path
                for source in source_paths(inputs, reach=reach)
                for path in imported.get(source, ())
            ),
        )
        for unit, inputs in keyed.plan.found.items()
        if isinstance(inputs, FrozenList)
    )


def assess(
    execution: PytestRun,
    *,
    snapshot: Snapshot,
    plan: IndexPlan | None,
    enforced: Iterable[RunnerProfile],
) -> AuditResult:
    report = _load(execution)
    if (
        execution.request.snapshot != snapshot
        or AuditGap.SNAPSHOT_CHANGED in report.gaps
    ):
        return AuditResult(
            units=FrozenOrderedDict(),
            gaps=FrozenList(AuditGap.SNAPSHOT_CHANGED),
        )
    keyed = execution.request.keyed
    evidence = _Evidence(
        blocked=restrictions(
            keyed,
            snapshot=snapshot,
            plan=plan,
            enforced=FrozenOrderedSet.of(enforced),
        ),
        trail=report,
        keyed=keyed,
        cases=FrozenOrderedDict.of(
            ((case.test, case) for case in report.cases) ^ related()
        ),
        opened=FrozenOrderedDict.of(
            (
                (read.test, read.path)
                for read in report.reads
                if read.module is None
            )
            ^ related()
        ),
        loaded=FrozenOrderedDict.of_pairs(
            _loaded(report, keyed=keyed, snapshot=snapshot)
        ),
        imported=FrozenOrderedDict.of(
            (
                (read.module, read.path)
                for read in report.reads
                if read.module is not None
            )
            ^ related()
        ),
        reach=Reach(snapshot),
        snapshot=snapshot,
    )
    return AuditResult(
        units=FrozenOrderedDict.of_pairs(
            (unit, evidence.test(unit, identity=identity, key=key))
            for unit, key in evidence.keyed.keys.items()
            if (identity := _identity(unit)) is not None
        ),
        gaps=report.gaps,
    )


def publish(
    result: AuditResult,
    *,
    store: OutcomeStore,
    commit: Commit,
) -> None:
    store.reject_reads(
        unit.key
        for unit in result.units.values()
        if isinstance(unit.key, str)
        and unit.status
        in {
            AuditStatus.UNDECLARED_READS,
            AuditStatus.UNRESOLVED_READS,
            AuditStatus.FAILED,
        }
    )
    store.put(
        FrozenOrderedDict.of_pairs(
            (
                unit.key,
                Observed(
                    outcome=Passed(),
                    commit=commit,
                    evidence=Evidence.PYTEST_READS,
                ),
            )
            for unit in result.units.values()
            if isinstance(unit.key, str) and unit.status is AuditStatus.REUSABLE
        )
    )
