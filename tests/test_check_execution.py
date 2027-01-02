from pathlib import Path
from typing import Final
lazy from collections.abc import Callable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
from std.result import raised
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core import execution, verification
from librarian.core.execution import Completion, Program
from librarian.core.hermetic import InputEffect, RunnerProfile, VersionedInput
from librarian.core.holds import Commit
from librarian.core.outcomes import Evidence, Observed, Passed
from librarian.core.receipts import Coverage
from librarian.core.units import InFile, Unit
from librarian.core.verification import Target
from librarian.shell.interfaces.library import Keys
from librarian.shell.interfaces.verification import Checks, Driver, Reply
from librarian.shell.pytest_audit import PytestAudit, PytestRun
from librarian.shell.pytest_audit_trail import (
    READ_TRAIL,
    AuditGap,
    Case,
    CaseResult,
    ReadTrail,
)
from tests import unit_plans
from tests.fakes import FakeApplication, FakeOutcomes
from tests.support import entry, repo_path, symbol
from tests.unit_plans import (
    CHECK_NAME,
    CHECK_PART,
    TEST_HELPER,
)
lazy from librarian.core.outcomes import Outcome


def _running() -> Keys:
    keys = unit_plans.profile_keys()
    assert keys.index_plan is not None
    application = FakeApplication(snapshot=keys.session, plan=keys.index_plan)
    return amend(keys, to(Keys, application=application))


def _definitions(
    requests: OrderedMapping[str, verification.Request],
) -> OrderedMapping[str, execution.Definition[str]]:
    return FrozenOrderedDict.of_pairs(
        (name, execution.Definition(check=f"invoke {name}", request=request))
        for name, request in requests.items()
    )


type _Events = FrozenList[str]
NO_GAPS: Final = FrozenList[AuditGap]()


def _driver(
    *,
    requests: OrderedMapping[str, verification.Request] | None,
    reply: OrderedSequence[execution.Completion] | None = None,
    audit: PytestRun | None = None,
    on_present: Callable[[], None] | None = None,
    local: OrderedMapping[
        str, verification.LocalBinding
    ] = verification.NO_LOCAL_BINDINGS,
) -> Driver[str, _Events]:
    def present(
        state: _Events,
        selection: execution.Selection[str],
        /,
    ) -> _Events:
        if on_present is not None:
            on_present()
        return state + FrozenList.of(
            f"read {entry.item.scope}" for entry in selection.settled
        )

    def execute(
        state: _Events,
        selection: execution.Selection[str],
        /,
    ) -> Reply[_Events]:
        completed = (
            FrozenList.of(reply)
            if reply is not None
            else FrozenList.of(
                execution.Completion(scope=item.scope, outcome=Passed())
                for item in selection.pending
            )
        )
        return Reply(
            state=state
            + FrozenList(
                selection.check,
                *(str(item.scope) for item in selection.pending),
            ),
            completed=completed,
            audit=audit,
        )

    def recheck(
        state: _Events,
        keys: Keys,
        /,
    ) -> execution.Rechecked[_Events]:
        assert keys.index_plan is not None
        return execution.Rechecked(
            state=state + FrozenList("refresh"),
            requests=FrozenOrderedDict.of(requests)
            if requests is not None
            else None,
            commit=Commit("after"),
            local=FrozenOrderedDict.of(local),
        )

    return Driver(present=present, execute=execute, recheck=recheck)


def _fresh_requests(keys: Keys) -> FrozenOrderedDict[str, verification.Request]:
    return FrozenOrderedDict((CHECK_NAME, unit_plans.file_scan(keys)))


