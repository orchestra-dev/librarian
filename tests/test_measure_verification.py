from typing import Final

from std.collections import FrozenList, FrozenOrderedDict
from std.record import amend, to

from librarian.core.holds import Commit
from librarian.core.keys import Key
from librarian.core.outcomes import Observed, Passed
from librarian.core.sync import IndexRefresh
from tools.measure_verification.report import (
    Distribution,
    Sample,
    Summary,
    Timings,
    UnitRun,
    distribution,
    slower_with_more_reuse,
    summarize,
)
from tools.measure_verification.results import (
    Decision,
    KeyedUnit,
    Unkeyable,
    plan,
)
from tools.measure_verification.scenarios import Scenario
from tools.replay_report import Comparison, compare
from tools.replay_results import CaseResult, Outcome, Suite, grouped_cases

BILLING: Final = "tests/test_shop.py::test_billing"
BILLING_CASE: Final = f"{BILLING}[vat]"
SCALE: Final = "tests/test_shop.py::test_scale"
CUSTOM: Final = "tests/test_other.py::test_unkeyable"
PASS: Final = Observed(outcome=Passed(), commit=Commit("before"))


def _unit(name: str, *, key: Key | Unkeyable, case: str) -> KeyedUnit:
    return KeyedUnit(node=name, key=key, cases=FrozenList((case,)), path=None)


def test_only_a_matching_pass_can_skip_a_keyed_test_function() -> None:
    units = FrozenList((
        _unit(BILLING, key=Key("billing-vat"), case=BILLING_CASE),
        _unit(SCALE, key=Key("scale"), case=SCALE),
        _unit(CUSTOM, key=Unkeyable(reason="unknown"), case=CUSTOM),
    ))
    decisions = plan(
        units,
        noted=FrozenOrderedDict(((Key("scale"), PASS),)),
        previous=FrozenOrderedDict((
            (Key("scale"), FrozenList((_scale(Outcome.PASSED),))),
        )),
    )
    assert FrozenList(decisions.values()) == FrozenList((
        Decision.EXECUTED,
        Decision.REUSED,
        Decision.UNKEYABLE,
    ))


def test_a_function_pass_only_covers_its_recorded_cases() -> None:
    key = Key("billing-vat")
    prior = _billing(Outcome.PASSED)
    added = f"{BILLING}[new]"
    unit = _unit(BILLING, key=key, case=BILLING_CASE)
    for inventory in (
        FrozenList((BILLING_CASE, added)),
        FrozenList((added,)),
        FrozenList((BILLING_CASE, BILLING_CASE)),
    ):
        decisions = plan(
            FrozenList((amend(unit, to(KeyedUnit, cases=inventory)),)),
            noted=FrozenOrderedDict(((key, PASS),)),
            previous=FrozenOrderedDict(((key, FrozenList((prior,))),)),
        )
        assert decisions.get(BILLING) is Decision.INVENTORY_CHANGED
    unknown = plan(
        FrozenList((unit,)),
        noted=FrozenOrderedDict(((key, PASS),)),
        previous=FrozenOrderedDict(),
    )
    assert unknown.get(BILLING) is Decision.INVENTORY_CHANGED


def _suite(*cases: CaseResult) -> Suite:
    return Suite(cases=FrozenList(cases))


def _billing(outcome: Outcome | None) -> CaseResult:
    return CaseResult(
        node=BILLING_CASE,
        function=BILLING,
        reports=FrozenList((outcome,) if outcome else ()),
    )


def _scale(outcome: Outcome | None) -> CaseResult:
    return CaseResult(
        node=SCALE,
        function=SCALE,
        reports=FrozenList((outcome,) if outcome else ()),
    )


def test_a_missing_inventory_entry_invalidates_even_matching_runs() -> None:
    fresh = _suite(_billing(Outcome.PASSED), _scale(Outcome.PASSED))
    inventory = _suite(_scale(None))
    observed = compare(
        fresh,
        inventory=inventory,
        ran=fresh,
        reused=FrozenList(),
    )
    assert observed.incomparable == (BILLING_CASE,)
    assert not observed.agrees


