from typing import final
lazy from collections.abc import Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
)
from std.consumers import duplicated
from std.record import record, stateful
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core import verification
from librarian.core.outcomes import Observed, Passed
from librarian.core.units import Mutant, NamedTest, TestCase
lazy from librarian.core.hermetic import RunnerProfile
lazy from librarian.core.holds import Commit
lazy from librarian.core.keys import Key, Snapshot
lazy from librarian.core.outcomes import Outcome
lazy from librarian.core.receipts import Coverage
lazy from librarian.core.units import Unit
lazy from librarian.core.verification import (
    Decision,
    LocalBinding,
    Plan,
    Planned,
    Refusal,
    ScopeName,
)


@final
@stateful
class Definition[T]:
    check: T
    request: verification.Request


@final
@stateful
class Program[T]:
    plan: Plan
    checks: FrozenOrderedDict[str, T]
    snapshot: Snapshot
    enforced: FrozenOrderedSet[RunnerProfile]

    def refused(self, snapshot: Snapshot) -> FrozenList[Refusal]:
        if self.snapshot is not snapshot:
            return problem(
                "check definitions were prepared on a different snapshot"
            )
        if FrozenList.of(self.plan.checks) != FrozenList.of(self.checks):
            return problem("check definitions differ from the plan")
        return self.plan.refusals


def problem(reason: str) -> FrozenList[Refusal]:
    return FrozenList(
        verification.Refusal(
            check=".", scope=verification.ScopeName("."), reason=reason
        )
    )


@final
@stateful
class Selection[T]:
    name: str
    check: T
    settled: FrozenList[Decision]
    pending: FrozenList[Planned]


def audit_units(
    work: OrderedSequence[Planned],
) -> OrderedMapping[Unit, Key]:
    return FrozenOrderedDict.of_pairs(
        (item.unit, item.key)
        for item in work
        if item.key is not None and isinstance(item.unit.subject, TestCase)
    )


def selected[T](
    program: Program[T],
    *,
    decisions: OrderedMapping[str, FrozenList[Decision]],
) -> Iterator[Selection[T]]:
    for name, check in program.checks.items():
        choices = decisions.get(name, FrozenList())
        yield Selection(
            name=name,
            check=check,
            settled=FrozenList.of(
                choice
                for choice in choices
                if not isinstance(choice.result, verification.Execute)
            ),
            pending=FrozenList.of(
                choice.item
                for choice in choices
                if isinstance(choice.result, verification.Execute)
            ),
        )


@final
@record
class Completion:
    scope: ScopeName
    outcome: Outcome | None
    local: LocalBinding | None = None


@final
@record
class Report:
    check: str
    pending: FrozenList[Planned]
    completed: FrozenList[Completion]

    def problems(self) -> Iterator[Refusal]:
        expected = FrozenOrderedSet.of(item.scope for item in self.pending)
        given = FrozenList.of(item.scope for item in self.completed)
        repeated = given ^ duplicated(at_most=1)
        received = FrozenOrderedSet.of(given)
        for reason, scopes in (
            ("scope was reported more than once", repeated),
            ("scope was not requested", received - expected),
            ("scope has no result", expected - received),
        ):
            yield from (
                verification.Refusal(
                    check=self.check, scope=scope, reason=reason
                )
                for scope in scopes
            )

    def tests(self) -> OrderedMapping[Unit, Key]:
        return audit_units(self.pending)

    def declined(self) -> Iterator[Refusal]:
        return (
            verification.Refusal(
                check=self.check,
                scope=done.scope,
                reason="execution returned no outcome",
            )
            for done in self.completed
            if done.outcome is None
        )

    def unsuccessful(self) -> Iterator[Key]:
        passed = FrozenOrderedSet.of(
            done.scope
            for done in self.completed
            if isinstance(done.outcome, Passed)
        )
        return (
            item.key
            for item in self.pending
            if item.key is not None and item.scope not in passed
        )

    def observed(
        self,
        *,
        current: Plan,
        commit: Commit,
    ) -> Iterator[tuple[Key, Observed]]:
        after = FrozenOrderedDict.of_pairs(
            (item.scope, item)
            for item in current.checks.get(self.check, FrozenList())
        )
        outcomes = FrozenOrderedDict.of_pairs(
            (done.scope, done.outcome) for done in self.completed
        )
        for item in self.pending:
            match item.unit.subject:
                case TestCase() | NamedTest() | Mutant():
                    continue
                case _:
                    if item.key is None or after.get(item.scope) != item:
                        continue
            if result := outcomes.get(item.scope):
                yield item.key, Observed(outcome=result, commit=commit)


