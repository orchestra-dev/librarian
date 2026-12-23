from pathlib import Path

import pytest
from std.codec import Json
from std.collections import FrozenList, FrozenOrderedSet
from std.result import raised

from librarian.core.receipts import Checkout, Coverage, Receipt
from tools.measure.paired.program import (
    Agreement,
    Plan,
    Sample,
    compare,
    missing_evidence,
    planned,
    reserve,
)
from tools.measure.paired_results import check_results
from tools.measure.paired_workload import (
    BASELINE_REVISION,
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
        "file decisions",
        "scanner visits",
        "raw Boolean findings",
        "validation cost",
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
    (check,) = rows.checks
    assert check.reason is not None
    assert check.reason.fix == "inspect x.py"
    assert rows == check_results(candidate)
    _ = candidate.write_text(row.replace('"line":1', '"line":2'))
    assert check_results(baseline) != check_results(candidate)


def test_saved_workload_declares_the_pinned_independent_sample() -> None:
    plan = planned(BASELINE_REVISION)
    codec = Json(Plan, preserve_type=False)
    manifest = raised(codec.render(plan))
    saved = raised(codec.parse(manifest))
    assert saved.project_revision == "074f32a3a63d826384ab4a781111413ad4339132"
    assert saved.baseline_revision == "c8b51c4476ff0b3c42366c2439fc55d16701c1bf"
    assert saved.independent_pairs == len(saved.edits)
    assert saved.repetitions == 0


def test_receipt_agreement_compares_coverage_and_keeps_both_exit_statuses(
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
    assert comparison.receipt_coverage is Agreement.MATCH
