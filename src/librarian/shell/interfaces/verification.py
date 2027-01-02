from functools import partial, reduce
from time import monotonic
from typing import final
lazy from collections.abc import Callable, Iterable, Iterator
lazy from pathlib import Path, PurePosixPath

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, stateful, to
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core import execution, verification
from librarian.core.outcomes import Failed, NonDeterministic, Observed, Passed
from librarian.core.python_clean import (
    PythonCleanEvidence as PythonCleanEvidence,
)
from librarian.shell import pytest_audit
from librarian.shell.interfaces.library import Keys
from librarian.shell.pytest_audit import AuditResult
from librarian.shell.python_clean import ParserEnvironment as ParserEnvironment
from librarian.shell.python_clean import (
    PythonCleanDecision as PythonCleanDecision,
)
from librarian.shell.python_clean import (
    PythonCleanPlan as PythonCleanPlan,
)
from librarian.shell.python_clean import (
    PythonFeatureQuery as PythonFeatureQuery,
)
from librarian.shell.python_clean import (
    PythonScanCompletion as PythonScanCompletion,
)
from librarian.shell.python_clean import (
    PythonScanPolicy as PythonScanPolicy,
)
from librarian.shell.python_clean import (
    parser_environment as parser_environment,
)
lazy from librarian.core.hermetic import RunnerProfile
lazy from librarian.core.holds import Commit
lazy from librarian.core.keys import Key, Part
lazy from librarian.core.outcomes import Noted
lazy from librarian.core.units import Unit
lazy from librarian.shell.file_reads import DirectoryReads
lazy from librarian.shell.results import OutcomeStore


@final
@stateful
class Reply[S]:
    state: S
    completed: FrozenList[execution.Completion]
    audit: pytest_audit.PytestRun | None = None


def _unprepared[T, S](
    state: S,
    _: OrderedSequence[execution.Selection[T]],
    /,
) -> S:
    return state


@final
@stateful
class Driver[T, S]:
    present: Callable[[S, execution.Selection[T]], S]
    execute: Callable[[S, execution.Selection[T]], Reply[S]]
    recheck: Callable[[S, Keys], execution.Rechecked[S]]
    prepare: Callable[[S, OrderedSequence[execution.Selection[T]]], S] = (
        _unprepared
    )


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
    state = driver.present(progress.state, selection)
    if not selection.pending:
        return amend(progress, to(_Progress[S], state=state))
    reply = driver.execute(state, selection)
    report = execution.Report(
        check=selection.name,
        pending=selection.pending,
        completed=reply.completed,
    )
    return _Progress(
        state=reply.state,
        reports=progress.reports + FrozenList(report),
        audits=progress.audits
        | FrozenOrderedDict((selection.name, reply.audit))
        if reply.audit is not None
        else progress.audits,
    )


