from hashlib import sha256
from pathlib import Path

import pytest
from std.codec import Json, Tags
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)
from std.result import raised

from librarian.core.receipts import Checkout, Coverage, Receipt
from tools.measure.paired.program import (
    Agreement,
    Arm,
    Execution,
    Pair,
    Plan,
    Sample,
    Score,
    compare,
    confirmed_receipt,
    coverage_issue,
    missing_evidence,
    planned,
    qualify,
    receipt_issue,
    reserve,
    score,
    score_summary,
)
from tools.measure.paired_results import check_results
from tools.measure.paired_scoring import savings
from tools.measure.paired_workload import (
    EDITS,
    Order,
)


def test_predeclared_edits_have_balanced_order() -> None:
    assert len(EDITS) == 6
    assert len(FrozenOrderedSet(edit.path for edit in EDITS)) == 6
    assert sum(edit.order is Order.BASELINE_FIRST for edit in EDITS) == 3


def test_an_interrupted_pair_keeps_its_slot(tmp_path: Path) -> None:
    slot = tmp_path / "edit"
    reserve(slot)
    with pytest.raises(FileExistsError):
        reserve(slot)
    assert (slot / "state").read_text() == "started\n"


def test_missing_check_stream_is_explicit(tmp_path: Path) -> None:
    stream = tmp_path / "run.jsonl"
    assert missing_evidence(
        stream, receipt=None, results=check_results(stream)
    ) == (
        "check and test inventories",
        "diagnostics",
        "receipt coverage",
        "Boolean observer",
    )


def test_comparison_ignores_timing_and_preserves_diagnostics(
    tmp_path: Path,
) -> None:
    baseline = tmp_path / "baseline.jsonl"
    candidate = tmp_path / "candidate.jsonl"
    row = '{"record":"check","language":"python","kind":"check","check":"bool-rules","scope":".","key":null,"status":"failed","reason":{"text":"there is a finding","fix":"inspect x.py"},"logged":{"log":"first","seconds":1},"findings":[{"rule":"bool","message":"first","path":"x.py","line":1}]}'
    _ = baseline.write_text(row)
    _ = candidate.write_text(row.replace('"seconds":1', '"seconds":9'))
    rows = check_results(baseline)
    [check] = rows.checks
    assert check.reason is not None
    assert check.reason.fix == "inspect x.py"
    assert rows == check_results(candidate)
    _ = candidate.write_text(row.replace('"line":1', '"line":2'))
    assert check_results(baseline) != check_results(candidate)


def test_saved_workload_declares_the_pinned_independent_sample() -> None:
    plan = planned()
    codec = Json(Plan, tags=Tags.OMITTED)
    manifest = raised(codec.render(plan))
    saved = raised(codec.parse(manifest))
    assert saved.project_revision == "074f32a3a63d826384ab4a781111413ad4339132"
    assert saved.baseline_revision == "c8b51c4476ff0b3c42366c2439fc55d16701c1bf"
    assert (
        saved.candidate_revision == "8d97ef3bcfbe3866a930105a4cc4f69a5393f7dd"
    )
    assert saved.independent_pairs == len(saved.edits)
    assert saved.repetitions == 0


def test_comparison_keeps_both_exit_statuses(
    tmp_path: Path,
) -> None:
    checkout = Checkout(commit="commit", tree="tree", index="index")
    coverage = Coverage(executions=FrozenList(("execution",)))
    baseline_receipt = Receipt(
        run="first", checkout=checkout, coverage=coverage
    )
    candidate_receipt = Receipt(
        run="second", checkout=checkout, coverage=coverage
    )
    results = check_results(tmp_path / "run.jsonl")
    baseline = Sample(
        status=0,
        seconds=1.0,
        load=1.0,
        receipt=baseline_receipt,
        results=results,
        missing=FrozenList(),
    )
    candidate = Sample(
        status=1,
        seconds=2.0,
        load=1.0,
        receipt=candidate_receipt,
        results=results,
        missing=FrozenList(),
    )
    comparison = compare(baseline, candidate)
    assert comparison.baseline_status == 0
    assert comparison.candidate_status == 1
    assert comparison.check_results is Agreement.MISSING