def test_checkout_binding_must_survive_the_recheck_and_stays_private() -> None:
    keys = _running()
    requests = _fresh_requests(keys)
    session = Checks(keys=keys)
    program = session.prepare(_definitions(requests), part=CHECK_PART)
    binding = verification.LocalBinding("proof")
    local = FrozenOrderedDict[str, verification.LocalBinding]((
        CHECK_NAME,
        binding,
    ))
    reply = FrozenList(
        execution.Completion(
            scope=verification.ScopeName("."),
            outcome=Passed(),
            local=binding,
        )
    )
    store = FakeOutcomes()
    done = session.execute(
        program,
        initial=FrozenList[str](),
        store=store,
        driver=_driver(requests=requests, reply=reply, local=local),
    )
    assert done.coverage == program.plan.coverage(local=local)
    assert done.coverage is not None
    assert not done.coverage.bindings
    assert done.coverage.executions != program.plan.coverage().executions
    assert not done.written
    assert not done.refusals
    changed = session.execute(
        program,
        initial=FrozenList[str](),
        store=store,
        driver=_driver(requests=requests, reply=reply),
    )
    assert changed.coverage is None
    assert not changed.written
    assert changed.refusals == execution.problem(
        "checkout evidence changed during execution"
    )


def _file_targets(keys: Keys) -> Iterator[verification.Target]:
    scan = unit_plans.file_scan(keys)
    return (
        verification.Target(
            scope=verification.ScopeName(str(file.path)),
            unit=Unit(check=scan.check, subject=InFile(file=file)),
        )
        for file in scan.files
    )


def test_one_local_invocation_covers_all_files_with_the_same_proof() -> None:
    keys = _running()
    targets = FrozenList.of(_file_targets(keys))
    requests = FrozenOrderedDict[str, verification.Request]((
        CHECK_NAME,
        targets,
    ))
    session = Checks(keys=keys)
    program = session.prepare(_definitions(requests), part=CHECK_PART)
    proof = verification.LocalBinding("one invocation")
    local = FrozenOrderedDict[str, verification.LocalBinding]((
        CHECK_NAME,
        proof,
    ))
    reply = FrozenList.of(
        execution.Completion(scope=target.scope, outcome=Passed(), local=proof)
        for target in targets
    )

    def coverage(
        results: OrderedSequence[execution.Completion],
    ) -> Coverage | None:
        done = session.execute(
            program,
            initial=FrozenList[str](),
            store=FakeOutcomes(),
            driver=_driver(requests=requests, reply=results, local=local),
        )
        assert not done.written
        return done.coverage

    assert len(reply) > 1
    assert coverage(reply) == program.plan.coverage(local=local)
    first, *rest = reply
    assert coverage(FrozenList.of(rest)) is None
    for other in (None, verification.LocalBinding("other")):
        changed = amend(first, to(Completion, local=other))
        assert coverage(FrozenList(changed, *rest)) is None


def test_checkout_evidence_is_part_of_each_individual_execution() -> None:
    keys = _running()
    scan = unit_plans.file_scan(keys)
    requests = FrozenOrderedDict[str, verification.Request](
        (CHECK_NAME, scan), ("another", scan)
    )
    session = Checks(keys=keys)
    program = session.prepare(_definitions(requests), part=CHECK_PART)
    digest = verification.LocalBinding("inputs")
    original = FrozenOrderedDict[str, verification.LocalBinding]((
        CHECK_NAME,
        digest,
    ))
    receipt = program.plan.coverage(local=original)
    recorded = FrozenOrderedSet.of(receipt.executions)
    assert len(recorded) == 2

    def results(
        current: OrderedMapping[str, verification.LocalBinding],
    ) -> OrderedSequence[
        Outcome | verification.Execute | verification.Unproven
    ]:
        proof = verification.Verify(
            executions=recorded, local=FrozenOrderedDict.of(current)
        )
        checked = session.verify(program, proof=proof)
        return FrozenList.of(
            choice.result
            for selection in checked.selections
            for choice in selection.settled
        )

    changed = FrozenOrderedDict[str, verification.LocalBinding]((
        CHECK_NAME,
        verification.LocalBinding("changed"),
    ))
    unrelated = FrozenOrderedDict[str, verification.LocalBinding]((
        "another",
        digest,
    ))
    assert results(original) == (Passed(), Passed())
    assert results(verification.NO_LOCAL_BINDINGS) == (
        verification.Unproven(),
        Passed(),
    )
    assert results(changed) == (verification.Unproven(), Passed())
    assert results(unrelated) == (
        verification.Unproven(),
        verification.Unproven(),
    )