def _perform[T, S](
    selections: OrderedSequence[execution.Selection[T]],
    *,
    initial: S,
    driver: Driver[T, S],
) -> _Progress[S]:
    advance = partial(_advance, driver=driver)
    pending = FrozenList.of(each for each in selections if each.pending)
    prepared = driver.prepare(initial, pending)
    return reduce(advance, selections, _Progress(state=prepared))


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
    empty = FrozenOrderedSet[Key]()
    errors = (
        FrozenList.of(
            _unconfirmed(
                plan,
                source=source,
                store=source,
                required=empty,
                written=empty,
            )
        )
        if passed
        else FrozenList[verification.Refusal]()
    )
    return execution.Run(
        state=progress.state,
        coverage=plan.coverage() if passed and not errors else None,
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
    local: OrderedMapping[str, verification.LocalBinding]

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

        selected = FrozenOrderedDict.of_pairs(
            (unit, proof)
            for unit, proof in result.units.items()
            if selected_test(unit, proof)
        )
        pytest_audit.publish(
            amend(result, to(AuditResult, units=selected)),
            store=self.store,
            commit=self.commit,
        )
        return FrozenOrderedSet.of(
            proof.key
            for proof in selected.values()
            if isinstance(proof.key, str)
            and proof.status is pytest_audit.AuditStatus.REUSABLE
        )

    def _blocked(self, keys: OrderedSet[Key]) -> OrderedSet[Key]:
        if not keys or self.store is self.original.application.outcomes:
            return FrozenOrderedSet()
        source = self.original.application.outcomes
        conflicting = FrozenOrderedSet.of(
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
        required = FrozenOrderedSet.of(
            item.key
            for report in progress.reports
            for item in report.pending
            if item.key is not None
        )
        blocked = self._blocked(required)
        observed = FrozenOrderedDict.of_pairs(
            (key, value)
            for key, value in accepted.observed.items()
            if key not in blocked
        )
        if observed:
            self.store.put(observed)
        excluded = (
            FrozenOrderedSet.of(
                key
                for report in progress.reports
                for key in report.unsuccessful()
            )
            | blocked
        )
        audited = FrozenOrderedSet.of(
            key
            for report in progress.reports
            if accepted.auditable
            and (run := progress.audits.get(report.check)) is not None
            for key in self._audit(report, run=run, blocked=excluded)
        )
        written = FrozenOrderedSet.of(observed) | audited
        if accepted.coverage is None:
            return execution.Run(
                state=progress.state,
                written=written,
                refusals=accepted.refusals,
            )
        settled = plan.demoted(self._unreusable(plan, ran=required - excluded))
        errors = FrozenList.of(
            _unconfirmed(
                settled,
                source=self.original.application.outcomes,
                store=self.store,
                required=required,
                written=written,
            )
        )
        return execution.Run(
            state=progress.state,
            written=written,
            refusals=errors,
            coverage=None if errors else settled.coverage(local=self.local),
        )

    def _unreusable(
        self,
        plan: verification.Plan,
        *,
        ran: OrderedSet[Key],
    ) -> OrderedSet[Key]:
        audited = FrozenOrderedSet.of(plan.audited_keys()) & ran
        if not audited:
            return FrozenOrderedSet()
        source = self.original.application.outcomes
        return self.store.rejected_reads(audited) | source.rejected_reads(
            audited
        )


def _conflicts(note: Noted | None) -> bool:
    match note:
        case NonDeterministic() | Observed(outcome=Failed()):
            return True
        case _:
            return False


@final
@stateful
class _Confirmation:
    source: OrderedMapping[Key, Noted | None]
    destination: OrderedMapping[Key, Noted | None]
    required: OrderedSet[Key]
    missing: OrderedSet[Key]
    audited: OrderedSet[Key]
    rejected: OrderedSet[Key]

    def reason(self, item: verification.Planned, *, key: Key) -> str | None:
        if key in self.rejected:
            return "pytest rejected the recorded reads"
        if _conflicts(self.source.get(key)) or _conflicts(
            self.destination.get(key)
        ):
            return "contradictory observations prevent reuse"
        if key in self.missing:
            if key in self.audited:
                return "a reusable test needs a complete passing audit"
            return "no unambiguous outcome was written for the selected subject"
        noted = self.destination if key in self.required else self.source
        if verification.confirmed(item, noted=noted):
            return None
        return "the expected pass is unavailable after execution"


def _unconfirmed(
    plan: verification.Plan,
    *,
    source: OutcomeStore,
    store: OutcomeStore,
    required: OrderedSet[Key],
    written: OrderedSet[Key],
) -> Iterator[verification.Refusal]:
    keys = FrozenOrderedSet.of(plan.keys())
    if not keys:
        return
    source_notes = source.noted(keys)
    shared = store is source
    destination = source_notes if shared else store.noted(required)
    audited = FrozenOrderedSet.of(plan.audited_keys())
    denied = (
        store.rejected_reads(audited) if audited else FrozenOrderedSet[Key]()
    )
    rejected = (
        source.rejected_reads(audited)
        if not shared and audited
        else FrozenOrderedSet[Key]()
    )

    confirmation = _Confirmation(
        source=source_notes,
        destination=destination,
        required=required,
        missing=required - written,
        audited=audited,
        rejected=denied | rejected,
    )
    yield from (
        verification.Refusal(check=name, scope=item.scope, reason=error)
        for name, work in plan.checks.items()
        for item in work
        if item.key is not None
        and (error := confirmation.reason(item, key=item.key))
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
        requests = FrozenOrderedDict.of_pairs(
            (name, entry.request) for name, entry in definitions.items()
        )
        profiles = FrozenOrderedSet.of(enforced)
        return execution.Program(
            plan=self.keys.plan(requests, part=part, enforced=profiles),
            checks=FrozenOrderedDict.of_pairs(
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
            selections=FrozenList.of(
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
        selections = FrozenList.of(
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
        rechecked = driver.recheck(progress.state, refreshed)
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
            rechecked=rechecked,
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
            local=rechecked.local,
        )
        result = publication.finish(
            amend(progress, to(_Progress[S], state=rechecked.state)),
            accepted=accepted,
            plan=program.plan,
        )
        return amend(result, to(execution.Run[S], refresh_seconds=seconds))


def python_clean_plan(
    root: Path,
    *,
    files: OrderedMapping[PurePosixPath, str],
    policy: PythonScanPolicy,
    local: verification.LocalCheck | None,
    reads: DirectoryReads | None = None,
) -> PythonCleanPlan:
    return PythonCleanPlan(
        root,
        files=files,
        policy=policy,
        local=local,
        reads=reads,
    )
