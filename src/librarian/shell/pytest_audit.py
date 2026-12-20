from enum import StrEnum, auto
from itertools import chain
from typing import final, override
lazy from collections.abc import Iterable
lazy from pathlib import Path

from pydantic import ValidationError
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.files import read_bytes
from std.record import record
from std.result import Ok, catching
lazy from std.collections import OrderedSet

from librarian.core.grouping import group
from librarian.core.outcomes import Evidence, Observed, Passed
from librarian.core.reaches import keyed_units
from librarian.core.read_audit import uncovered
from librarian.core.units import Check, Recorded, TestCase, Tool, Unit
from librarian.shell.pytest_audit_trail import (
    READ_TRAIL,
    TEST_RESULTS,
    AuditGap,
    CaseResult,
    ReadTrail,
)
from librarian.shell.runtime import run
lazy from librarian.core.holds import Commit
lazy from librarian.core.keys import Snapshot
lazy from librarian.core.reaches import Keyed, UnitKey
lazy from librarian.core.symbols import SymbolId
lazy from librarian.core.tree import RepoPath
lazy from librarian.shell.application import OutcomeStore
lazy from librarian.shell.pytest_audit_trail import Case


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
class PytestRun:
    root: Path
    trail: Path
    session: str
    status: int


def _load(execution: PytestRun) -> ReadTrail:
    data = run(read_bytes(execution.trail))
    if isinstance(data, Ok):
        parsed = catching(ValidationError)(READ_TRAIL.validate_json)(data.value)
        if (
            isinstance(parsed, Ok)
            and parsed.value.root == str(execution.root)
            and parsed.value.session == execution.session
            and parsed.value.status == execution.status
        ):
            return parsed.value
    return ReadTrail(
        version=1,
        root=str(execution.root),
        session=execution.session,
        status=execution.status,
        cases=FrozenList(),
        reads=FrozenList(),
        gaps=FrozenList((AuditGap.TRAIL_UNAVAILABLE,)),
    )


def _status(cases: OrderedSet[Case], *, trail: ReadTrail) -> AuditStatus:
    if any(case.result is CaseResult.FAILED for case in cases):
        return AuditStatus.FAILED
    if (
        trail.status in TEST_RESULTS
        and not trail.gaps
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
    snapshot: Snapshot

    def test(
        self, unit: Unit, *, identity: SymbolId, key: UnitKey
    ) -> AuditedUnit:
        inputs = self.keyed.found.get(unit)
        if not isinstance(key, str) or not isinstance(inputs, FrozenList):
            return AuditedUnit(key=key, status=AuditStatus.UNKEYABLE)
        opened = chain(self.opened.get(None, ()), self.opened.get(identity, ()))
        if missing := uncovered(opened, inputs=inputs, snapshot=self.snapshot):
            return AuditedUnit(
                key=key, status=AuditStatus.UNDECLARED_READS, undeclared=missing
            )
        if any(
            gap in self.trail.gaps
            for gap in (
                AuditGap.SUBPROCESS,
                AuditGap.NATIVE_IO,
                AuditGap.UNRESOLVED_PATH,
                AuditGap.CONCURRENT_IO,
            )
        ):
            return AuditedUnit(key=key, status=AuditStatus.UNRESOLVED_READS)
        status = _status(
            self.cases.get(identity, FrozenOrderedSet()), trail=self.trail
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


def assess(
    units: Iterable[Unit],
    *,
    snapshot: Snapshot,
    execution: PytestRun,
) -> AuditResult:
    report = _load(execution)
    identities = FrozenOrderedDict(
        (unit, identity)
        for unit in units
        if (identity := _identity(unit)) is not None
    )
    evidence = _Evidence(
        trail=report,
        keyed=keyed_units(identities, snapshot=snapshot),
        cases=FrozenOrderedDict.of(
            group((case.test, case) for case in report.cases)
        ),
        opened=FrozenOrderedDict.of(
            group((read.test, read.path) for read in report.reads)
        ),
        snapshot=snapshot,
    )
    return AuditResult(
        units=FrozenOrderedDict(
            (unit, evidence.test(unit, identity=identity, key=key))
            for unit, key in evidence.keyed.keys.items()
            if (identity := identities.get(unit)) is not None
        ),
        gaps=report.gaps,
    )


def publish(
    result: AuditResult, *, store: OutcomeStore, commit: Commit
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
        FrozenOrderedDict(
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