def test_execution_requests_one_scan_and_verification_has_no_executor() -> None:
    keys = _running()
    requests = _fresh_requests(keys)
    session = Checks(keys=keys)
    program = session.prepare(_definitions(requests), part=CHECK_PART)
    driver = _driver(requests=requests)
    for _ in range(2):
        done = session.execute(
            program, initial=FrozenList[str](), driver=driver
        )
        assert done.state == ("invoke scan", ".", "refresh")
        assert done.refresh_seconds is not None
        assert not done.refusals
        assert not done.written
        assert done.coverage == program.plan.coverage()
        assert done.coverage is not None
        proof = verification.Verify(
            executions=FrozenOrderedSet.of(done.coverage.executions)
        )
        [checked] = session.verify(program, proof=proof).selections
        assert not checked.pending
        [passed] = checked.settled
        assert passed.result == Passed()
    [unverified] = session.verify(
        program, proof=verification.Verify()
    ).selections
    [missing] = unverified.settled
    assert missing.result == verification.Unproven()


def test_only_requested_unchanged_outcomes_reach_the_selected_store() -> None:
    keys = _running()
    profile = unit_plans.runner_profile()
    requests = unit_plans.controlled_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    first, second, third, fourth = program.plan.keys()
    passed = Observed(outcome=Passed(), commit=Commit("before"))
    keys.observe_all(
        FrozenOrderedDict((first, passed), (second, unit_plans.failed()))
    )
    store = FakeOutcomes()
    done = session.execute(
        program,
        initial=FrozenList[str](),
        driver=_driver(requests=requests),
        store=store,
    )
    assert done.state == (
        "read left a.py",
        "read left b.py",
        "invoke scan",
        "right a.py",
        "right b.py",
        "refresh",
    )
    assert done.coverage is None
    assert done.written == FrozenOrderedSet(third, fourth)
    assert not any(keys.outcomes(done.written).values())
    assert all(store.noted(done.written).values())


def test_a_driver_prepares_every_pending_check_before_the_first_runs() -> None:
    keys = _running()
    profile = unit_plans.runner_profile()
    requests = unit_plans.controlled_requests(
        keys, profile
    ) | FrozenOrderedDict[str, verification.Request]((
        "another",
        unit_plans.file_scan(keys),
    ))
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )

    def prepare(
        state: _Events,
        pending: OrderedSequence[execution.Selection[str]],
        /,
    ) -> _Events:
        return state + FrozenList.of(f"prepare {each.name}" for each in pending)

    driver = amend(
        _driver(requests=requests),
        to(Driver[str, FrozenList[str]], prepare=prepare),
    )
    first = session.execute(program, initial=FrozenList[str](), driver=driver)
    assert first.state[:2] == FrozenList(
        f"prepare {CHECK_NAME}", "prepare another"
    )
    second = session.execute(program, initial=FrozenList[str](), driver=driver)
    assert FrozenList.of(
        event for event in second.state if event.startswith("prepare")
    ) == FrozenList("prepare another")


def test_a_reply_must_cover_exactly_the_scheduled_scopes_once() -> None:
    keys = _running()
    requests = _fresh_requests(keys)
    session = Checks(keys=keys)
    program = session.prepare(_definitions(requests), part=CHECK_PART)
    ok = execution.Completion(
        scope=verification.ScopeName("."), outcome=Passed()
    )
    other = amend(
        ok, to(Completion, scope=verification.ScopeName("not-planned"))
    )
    for items in ((), (ok, ok), (ok, other)):
        driver = _driver(requests=requests, reply=FrozenList.of(items))
        done = session.execute(
            program, initial=FrozenList[str](), driver=driver
        )
        assert done.refusals
        assert not done.written
        assert done.coverage is None


