from dataclasses import replace
from functools import partial, reduce
from time import monotonic
from typing import Protocol, final
lazy from collections.abc import Callable, Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import stateful
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core import execution, verification
from librarian.core.outcomes import Failed, NonDeterministic, Observed, Passed
from librarian.shell import pytest_audit
from librarian.shell.interfaces.library import Keys
lazy from librarian.core.hermetic import RunnerProfile
lazy from librarian.core.holds import Commit
lazy from librarian.core.keys import Key, Part
lazy from librarian.core.outcomes import Noted
lazy from librarian.core.units import Unit
lazy from librarian.shell.application import OutcomeStore


@final
@stateful
class Reply[S]:
    state: S
    completed: FrozenList[execution.Completion]
    audit: pytest_audit.PytestRun | None = None


class Driver[T, S](Protocol):
    def present(self, state: S, *, selection: execution.Selection[T]) -> S: ...

    def execute(
        self, state: S, *, selection: execution.Selection[T]
    ) -> Reply[S]: ...

    def recheck(self, state: S, *, keys: Keys) -> execution.Rechecked[S]: ...


@final
@stateful
class _Progress[S]:
    state: S
    reports: FrozenList[execution.Report] = FrozenList()
    audits: FrozenOrderedDict[str, pytest_audit.PytestRun] = FrozenOrderedDict()


def _advance[T, S](
    progress: _Progress[S],
    selection: execution.Selection[T],
    *,
    driver: Driver[T, S],
) -> _Progress[S]:
    state = driver.present(progress.state, selection=selection)
    if not selection.pending:
        return replace(progress, state=state)
    reply = driver.execute(state, selection=selection)
    report = execution.Report(
        check=selection.name,
        pending=selection.pending,
        completed=reply.completed,
    )
    return _Progress(
        state=reply.state,
        reports=progress.reports + FrozenList((report,)),
        audits=progress.audits
        | FrozenOrderedDict(((selection.name, reply.audit),))
        if reply.audit is not None
        else progress.audits,
    )


def _perform[T, S](
    selections: Iterable[execution.Selection[T]],
    *,
    initial: S,
    driver: Driver[T, S],
) -> _Progress[S]:
    advance = partial(_advance, driver=driver)
    return reduce(advance, selections, _Progress(state=initial))


def _finished[S, T](
    progress: _Progress[S],
    *,
    plan: verification.Plan,
    source: OutcomeStore,
    selections: OrderedSequence[execution.Selection[T]],
) -> execution.Run[S]:
    passed = all(
        isinstance(choice.result, Passed)
        for selection in selections
        for choice in selection.settled
    )
    errors = (
        FrozenList(
            _unconfirmed(
                plan,
                source=source,
                store=source,
                required=FrozenOrderedSet(),
                written=FrozenOrderedSet(),
            )
        )
        if passed
        else FrozenList[verification.Refusal]()
    )
    return execution.Run(
        state=progress.state,
        executions=FrozenList(plan.expected())
        if passed and not errors
        else None,
        refusals=errors,
    )


@final
@stateful
class _Publication:
    original: Keys
    current: Keys
    profiles: FrozenOrderedSet[RunnerProfile]
    store: OutcomeStore
    commit: Commit

    def _audit(
        self,
        report: execution.Report,
        *,
        run: pytest_audit.PytestRun,
        blocked: OrderedSet[Key],
    ) -> OrderedSet[Key]:
        if run.request.snapshot is not self.original.session:
            return FrozenOrderedSet()
        result = pytest_audit.assess(
            run,
            snapshot=self.current.session,
            plan=self.current.index_plan,
            enforced=self.profiles,
        )
        tests = report.tests()
        rejected = self.store.rejected_reads(tests.values())

        def selected_test(unit: Unit, proof: pytest_audit.AuditedUnit) -> bool:
            key = tests.get(unit)
            if key is None or key != proof.key or key in rejected:
                return False
            return (
                key not in blocked
                or proof.status is not pytest_audit.AuditStatus.REUSABLE
            )

        selected = FrozenOrderedDict(
            (unit, proof)
            for unit, proof in result.units.items()
            if selected_test(unit, proof)
        )
        pytest_audit.publish(
            replace(result, units=selected),
            store=self.store,
            commit=self.commit,
        )
        return FrozenOrderedSet(
            proof.key
            for proof in selected.values()
            if isinstance(proof.key, str)
            and proof.status is pytest_audit.AuditStatus.REUSABLE
        )

    def _blocked(self, keys: OrderedSet[Key]) -> OrderedSet[Key]:
        if not keys or self.store is self.original.application.outcomes:
            return FrozenOrderedSet()
        source = self.original.application.outcomes
        conflicting = FrozenOrderedSet(
            key for key, note in source.noted(keys).items() if _conflicts(note)
        )
        return conflicting | source.rejected_reads(keys)

    def finish[S](
        self,
        progress: _Progress[S],
        *,
        accepted: execution.Evidence,
        plan: verification.Plan,
    ) -> execution.Run[S]:
        required = FrozenOrderedSet(
            item.key
            for report in progress.reports
            for item in report.pending
            if item.key is not None
        )
        blocked = self._blocked(required)
        observed = FrozenOrderedDict(
            (key, value)
            for key, value in accepted.observed.items()
            if key not in blocked
        )
        if observed:
            self.store.put(observed)
        excluded = (
            FrozenOrderedSet(
                key
                for report in progress.reports
                for key in report.unsuccessful()
            )
            | blocked
        )
        audited = FrozenOrderedSet(
            key
            for report in progress.reports
            if not accepted.refusals
            and (run := progress.audits.get(report.check)) is not None
            for key in self._audit(report, run=run, blocked=excluded)
        )
        written = FrozenOrderedSet(observed) | audited
        errors = (
            FrozenList(
                _unconfirmed(
                    plan,
                    source=self.original.application.outcomes,
                    store=self.store,
                    required=required,
                    written=written,
                )
            )
            if accepted.executions is not None
            else accepted.refusals
        )
        return execution.Run(
            state=progress.state,
            written=written,
            refusals=errors,
            executions=None if errors else accepted.executions,
        )