def test_a_reused_parameter_failure_invalidates_savings_during_a_selected_failure() -> (
    None
):
    failed_scale = _scale(Outcome.FAILED)
    suite = _suite(_billing(Outcome.FAILED), failed_scale)
    inventory = _suite(_billing(None), _scale(None))
    comparison = compare(
        suite,
        inventory=inventory,
        reused=FrozenList((_billing(Outcome.PASSED),)),
        ran=_suite(failed_scale),
    )
    assert comparison == Comparison(stale=FrozenList((BILLING_CASE,)))
    assert not comparison.agrees


def test_a_missing_case_and_an_outcome_disagreement_invalidate_savings() -> (
    None
):
    suite = _suite(_scale(Outcome.PASSED))
    inventory = _suite(_billing(None), _scale(None))
    ran = _suite(_scale(Outcome.FAILED))
    comparison = compare(
        suite,
        inventory=inventory,
        reused=FrozenList(),
        ran=ran,
    )
    assert comparison == Comparison(
        incomparable=FrozenList((BILLING_CASE,)),
        changed=FrozenList((SCALE,)),
    )


def test_the_measurement_rejects_duplicate_ids_and_unreported_results() -> None:
    scale = _scale(Outcome.PASSED)
    fresh = _suite(scale)
    duplicated = compare(
        fresh, inventory=_suite(scale, scale), reused=FrozenList(), ran=fresh
    )
    assert not duplicated.agrees
    inventory = _suite(_scale(None))
    ran = _suite(_scale(None))
    incomplete = compare(
        fresh,
        inventory=inventory,
        reused=FrozenList(),
        ran=ran,
    )
    assert incomplete.incomparable == (SCALE,)
    assert not incomplete.agrees


def test_the_runner_supplies_the_function_name_even_when_a_path_has_brackets() -> (
    None
):
    function = "tests/[shop]/test_pay.py::TestMoney::test_total"
    case = CaseResult(
        node=f"{function}[items::0]", function=function, reports=FrozenList()
    )
    input_grouped_cases = grouped_cases(FrozenList((case,)))
    assert FrozenList(input_grouped_cases) == ((function, (case,)),)


def test_the_slow_tail_requires_twenty_observations() -> None:
    assert distribution(
        FrozenList(float(n) for n in range(1, 20))
    ) == Distribution(count=19, median=10.0, p95=None)
    assert distribution(
        FrozenList(float(n) for n in range(1, 21))
    ) == Distribution(count=20, median=10.5, p95=19.0)


def test_higher_reuse_can_take_longer() -> None:
    cold = Summary(
        incremental=Distribution(count=5, median=1.0, p95=None),
        full=Distribution(count=5, median=1.2, p95=None),
        total=20,
        eligible=20,
        reused=0,
        executed=20,
        unkeyable=0,
        invalid=0,
        paired_saving=0.2,
        stale_passes=0,
    )
    warm = amend(
        cold,
        to(
            Summary,
            incremental=Distribution(count=5, median=2.0, p95=None),
            reused=20,
            executed=0,
            paired_saving=-0.8,
        ),
    )
    rows = FrozenOrderedDict[Scenario, Summary]((
        (Scenario.COLD, cold),
        (Scenario.UNCHANGED, warm),
    ))
    assert slower_with_more_reuse(rows) == FrozenList((
        (Scenario.UNCHANGED, Scenario.COLD),
    ))


def test_one_stale_pass_invalidates_the_timing_saving_for_the_scenario() -> (
    None
):
    fresh = _suite(_billing(Outcome.FAILED))
    sample = Sample(
        round=1,
        scenario=Scenario.DEPENDENCY_EDIT,
        commit="changed-vat",
        index_refresh=IndexRefresh.UNCHANGED,
        incremental=Timings(wall=1.0),
        full_seconds=2.0,
        units=FrozenList((
            UnitRun(
                unit=BILLING,
                cases=FrozenList((BILLING_CASE,)),
                decision=Decision.REUSED,
                key=Key("billing-key"),
            ),
        )),
        selected=_suite(),
        fresh=fresh,
        comparison=Comparison(stale=FrozenList((BILLING_CASE,))),
    )
    consistent = amend(sample, to(Sample, round=2, comparison=Comparison()))
    summary = summarize(FrozenList((sample, consistent)))
    assert summary.paired_saving is None
    assert summary.stale_passes == 1
    assert summary.reused == summary.incremental.count