@final
@record
class Evidence:
    auditable: FrozenOrderedSet[Key] = FrozenOrderedSet()
    observed: FrozenOrderedDict[Key, Observed] = FrozenOrderedDict()
    coverage: Coverage | None = None
    refusals: FrozenList[Refusal] = FrozenList()


def _unambiguous(
    entries: OrderedSequence[tuple[Key, Observed]],
) -> Iterator[tuple[Key, Observed]]:
    outcomes = FrozenOrderedDict.of_pairs(entries)
    conflicts = FrozenOrderedSet.of(
        key for key, outcome in entries if outcomes.get(key) != outcome
    )
    return (
        (key, outcome)
        for key, outcome in outcomes.items()
        if key not in conflicts
    )


def _passed[T](
    selections: OrderedSequence[Selection[T]],
    *,
    reports: OrderedSequence[Report],
) -> bool:
    return all(
        isinstance(choice.result, Passed)
        for selection in selections
        for choice in selection.settled
    ) and all(
        isinstance(done.outcome, Passed)
        for report in reports
        for done in report.completed
    )


def accepted[T, S](
    plan: Plan,
    *,
    current: Plan,
    rechecked: Rechecked[S],
    selections: OrderedSequence[Selection[T]],
    reports: OrderedSequence[Report],
) -> Evidence:
    errors = FrozenList.of(
        problem for report in reports for problem in report.problems()
    )
    if plan.part != current.part:
        return Evidence(
            refusals=problem("the selected part changed during execution")
        )
    if errors or plan.refusals or current.refusals:
        return Evidence(refusals=plan.refusals + current.refusals + errors)
    if problem_found := _local_problem(
        reports, plan=plan, local=rechecked.local
    ):
        return Evidence(refusals=problem(problem_found))
    entries = FrozenList.of(
        entry
        for report in reports
        for entry in report.observed(current=current, commit=rechecked.commit)
    )
    changed = (
        problem("the verification plan changed during execution")
        if plan != current
        or FrozenList.of(plan.checks) != FrozenList.of(current.checks)
        else FrozenList[verification.Refusal]()
    )
    refused = changed + FrozenList.of(
        reason for report in reports for reason in report.declined()
    )
    complete = not refused and _passed(selections, reports=reports)
    return Evidence(
        auditable=FrozenOrderedSet()
        if changed
        else FrozenOrderedSet.of(plan.audited_keys()),
        observed=FrozenOrderedDict.of_pairs(_unambiguous(entries)),
        coverage=plan.coverage(local=rechecked.local) if complete else None,
        refusals=refused,
    )


def _local_problem(
    reports: OrderedSequence[Report],
    *,
    plan: Plan,
    local: OrderedMapping[str, LocalBinding],
) -> str | None:
    observed = FrozenOrderedSet.of(
        report.check
        for report in reports
        if any(done.local is not None for done in report.completed)
    )
    if observed != FrozenOrderedSet.of(local):
        return "checkout evidence changed during execution"
    for report in reports:
        match local.get(report.check):
            case None:
                continue
            case binding:
                pass
        if any(done.local != binding for done in report.completed):
            return "checkout evidence changed during execution"
        if report.pending != plan.checks.get(report.check) or any(
            item.key is not None for item in report.pending
        ):
            return "checkout evidence requires the entire unshared check"
    return None


@final
@stateful
class Inspection[T]:
    selections: FrozenList[Selection[T]] = FrozenList()
    refusals: FrozenList[Refusal] = FrozenList()


@final
@stateful
class Rechecked[S]:
    state: S
    requests: FrozenOrderedDict[str, verification.Request] | None
    commit: Commit
    local: OrderedMapping[str, LocalBinding] = verification.NO_LOCAL_BINDINGS


@final
@stateful
class Run[S]:
    state: S
    refresh_seconds: float | None = None
    written: FrozenOrderedSet[Key] = FrozenOrderedSet()
    coverage: Coverage | None = None
    refusals: FrozenList[Refusal] = FrozenList()