def test_changing_the_plan_or_failing_to_recheck_prevents_completion() -> None:
    keys = _running()
    requests = _fresh_requests(keys)
    session = Checks(keys=keys)
    program = session.prepare(_definitions(requests), part=CHECK_PART)
    changed = unit_plans.controlled_requests(keys, unit_plans.runner_profile())
    for after in (
        None,
        FrozenOrderedDict[str, verification.Request](),
        changed,
    ):
        done = session.execute(
            program, initial=FrozenList[str](), driver=_driver(requests=after)
        )
        assert not done.written
        assert done.coverage is None
        assert done.refusals


def test_missing_or_stale_check_bindings_call_no_driver() -> None:
    keys = _running()
    requests = _fresh_requests(keys)
    session = Checks(keys=keys)
    program = session.prepare(_definitions(requests), part=CHECK_PART)
    missing = amend(program, to(Program[str], checks=FrozenOrderedDict()))
    for current, bound in (
        (session, missing),
        (Checks(keys=_running()), program),
    ):
        done = current.execute(
            bound, initial=FrozenList[str](), driver=_driver(requests=requests)
        )
        assert done.refusals
        assert not done.state
        assert done.coverage is None
        assert current.verify(bound, proof=verification.Verify()).refusals


def test_the_generic_executor_cannot_certify_a_pytest_audit() -> None:
    keys = _running()
    profile = unit_plans.runner_profile()
    requests = unit_plans.pytest_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    done = session.execute(
        program, initial=FrozenList[str](), driver=_driver(requests=requests)
    )
    assert not done.written
    assert done.coverage is None
    assert any("passing audit" in issue.reason for issue in done.refusals)
    [checked] = session.verify(program, proof=verification.Verify()).selections
    [decision] = checked.settled
    assert decision.result == verification.Unproven()


def _trail(
    request: PytestAudit,
    *,
    result: CaseResult = CaseResult.PASSED,
    gaps: OrderedSequence[AuditGap] = NO_GAPS,
) -> bytes:
    trail = ReadTrail(
        version=1,
        root=str(request.root),
        session=request.session,
        status=int(result is CaseResult.FAILED),
        cases=FrozenList(
            Case(
                test=symbol(f"{TEST_HELPER}::test_plain"),
                result=result,
            )
        ),
        reads=FrozenList(),
        gaps=FrozenList.of(gaps),
    )
    return raised(READ_TRAIL.render(trail)).encode()


def _audited(
    keys: Keys,
    program: execution.Program[str],
    *,
    requests: OrderedMapping[str, verification.Request],
    directory: Path,
    gaps: OrderedSequence[AuditGap] = NO_GAPS,
) -> Driver[str, _Events]:
    audit_units = execution.audit_units(entry(program.plan.checks, CHECK_NAME))
    request = keys.pytest.prepare_audit(
        audit_units,
        root=directory,
        directory=directory,
    )
    _ = request.trail.write_bytes(_trail(request, gaps=gaps))
    return _driver(
        requests=requests, audit=PytestRun(request=request, status=0)
    )


def test_only_a_matching_audit_can_complete_a_reusable_test(
    tmp_path: Path,
) -> None:
    keys = _running()
    profile = unit_plans.runner_profile()
    requests = unit_plans.pytest_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    [key] = program.plan.keys()
    store = FakeOutcomes()
    driver = _audited(keys, program, requests=requests, directory=tmp_path)
    done = session.execute(
        program, initial=FrozenList[str](), driver=driver, store=store
    )
    assert done.coverage == program.plan.coverage()
    assert done.written == FrozenOrderedSet(key)
    assert not any(keys.outcomes(done.written).values())
    item_noted = entry(store.noted(done.written), key)
    assert verification.audited(item_noted) is not None


def test_a_rejected_audit_completes_the_run_without_a_reusable_pass(
    tmp_path: Path,
) -> None:
    keys = _running()
    profile = unit_plans.runner_profile()
    requests = unit_plans.pytest_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    [key] = program.plan.keys()
    store = FakeOutcomes()
    store.reject_reads((key,))
    driver = _audited(keys, program, requests=requests, directory=tmp_path)
    rejected = session.execute(
        program, initial=FrozenList[str](), driver=driver, store=store
    )
    coverage = rejected.coverage
    assert not rejected.refusals
    assert not rejected.written
    assert coverage == program.plan.coverage()
    assert coverage == program.plan.demoted(FrozenOrderedSet(key)).coverage()