def _conflicts(note: Noted | None) -> bool:
    match note:
        case NonDeterministic() | Observed(outcome=Failed()):
            return True
        case _:
            return False


def _unconfirmed(
    plan: verification.Plan,
    *,
    source: OutcomeStore,
    store: OutcomeStore,
    required: OrderedSet[Key],
    written: OrderedSet[Key],
) -> Iterator[verification.Refusal]:
    keys = FrozenOrderedSet(plan.keys())
    if not keys:
        return
    source_notes = source.noted(keys)
    shared = store is source
    destination = source_notes if shared else store.noted(required)
    audited = FrozenOrderedSet(plan.audited_keys()) & required
    rejected = (
        source.rejected_reads(audited)
        if not shared and audited
        else FrozenOrderedSet[Key]()
    )

    def confirmed(item: verification.Planned, *, key: Key) -> bool:
        if key not in required:
            return verification.confirmed(item, noted=source_notes)
        if key not in written or key in rejected:
            return False
        if not shared and _conflicts(source_notes.get(key)):
            return False
        return verification.confirmed(item, noted=destination)

    yield from (
        verification.Refusal(
            check=name,
            scope=item.scope,
            reason="missing, contradictory or unaudited evidence after execution",
        )
        for name, work in plan.checks.items()
        for item in work
        if item.key is not None and not confirmed(item, key=item.key)
    )


@final
@stateful
class Checks:
    keys: Keys
    clock: Callable[[], float] = monotonic

    def prepare[T](
        self,
        definitions: OrderedMapping[str, execution.Definition[T]],
        *,
        part: Part,
        enforced: Iterable[RunnerProfile] = (),
    ) -> execution.Program[T]:
        requests = FrozenOrderedDict(
            (name, entry.request) for name, entry in definitions.items()
        )
        profiles = FrozenOrderedSet(enforced)
        return execution.Program(
            plan=self.keys.plan(requests, part=part, enforced=profiles),
            checks=FrozenOrderedDict(
                (name, entry.check) for name, entry in definitions.items()
            ),
            snapshot=self.keys.session,
            enforced=profiles,
        )

    def verify[T](
        self,
        program: execution.Program[T],
        *,
        proof: verification.Verify,
    ) -> execution.Inspection[T]:
        if refused := program.refused(self.keys.session):
            return execution.Inspection(refusals=refused)
        choices = self.keys.decisions(program.plan, purpose=proof)
        return execution.Inspection(
            selections=FrozenList(
                execution.selected(program, decisions=choices)
            )
        )

    def execute[T, S](
        self,
        program: execution.Program[T],
        *,
        initial: S,
        driver: Driver[T, S],
        store: OutcomeStore | None = None,
    ) -> execution.Run[S]:
        if refused := program.refused(self.keys.session):
            return execution.Run(state=initial, refusals=refused)
        decisions = self.keys.decisions(
            program.plan, purpose=verification.Execute()
        )
        selections = FrozenList(
            execution.selected(program, decisions=decisions)
        )
        progress = _perform(
            selections,
            initial=initial,
            driver=driver,
        )
        if not progress.reports:
            return _finished(
                progress,
                plan=program.plan,
                selections=selections,
                source=self.keys.application.outcomes,
            )
        started = self.clock()
        refreshed = self.keys.refreshed()
        seconds = self.clock() - started
        match refreshed:
            case Keys():
                pass
            case failed:
                return execution.Run(
                    state=progress.state,
                    refresh_seconds=seconds,
                    refusals=execution.problem(
                        f"cannot refresh the verification graph: {failed}"
                    ),
                )
        rechecked = driver.recheck(progress.state, keys=refreshed)
        if rechecked.requests is None:
            return execution.Run(
                state=rechecked.state,
                refresh_seconds=seconds,
                refusals=execution.problem(
                    "verification inputs were unavailable during recheck"
                ),
            )
        current = refreshed.plan(
            rechecked.requests,
            part=program.plan.part,
            enforced=program.enforced,
        )
        accepted = execution.accepted(
            program.plan,
            current=current,
            commit=rechecked.commit,
            selections=selections,
            reports=progress.reports,
        )
        publication = _Publication(
            original=self.keys,
            current=refreshed,
            profiles=program.enforced,
            store=store
            if store is not None
            else self.keys.application.outcomes,
            commit=rechecked.commit,
        )
        result = publication.finish(
            replace(progress, state=rechecked.state),
            accepted=accepted,
            plan=program.plan,
        )
        return replace(result, refresh_seconds=seconds)