@pytest.mark.parametrize(
    ("differences", "probability", "decision"),
    FrozenList((
        ((1.0,) * 7 + (-1.0,), 9 / 256, "pass"),
        ((1.0,) * 7 + (-8.0,), 9 / 256, "block"),
        ((1.0,) * 6 + (-1.0, 0.0), 37 / 256, "block"),
    )),
)
def test_small_edit_release_requires_significance_and_total_saving(
    differences: OrderedSequence[float],
    probability: float,
    decision: str,
) -> None:

    result = savings(differences)
    assert result.probability == probability
    assert result.total == sum(differences)
    assert result.ties == differences.count(0.0)
    assert result.decision == decision


def test_equal_coverage_cannot_validate_a_stale_receipt() -> None:

    checkout = Checkout(commit="after", tree="edited", index="edited")
    stale = Receipt(
        run="current",
        checkout=Checkout(commit="before", tree="edited", index="edited"),
        coverage=Coverage(executions=FrozenList(("execution",))),
    )
    assert (
        receipt_issue(stale, checkout=checkout, run_name="current", status=0)
        == "stale receipt checkout, run or coverage"
    )


def test_full_command_stream_keeps_case_inventory_and_stage_verdict(
    tmp_path: Path,
) -> None:
    stream = tmp_path / "run.jsonl"
    boolean = '{"language":"python","kind":"check","check":"bool-rules","scope":".","key":null,"status":"passed","reason":null,"logged":{"log":"/baseline/bool-rules.log","seconds":2.351},"findings":[],"record":"check"}\n'
    test = '{"language":"python","kind":"check","check":"test","scope":"tests/test_writes.py::test_the_decision_sets_the_exit_code_and_report","key":null,"status":"passed","reason":null,"logged":{"log":"/baseline/test.log","seconds":233.457},"findings":[],"record":"check"}\n'
    command = '{"language":"python","kind":"command","check":"map-viewer","scope":".","key":null,"status":"passed","reason":null,"logged":{"log":"/baseline/map-viewer.log","seconds":1.614},"findings":[],"record":"check"}\n'
    stage = '{"status":"passed","errors":[],"logs":"/baseline","indexing":{"refreshes":2,"seconds":4.399},"record":"run"}\n'
    baseline_rows = boolean + test + command + stage * 4
    _ = stream.write_text(baseline_rows)
    baseline = check_results(stream)
    assert baseline.valid(0)
    _ = stream.write_text(baseline_rows.replace("the_decision", "the_status"))
    candidate = check_results(stream)
    assert candidate.valid(0)
    difference = baseline.difference(candidate)
    assert difference is not None
    assert "test_the_decision_sets_the_exit_code_and_report" in difference
    assert "test_the_status_sets_the_exit_code_and_report" in difference


def test_score_retains_a_slow_unpaired_execution(tmp_path: Path) -> None:

    edit = next(iter(EDITS))
    baseline = tmp_path / edit.name / "baseline"
    baseline.mkdir(parents=True)
    _ = (baseline / "run.execution.json").write_text(
        '{"status":1,"seconds":1141.0359455412254,"load":22.98388671875}'
    )
    report = score(tmp_path)
    pair = next(iter(report.pairs))
    assert pair.baseline is not None
    assert pair.baseline.seconds == pytest.approx(1141.0359455412254)
    assert pair.baseline.status == 1
    assert pair.difference == "incomplete pair"
    assert report.decision == "block"


def test_failed_checks_preserve_item_and_column_in_final_diagnostics(
    tmp_path: Path,
) -> None:
    stream = tmp_path / "run.jsonl"
    rows = (
        '{"record":"check","language":"python","kind":"check","check":"bool-rules","scope":".","key":null,"status":"failed","reason":null,"findings":[{"rule":"bool","message":"finding","path":"x.py","line":1,"column":3,"item":"C.f"}]}\n'
        '{"record":"run","status":"failed","errors":[]}\n'
    )
    _ = stream.write_text(rows)
    baseline = check_results(stream)
    _ = stream.write_text(
        rows.replace('"C.f"', '"C.g"').replace('"column":3', '"column":5')
    )
    candidate = check_results(stream)
    assert baseline.valid(1)
    assert candidate.valid(1)
    difference = baseline.difference(candidate)
    assert difference is not None
    assert "item='C.f'" in difference
    assert "column=5" in difference


