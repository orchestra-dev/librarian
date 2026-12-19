from pathlib import PurePosixPath
from typing import Final
lazy from collections.abc import Iterable

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.tree import classify, file_tree
from tests.support import repo_path, symbol
from tools.replay_report import (
    Comparison,
    Cost,
    Options,
    Replay,
    Replayed,
    Skipped,
    Stopped,
    Timings,
    compare,
    cost_line,
    file_seconds,
    node_id,
    options,
    suite_files,
    summary,
)
from tools.replay_results import CaseResult, Outcome, Suite

A: Final = "tests/test_a.py::test_one"
B: Final = "tests/test_a.py::test_two"
C: Final = "tests/test_b.py::test_three"


def _case(node: str, function: str, outcome: Outcome | None) -> CaseResult:
    return CaseResult(node=node, function=function, outcome=outcome)


def test_case_comparison_finds_stale_and_missing_when_selection_already_fails() -> (
    None
):
    fails = _case(A, A, outcome=Outcome.FAILED)
    quote = f"{B}[x::y]"
    full = Suite(
        cases=FrozenList((
            fails,
            _case(quote, B, outcome=Outcome.FAILED),
            _case(f"{B}[other]", B, outcome=Outcome.PASSED),
            _case(C, C, outcome=Outcome.PASSED),
        ))
    )
    found = compare(
        full,
        repeated=full,
        ran=Suite(cases=FrozenList((fails,))),
        reused=FrozenList((
            _case(quote, B, outcome=Outcome.PASSED),
            _case(f"{B}[other]", B, outcome=Outcome.PASSED),
        )),
    )
    assert found.stale == (quote,)
    assert found.missing == (C,)
    assert found.incomparable == ()


def test_unstable_and_unreported_cases_do_not_claim_a_correctness_failure() -> (
    None
):
    passed = _case(A, A, outcome=Outcome.PASSED)
    failed = _case(A, A, outcome=Outcome.FAILED)
    unknown = _case(B, B, outcome=None)
    found = compare(
        Suite(cases=FrozenList((passed, unknown))),
        repeated=Suite(cases=FrozenList((failed, unknown))),
        ran=Suite(cases=FrozenList((passed, unknown))),
        reused=FrozenList(),
    )
    assert found.flaky == (A,)
    assert found.incomparable == (B,)
    assert found.stale == found.missing == ()


def test_case_comparison_reports_removed_cases_when_the_plan_still_reuses_them() -> (
    None
):
    full = Suite(cases=FrozenList((_case(A, A, outcome=Outcome.PASSED),)))
    found = compare(
        full,
        repeated=full,
        ran=full,
        reused=FrozenList((_case(B, B, outcome=Outcome.PASSED),)),
    )
    assert found.unexpected == (B,)


def test_execution_with_an_already_reusable_matching_case_is_redundant() -> (
    None
):
    passed = _case(A, A, outcome=Outcome.PASSED)
    full = Suite(cases=FrozenList((passed,)))
    found = compare(full, repeated=full, ran=full, reused=FrozenList((passed,)))
    assert found.redundant == (A,)
    assert found.stale == found.incomparable == ()


def _replayed(
    commit: str,
    ran: int,
    failed: Iterable[str],
    missed: Iterable[str],
    keyed_status: int = 0,
) -> Replayed:
    failures = FrozenOrderedSet(failed)
    return Replayed(
        commit=commit,
        keyed_status=keyed_status,
        full_status=1 if failures else 0,
        tests=4,
        ran=FrozenOrderedSet(
            f"tests/test_{each}.py::test_x" for each in range(ran)
        ),
        keyed_seconds=2.0,
        full_seconds=10.0,
        timings=Timings(rebuild=3.0, refresh=1.0, keying=0.5),
        failed=failures,
        comparison=Comparison(missing=FrozenList(missed)),
        fresh=Suite(cases=FrozenList()),
        executed=Suite(cases=FrozenList()),
        reused=FrozenList(),
        uncertain=FrozenOrderedDict(),
        keyed_files=FrozenOrderedDict((
            (PurePosixPath("tests/test_0.py"), 1.5),
        )),
        full_files=FrozenOrderedDict((
            (PurePosixPath("tests/test_0.py"), 2.0),
            (PurePosixPath("tests/test_9.py"), 4.0),
        )),
    )


