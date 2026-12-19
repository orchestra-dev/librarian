from dataclasses import replace
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict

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
    CaseOutcome,
    CaseResult,
    Comparison,
    Decision,
    Suite,
    compare,
    plan,
)
from tools.measure_verification.scenarios import Scenario

BILLING: Final = "tests/test_shop.py::test_billing"
BILLING_CASE: Final = f"{BILLING}[vat]"
SCALE: Final = "tests/test_shop.py::test_scale"
PASS: Final = Observed(outcome=Passed(), commit=Commit("before"))


def test_only_a_matching_pass_can_skip_a_keyed_test_function() -> None:
    units = FrozenOrderedDict[str, Key | None]((
        (BILLING, Key("billing-vat")),
        (SCALE, Key("scale")),
        ("tests/test_other.py::test_unkeyable", None),
    ))
    decisions = plan(units, noted=FrozenOrderedDict(((Key("scale"), PASS),)))
    assert FrozenList(decisions.values()) == FrozenList((
        Decision.EXECUTED,
        Decision.REUSED,
        Decision.UNKEYABLE,
    ))


def _suite(*outcomes: CaseResult) -> Suite:
    return Suite(
        inventory=FrozenList(case.node for case in outcomes),
        outcomes=FrozenList(outcomes),
    )


def test_a_reused_parameter_failure_invalidates_savings_during_a_selected_failure() -> (
    None
):
    failed_billing = CaseResult(node=BILLING_CASE, outcome=CaseOutcome.FAILED)
    failed_scale = CaseResult(node=SCALE, outcome=CaseOutcome.FAILED)
    comparison = compare(
        FrozenList((BILLING_CASE, SCALE)),
        reused=FrozenList((BILLING_CASE,)),
        selected=_suite(failed_scale),
        fresh=_suite(failed_billing, failed_scale),
    )
    assert comparison == Comparison(stale_passes=FrozenList((BILLING_CASE,)))
    assert not comparison.comparable


def test_a_missing_case_and_an_outcome_disagreement_invalidate_savings() -> (
    None
):
    comparison = compare(
        FrozenList((BILLING_CASE, SCALE)),
        reused=FrozenList(),
        selected=_suite(CaseResult(node=SCALE, outcome=CaseOutcome.FAILED)),
        fresh=_suite(CaseResult(node=SCALE, outcome=CaseOutcome.PASSED)),
    )
    assert comparison == Comparison(
        inventory_changed=FrozenList((BILLING_CASE,)),
        outcomes_differ=FrozenList((SCALE,)),
    )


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
    warm = replace(
        cold,
        incremental=Distribution(count=5, median=2.0, p95=None),
        reused=20,
        executed=0,
        paired_saving=-0.8,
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
    fresh = _suite(CaseResult(node=BILLING_CASE, outcome=CaseOutcome.FAILED))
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
        comparison=Comparison(stale_passes=FrozenList((BILLING_CASE,))),
    )
    consistent = replace(sample, round=2, comparison=Comparison())
    summary = summarize(FrozenList((sample, consistent)))
    assert summary.paired_saving is None
    assert summary.stale_passes == 1
    assert summary.reused == summary.incremental.count