def test_verify_must_confirm_the_specific_receipt_run(tmp_path: Path) -> None:
    checkout = Checkout(commit="after", tree="tree", index="tree")
    proof = Receipt(
        run="current",
        checkout=checkout,
        coverage=Coverage(executions=FrozenList(("execution",))),
    )
    notes = tmp_path / "verify.stderr"
    _ = notes.write_text(
        "checks verify: confirming fresh results from stale for tree tree\n"
    )
    assert not confirmed_receipt(notes, proof)
    _ = notes.write_text(
        "checks verify: confirming fresh results from current for tree tree\n"
    )
    assert confirmed_receipt(notes, proof)


def write_verified_receipt(
    folder: Path,
    *,
    receipt: Receipt,
    scope: str,
) -> Arm:
    folder.mkdir()
    encoded = raised(Json(Receipt).render(receipt))
    _ = (folder / "receipt.json").write_text(encoded)
    _ = (folder / "verify.receipt.sha256").write_text(
        sha256(encoded.encode()).hexdigest()
    )
    _ = (folder / "verify.execution.json").write_text(
        '{"status":0,"seconds":1.0,"load":1.0}'
    )
    _ = (folder / "verify.stderr").write_text(
        f"checks verify: confirming fresh results from {receipt.run} for tree {receipt.checkout.tree}\n"
    )
    key = next(iter(receipt.coverage.executions))
    _ = (folder / "verify.jsonl").write_text(
        f'{{"record":"check","check":"test","language":"python","kind":"check","scope":"{scope}","key":"{key}","status":"recorded","reason":null,"findings":[]}}\n'
        + '{"record":"run","status":"passed","errors":[]}\n' * 2
    )
    return Arm(
        command=Path("checks"),
        root=folder,
        folder=folder,
        env=FrozenOrderedDict(),
        checkout=receipt.checkout,
    )


def test_verified_receipts_compare_logical_coverage_across_runner_pins(
    tmp_path: Path,
) -> None:
    checkout = Checkout(commit="edited", tree="tree", index="tree")
    first = Receipt(
        run="first",
        checkout=checkout,
        coverage=Coverage(executions=FrozenList(("first-key",))),
    )
    second = Receipt(
        run="second",
        checkout=checkout,
        coverage=Coverage(executions=FrozenList(("second-key",))),
    )
    baseline = write_verified_receipt(
        tmp_path / "baseline", receipt=first, scope="test_x.py::test_x"
    )
    candidate = write_verified_receipt(
        tmp_path / "candidate", receipt=second, scope="test_x.py::test_x"
    )
    assert (
        coverage_issue(baseline, candidate, baseline=first, candidate=second)
        is None
    )
    changed = write_verified_receipt(
        tmp_path / "changed", receipt=second, scope="test_x.py::test_y"
    )
    difference = coverage_issue(
        baseline, changed, baseline=first, candidate=second
    )
    assert difference is not None
    assert "test_x.py::test_y" in difference


def test_fresh_fallback_comparison_does_not_qualify_for_release() -> None:
    pair = Pair(
        edit=next(iter(EDITS)),
        baseline=Execution(status=0, seconds=2.0, load=1.0),
        candidate=Execution(status=0, seconds=1.0, load=1.0),
        difference=None,
        validation_seconds=0.01,
        candidate_reuses=0,
    )
    assert (
        qualify(pair).difference
        == "no proven Boolean reuse in the small-edit pair"
    )


def test_score_summary_includes_visit_counts_and_losses() -> None:
    edit = next(iter(EDITS))
    pair = Pair(
        edit=edit,
        baseline=Execution(status=0, seconds=2.0, load=1.0),
        candidate=Execution(status=0, seconds=3.0, load=1.0),
        difference=None,
        validation_seconds=0.25,
        baseline_visits=4,
        candidate_visits=1,
        candidate_reuses=3,
    )
    report = Score(
        pairs=FrozenList((pair,)),
        timing=savings(FrozenList((-1.0,))),
        baseline_seconds=2.0,
        candidate_seconds=3.0,
        validation_seconds=0.25,
        decision="block",
        workload_issue="invalid workload",
    )
    summary = score_summary(report)
    assert "baseline 2.000s, candidate 3.000s" in summary
    assert "baseline visited 4, candidate visited 1 and reused 3" in summary
    assert "1 loss" in summary
    assert "2.000s baseline, 3.000s candidate" in summary
    assert "invalid workload" in summary