def test_a_run_proves_a_test_to_a_checkout_that_knows_no_rejection() -> None:
    keys = _running()
    profile = unit_plans.runner_profile()
    requests = unit_plans.pytest_requests(keys, profile)
    program = Checks(keys=keys).prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    [key] = program.plan.keys()
    coverage = program.plan.demoted(FrozenOrderedSet(key)).coverage()
    proof = verification.Verify(
        executions=FrozenOrderedSet.of(coverage.executions)
    )
    (unproven, *_) = unit_plans.decisions(
        keys, program.plan, verification.Verify()
    )
    assert unproven.result == verification.Unproven()
    (proven, *_) = unit_plans.decisions(keys, program.plan, proof)
    assert proven.result == Passed()
    passed = Observed(outcome=Passed(), commit=Commit("before"))
    keys.observe_all(FrozenOrderedDict((key, passed)))
    keys.observe_all(FrozenOrderedDict((key, unit_plans.failed())))
    (contradicted, *_) = unit_plans.decisions(keys, program.plan, proof)
    assert contradicted.result == verification.Unproven()


LOCK: Final = "uv.lock"
INSTALLED_READS: Final = FrozenList(AuditGap.INSTALLED_READS)


def _written(
    keys: Keys,
    profile: RunnerProfile,
    *,
    directory: Path,
) -> OrderedSet[str]:
    requests = unit_plans.pytest_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    directory.mkdir()
    driver = _audited(
        keys,
        program,
        requests=requests,
        directory=directory,
        gaps=INSTALLED_READS,
    )
    done = session.execute(
        program,
        initial=FrozenList[str](),
        driver=driver,
        store=FakeOutcomes(),
    )
    assert not done.refusals
    return done.written


def test_reads_of_installed_libraries_need_a_lock_file_in_the_profile(
    tmp_path: Path,
) -> None:
    unlocked = unit_plans.runner_profile()
    locked = amend(
        unlocked,
        to(
            RunnerProfile,
            inputs=unlocked.inputs
            | FrozenOrderedDict((
                InputEffect.NATIVE_INPUTS,
                VersionedInput(files=FrozenOrderedSet(repo_path(LOCK))),
            )),
        ),
    )
    plain = unit_plans.profile_keys((LOCK, "version = 1\n"))
    assert plain.index_plan is not None
    application = FakeApplication(snapshot=plain.session, plan=plain.index_plan)
    keys = amend(plain, to(Keys, application=application))
    assert not _written(keys, unlocked, directory=tmp_path / "unlocked")
    assert _written(keys, locked, directory=tmp_path / "locked")


def test_a_test_with_a_rejected_audit_is_planned_to_run_every_time() -> None:
    keys = _running()
    profile = unit_plans.runner_profile()
    requests = unit_plans.pytest_requests(keys, profile)
    session = Checks(keys=keys)
    before = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    [key] = before.plan.keys()
    keys.application.outcomes.reject_reads((key,))
    after = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    assert not FrozenList.of(after.plan.keys())
    assert after.plan == before.plan.demoted(FrozenOrderedSet(key))
    [item] = entry(after.plan.checks, CHECK_NAME)
    assert item.required is verification.Requirement.TEST_AUDIT
    proof = verification.Verify(
        executions=FrozenOrderedSet.of(after.plan.coverage().executions)
    )
    (choice, *_) = unit_plans.decisions(keys, after.plan, proof)
    assert choice.result == Passed()


def test_conflicting_observations_cannot_count_as_a_completed_run() -> None:
    keys = _running()
    profile = unit_plans.runner_profile()
    requests = unit_plans.controlled_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    first, *_ = program.plan.keys()
    passed = Observed(outcome=Passed(), commit=Commit("before"))
    keys.observe_all(FrozenOrderedDict((first, passed)))
    keys.observe_all(FrozenOrderedDict((first, unit_plans.failed())))
    done = session.execute(
        program, initial=FrozenList[str](), driver=_driver(requests=requests)
    )
    assert done.coverage is None
    assert first in done.written
    (choice, *_) = unit_plans.decisions(
        keys, program.plan, verification.Verify()
    )
    assert choice.result == verification.Unproven()