def test_options_read_each_flag_and_reject_the_rest() -> None:
    assert options(()) == Options()
    assert options(("--budget", "2300", "--commits", "3")) == Options(
        commits=3, budget=2300.0
    )
    assert options(("--commit-limit", "60")) == Options(commit_limit=60.0)
    assert options(("--runs", "0")) == Options(runs=0)
    assert options(("--budget",)) is None
    assert options(("--budget", "soon")) is None
    assert options(("--other", "1")) is None


def test_test_files_are_python_files_named_test() -> None:
    tree = file_tree(
        FrozenList(
            repo_path(each)
            for each in (
                "src/a.py",
                "tests/test_a.py",
                "tests/conftest.py",
                "tests/support.py",
                "tests/test_data.json",
            )
        )
    )
    assert suite_files(tree) == FrozenList((
        classify(repo_path("tests/test_a.py")),
    ))


def test_a_node_id_names_a_test_function_as_pytest_does() -> None:
    assert node_id(symbol("tests/test_a.py::test_one")) == A
    assert node_id(symbol("tests/test_a.py::TestA.test_one")) == (
        "tests/test_a.py::TestA::test_one"
    )


def test_the_cost_is_the_median_of_each_side_over_whole_pairs() -> None:
    cost = Cost(
        plain=FrozenList((10.0, 9.0, 11.0, 30.0)),
        recorded=FrozenList((10.5, 12.0, 10.8)),
    )
    assert cost_line(cost) == (
        "suite wall, median of 3 alternating runs each:"
        " 10.00s without the recorder, 10.80s with it (+8.0%, limit 10%)\n"
    )


def test_the_cost_says_so_when_no_pair_finished() -> None:
    cost = Cost(plain=FrozenList((10.0,)), recorded=FrozenList[float]())
    assert cost_line(cost) == "suite wall: no pair of runs finished\n"


def test_summary_tallies_runs_times_and_misses() -> None:
    replay = Replay(
        steps=FrozenList((
            _replayed("aaaaaaaaa", 4, ("tests/test_x.py",), ()),
            Skipped(commit="bbbbbbbbb", reason="suite exited 2"),
            _replayed(
                "ccccccccc",
                1,
                ("tests/test_y.py",),
                ("tests/test_y.py",),
            ),
            _replayed("ddddddddd", 2, (), ()),
        )),
        stopped=Stopped(reason="out of budget before eeeeeee"),
    )
    assert summary(replay) == (
        "replayed 3 commits, skipped 1, out of budget before eeeeeee\n"
        "selectors run by keys: 7 of 12, median 2 of 4 per commit\n"
        "pytest time: keyed 6s, full 30s, saved 24s\n"
        "index: rebuild 9s, refresh 3s, keying 2s\n"
        "saved after refresh and keying 20s, after rebuild too 10s\n"
        "execution due to uncertainty: none\n"
        "case comparison: ccccccc missing [tests/test_y.py]\n"
        "slowest keyed files:\n"
        "  tests/test_0.py: keyed 4s over 3 runs, full 6s\n"
    )


def test_summary_explains_why_history_stopped_without_a_comparison() -> None:
    replay = Replay(stopped=Stopped(reason="out of budget in fresh runs"))
    assert summary(replay) == (
        "replayed 0 commits, skipped 0, out of budget in fresh runs\n"
    )


def test_file_seconds_sum_each_files_phases() -> None:
    output = """============================== slowest durations ===============================
0.96s call     tests/test_a.py::test_one[x::y]
0.50s setup    tests/test_b.py::test_two
0.04s teardown tests/test_a.py::test_two
1 passed in 0.10s
"""
    assert file_seconds(output) == FrozenOrderedDict((
        (PurePosixPath("tests/test_a.py"), 1.0),
        (PurePosixPath("tests/test_b.py"), 0.5),
    ))
