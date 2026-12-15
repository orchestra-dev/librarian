from pathlib import PurePosixPath
from typing import Final
lazy from collections.abc import Iterable

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.keys import Key
from librarian.core.tree import classify, file_tree
from tests.support import repo_path, symbol
from tools.replay_report import (
    Cost,
    Options,
    Replay,
    Replayed,
    Skipped,
    Stopped,
    Timings,
    chosen,
    cost_line,
    failed_tests,
    file_seconds,
    missed,
    node_id,
    options,
    passing,
    suite_files,
    summary,
    unsafe,
)

A: Final = "tests/test_a.py::test_one"
B: Final = "tests/test_a.py::test_two"
C: Final = "tests/test_b.py::test_three"
OUTPUT: Final = """....F
=========================== short test summary info ============================
FAILED tests/test_a.py::test_one - AssertionError: assert 1 == 2
FAILED tests/test_a.py::test_two[x::y] - assert False
ERROR tests/test_b.py - ImportError: no module
2 failed, 3 passed, 1 error in 0.10s
"""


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
        missed=FrozenOrderedSet(missed),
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


def test_tests_run_when_unkeyed_or_their_key_differs_from_their_pass() -> None:
    keys = FrozenOrderedDict[str, Key | None]((
        (A, Key("1")),
        (B, Key("2")),
        (C, Key("3")),
        ("tests/test_c.py", None),
    ))
    passed = FrozenOrderedDict[str, Key](((A, Key("1")), (B, Key("old"))))
    assert chosen(keys, passed=passed) == FrozenOrderedSet((
        B,
        C,
        "tests/test_c.py",
    ))


def test_a_pass_keeps_the_new_key_and_a_failure_drops_it() -> None:
    passed = FrozenOrderedDict[str, Key](((A, Key("1")), (B, Key("2"))))
    rekeyed = FrozenOrderedDict[str, Key](((B, Key("new")), (C, Key("3"))))
    assert passing(
        passed, rekeyed=rekeyed, failed=FrozenOrderedSet(("tests/test_b.py",))
    ) == (FrozenOrderedDict(((A, Key("1")), (B, Key("new")))))


def test_failed_tests_come_from_the_short_summary_without_parameters() -> None:
    assert failed_tests(OUTPUT) == FrozenOrderedSet((A, B, "tests/test_b.py"))


def test_a_failure_the_stale_tests_did_not_run_is_missed() -> None:
    failed = FrozenOrderedSet((A, C, "tests/test_c.py"))
    ran = FrozenOrderedSet(("tests/test_b.py", B))
    assert missed(failed, ran=ran) == FrozenOrderedSet((A, "tests/test_c.py"))


def test_a_commit_is_unsafe_when_the_stale_tests_pass_but_the_suite_fails() -> (
    None
):
    assert unsafe(_replayed("aaaaaaaaa", 1, (A,), (A,)))
    assert unsafe(_replayed("aaaaaaaaa", 0, (A,), (A,), keyed_status=5))
    assert not unsafe(_replayed("aaaaaaaaa", 1, (A,), (), keyed_status=1))
    assert not unsafe(_replayed("aaaaaaaaa", 1, (), ()))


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
        "tests run by keys: 7 of 12, median 2 of 4 per commit\n"
        "pytest time: keyed 6s, full 30s, saved 24s\n"
        "index: rebuild 9s, refresh 3s, keying 2s\n"
        "saved after refresh and keying 20s, after rebuild too 10s\n"
        "misses: ccccccc tests/test_y.py\n"
        "stale tests passed but the suite failed: aaaaaaa, ccccccc\n"
        "slowest keyed files:\n"
        "  tests/test_0.py: keyed 4s over 3 runs, full 6s\n"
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