def test_a_cached_part_never_opens_a_second_snapshot_or_calls_execute() -> None:
    keys = _running()
    profile = unit_plans.runner_profile()
    requests = unit_plans.controlled_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    passed = Observed(outcome=Passed(), commit=Commit("before"))
    planned = FrozenList.of(program.plan.keys())
    keys.observe_all(
        FrozenOrderedDict.of_pairs((key, passed) for key in planned)
    )
    done = session.execute(
        program, initial=FrozenList[str](), driver=_driver(requests=None)
    )
    assert done.coverage == program.plan.coverage()
    assert done.refresh_seconds is None
    assert not done.written
    assert done.state == (
        "read left a.py",
        "read left b.py",
        "read right a.py",
        "read right b.py",
    )


def test_a_private_destination_cannot_hide_a_shared_conflict() -> None:
    keys = _running()
    profile = unit_plans.runner_profile()
    requests = unit_plans.controlled_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    first, *_ = program.plan.keys()
    passed = Observed(outcome=Passed(), commit=Commit("before"))
    keys.observe_all(FrozenOrderedDict((first, passed)))
    keys.observe_all(FrozenOrderedDict((first, unit_plans.failed())))
    store = FakeOutcomes()
    done = session.execute(
        program,
        initial=FrozenList[str](),
        driver=_driver(requests=requests),
        store=store,
    )
    assert done.coverage is None
    assert done.refusals
    assert any("contradictory" in issue.reason for issue in done.refusals)
    assert first not in done.written
    assert store.noted((first,)).get(first) is None


def test_a_settled_pass_must_still_agree_after_the_other_checks() -> None:
    keys = _running()
    profile = unit_plans.runner_profile()
    requests = unit_plans.controlled_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    first, *_ = program.plan.keys()
    passed = Observed(outcome=Passed(), commit=Commit("before"))
    keys.observe_all(FrozenOrderedDict((first, passed)))

    def changed() -> None:
        keys.observe_all(FrozenOrderedDict((first, unit_plans.failed())))

    done = session.execute(
        program,
        initial=FrozenList[str](),
        driver=_driver(requests=requests, on_present=changed),
    )
    assert done.coverage is None
    assert done.refusals


def test_a_declined_result_names_the_scope_and_the_reason() -> None:
    keys = _running()
    requests = _fresh_requests(keys)
    session = Checks(keys=keys)
    program = session.prepare(_definitions(requests), part=CHECK_PART)
    declined = execution.Completion(
        scope=verification.ScopeName("."), outcome=None
    )
    driver = _driver(requests=requests, reply=FrozenList(declined))
    done = session.execute(
        program,
        initial=FrozenList[str](),
        driver=driver,
    )
    assert done.coverage is None
    [refusal] = done.refusals
    assert refusal.check == CHECK_NAME
    assert refusal.scope == declined.scope
    assert "outcome" in refusal.reason


def test_an_audit_cannot_publish_the_passing_half_of_a_contradiction(
    tmp_path: Path,
) -> None:
    keys = _running()
    profile = unit_plans.runner_profile()
    original = unit_plans.pytest_requests(keys, profile)
    match entry(original, CHECK_NAME):
        case [target]:
            other = amend(
                target, to(Target, scope=verification.ScopeName("alias"))
            )
        case _:
            raise AssertionError
    requests = FrozenOrderedDict[str, verification.Request]((
        CHECK_NAME,
        FrozenList(target, other),
    ))
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    audit_units = execution.audit_units(entry(program.plan.checks, CHECK_NAME))
    request = keys.pytest.prepare_audit(
        audit_units,
        root=tmp_path,
        directory=tmp_path,
    )
    _ = request.trail.write_bytes(_trail(request))
    driver = _driver(
        requests=requests,
        audit=PytestRun(request=request, status=0),
        reply=FrozenList(
            execution.Completion(scope=target.scope, outcome=Passed()),
            execution.Completion(
                scope=other.scope, outcome=unit_plans.failed().outcome
            ),
        ),
    )
    done = session.execute(program, initial=FrozenList[str](), driver=driver)
    assert done.coverage is None
    assert not done.written
    assert not any(keys.outcomes(program.plan.keys()).values())


