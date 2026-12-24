from pathlib import Path

from std.collections import FrozenList

from librarian.core.receipts import Checkout
from librarian.core.verification import ScopeName
from tools.measure.direct.program import (
    Paired,
    Report,
    comparison_gaps,
    coverage_gaps,
    direct_command,
    pair_completed,
    summary,
)
from tools.measure.paired.program import Execution, Sample
from tools.measure.paired_results import Check, Results


def outcome(check: str, *, scope: str) -> Results:
    return Results(
        checks=FrozenList((
            Check(
                record="check",
                language="python",
                kind="check",
                check=check,
                scope=ScopeName(scope),
                status="passed",
                reason=None,
                findings=FrozenList(),
            ),
        )),
        stages=FrozenList(("passed",)),
        errors=FrozenList(),
        unrecognized_rows=0,
    )


def test_a_missing_case_and_an_extra_check_make_direct_incomparable() -> None:
    expected = outcome("test", scope="tests/test_x.py::test_x")
    direct = outcome("bool-rules", scope=".")

    assert coverage_gaps(expected, direct) == (
        "Missing direct result for python check test tests/test_x.py::test_x",
        "Extra direct result for python check bool-rules .",
    )


def test_direct_requires_a_completed_pair(tmp_path: Path) -> None:
    assert not pair_completed(tmp_path)
    state = tmp_path / "state"
    for value in ("started", "invalid"):
        _ = state.write_text(value + "\n")
        assert not pair_completed(tmp_path)
    _ = state.write_text("completed\n")
    assert pair_completed(tmp_path)


def test_direct_runner_command_uses_pinned_interpreter_in_isolation() -> None:
    python = Path("/pinned/.venv/bin/python")
    command = direct_command(python)
    interpreter, isolation, script = command
    assert (interpreter, isolation) == (str(python), "-I")
    assert Path(script).is_file()


def test_same_checks_require_paired_observation_before_compared() -> None:
    results = outcome("bool-rules", scope=".")
    execution = Execution(status=0, seconds=3.0, load=1.0)
    fresh = Sample(
        status=0,
        seconds=4.0,
        load=1.0,
        receipt=None,
        results=results,
        missing=FrozenList(("raw Boolean findings",)),
    )
    candidate = Sample(
        status=0,
        seconds=2.0,
        load=1.0,
        receipt=None,
        results=results,
        missing=FrozenList(("receipt coverage",)),
    )

    assert comparison_gaps(
        Paired(baseline=fresh, candidate=candidate),
        results=results,
        execution=execution,
    ) == ("Baseline evidence missing: raw Boolean findings",)


def test_summary_explains_coverage_gaps_and_omitted_costs() -> None:
    report = Report(
        edit="example",
        command=FrozenList(("python", "-I", "direct")),
        execution=Execution(status=0, seconds=3.0, load=1.0),
        results=outcome("bool-rules", scope="."),
        checkout=Checkout(commit="head", tree="tree", index="tree"),
        boolean_observer_issue="baseline observer exited 2",
        comparison="incomparable",
        gaps=FrozenList(("Missing test case",)),
        candidate_seconds_saved=None,
        project_revision="before-edit",
        runner_revision="baseline",
        retained_costs=FrozenList(("index",)),
        omitted_costs=FrozenList(("publish",)),
        differing_costs=FrozenList(("trace",)),
    )

    assert FrozenList(summary(report).splitlines()) == FrozenList((
        "example direct QA was incomparable (3.00 s)",
        "Project before-edit ran under Standards baseline.",
        "Boolean observation failed (baseline observer exited 2).",
        "Candidate net savings were unavailable.",
        "Retained costs include index.",
        "Omitted costs include publish.",
        "Differing costs include trace.",
        "- Missing test case",
    ))