def _prepared_audit(
    keys: Keys,
    program: execution.Program[str],
    *,
    folder: Path,
    result: CaseResult,
) -> PytestRun:
    audit_units = execution.audit_units(entry(program.plan.checks, CHECK_NAME))
    request = keys.pytest.prepare_audit(
        audit_units,
        root=folder,
        directory=folder,
    )
    _ = request.trail.write_bytes(_trail(request, result=result))
    return PytestRun(request=request, status=int(result is CaseResult.FAILED))


def test_a_declined_case_still_rejects_a_concurrent_pass(
    tmp_path: Path,
) -> None:
    keys = _running()
    profile = unit_plans.runner_profile()
    requests = unit_plans.pytest_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    [key] = program.plan.keys()

    def passed_elsewhere() -> None:
        passed = Observed(
            outcome=Passed(),
            commit=Commit("other"),
            evidence=Evidence.PYTEST_READS,
        )
        keys.observe_all(FrozenOrderedDict((key, passed)))

    declined = execution.Completion(
        scope=verification.ScopeName("plain"), outcome=None
    )
    driver = _driver(
        requests=requests,
        audit=_prepared_audit(
            keys, program, folder=tmp_path, result=CaseResult.FAILED
        ),
        reply=FrozenList(declined),
        on_present=passed_elsewhere,
    )
    done = session.execute(program, initial=FrozenList[str](), driver=driver)
    assert done.coverage is None
    assert key in keys.application.outcomes.rejected_reads((key,))
    [decision] = unit_plans.decisions(keys, program.plan, verification.Verify())
    assert decision.result == verification.Unproven()


def test_an_unfinished_scan_keeps_an_independent_audited_pass(
    tmp_path: Path,
) -> None:
    keys = _running()
    profile = unit_plans.runner_profile()
    requests = unit_plans.pytest_requests(keys, profile) | FrozenOrderedDict[
        str, verification.Request
    ](("another", unit_plans.file_scan(keys)))
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    [key] = program.plan.keys()
    driver = _driver(
        requests=requests,
        audit=_prepared_audit(
            keys, program, folder=tmp_path, result=CaseResult.PASSED
        ),
    )

    def incomplete(
        state: _Events,
        selection: execution.Selection[str],
        /,
    ) -> Reply[_Events]:
        if selection.name == "another":
            declined = execution.Completion(
                scope=verification.ScopeName("."), outcome=None
            )
            return Reply(state=state, completed=FrozenList(declined))
        return driver.execute(state, selection)

    done = session.execute(
        program,
        initial=FrozenList[str](),
        driver=amend(
            driver, to(Driver[str, FrozenList[str]], execute=incomplete)
        ),
    )
    assert done.coverage is None
    assert key in done.written
    [decision] = unit_plans.decisions(keys, program.plan, verification.Verify())
    assert decision.result == Passed()


def test_local_evidence_cannot_be_reported_for_shareable_results() -> None:
    keys = _running()
    profile = unit_plans.runner_profile()
    requests = unit_plans.controlled_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    binding = verification.LocalBinding("checkout")
    local = FrozenOrderedDict[str, verification.LocalBinding]((
        CHECK_NAME,
        binding,
    ))
    reply = FrozenList.of(
        execution.Completion(scope=item.scope, outcome=Passed(), local=binding)
        for items in program.plan.checks.values()
        for item in items
    )
    store = FakeOutcomes()
    done = session.execute(
        program,
        initial=FrozenList[str](),
        store=store,
        driver=_driver(requests=requests, reply=reply, local=local),
    )
    assert not done.written
    assert done.coverage is None
    assert done.refusals == execution.problem(
        "checkout evidence requires the entire unshared check"
    )
