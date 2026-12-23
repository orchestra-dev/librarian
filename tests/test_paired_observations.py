from pathlib import Path

from tools.measure.paired_observations import (
    Observation,
    compare_observations,
    observation,
)


def test_trace_rejects_reuse_without_proof(tmp_path: Path) -> None:
    path = tmp_path / "boolean.jsonl"
    digest = "a" * 64
    begin = f'{{"record":"begin","head":"head","tree":"tree","runner_revision":"runner","inventory":[{{"path":"x.py","sha256":"{digest}"}}]}}\n'
    reused = '{"record":"reuse","path":"x.py","reason":"proven","findings":[],"proof":null}\n'
    end = '{"record":"end","validation_seconds":0.01}\n'
    _ = path.write_text(begin + reused + end, encoding="utf-8")
    assert observation(path) is None


def trace(
    path: Path,
    *,
    record: str,
    answer: str,
    column: int | None = None,
) -> Observation:
    digest = "a" * 64
    proof = (
        '{"context_sha256":"'
        + digest
        + '","sha256":"'
        + digest
        + '","role":"source","dependencies":[{"key":"provider","answer":"'
        + answer * 64
        + '"}]}'
        if answer
        else "null"
    )
    reason = "proven" if record == "reuse" else "fresh"
    parsed = ',"parse":"parsed"' if record == "visit" else ""
    findings = (
        f'[{{"path":"x.py","rule":"bool","item":"C.member","line":2,"column":{column},"message":"first"}}]'
        if column is not None
        else "[]"
    )
    begin = f'{{"record":"begin","head":"head","tree":"tree","runner_revision":"runner","inventory":[{{"path":"x.py","sha256":"{digest}"}}]}}\n'
    decision = f'{{"record":"{record}","path":"x.py","reason":"{reason}","findings":{findings},"proof":{proof}{parsed}}}\n'
    end = '{"record":"end","validation_seconds":0.01}\n'
    _ = path.write_text(begin + decision + end, encoding="utf-8")
    observed = observation(path)
    assert observed is not None
    return observed


def test_reuse_requires_matching_warm_dependency_answers(
    tmp_path: Path,
) -> None:
    baseline = trace(tmp_path / "baseline", record="visit", answer="")
    warm = trace(tmp_path / "warm", record="visit", answer="b")
    candidate = trace(tmp_path / "candidate", record="reuse", answer="c")
    assert (
        compare_observations(baseline, candidate, warm=warm)
        == "unproven reuse: x.py"
    )
    validated = trace(tmp_path / "candidate", record="reuse", answer="b")
    assert compare_observations(baseline, validated, warm=warm) is None


def test_raw_findings_compare_positions_when_both_runners_find_issues(
    tmp_path: Path,
) -> None:
    baseline = trace(tmp_path / "baseline", record="visit", answer="", column=1)
    candidate = trace(
        tmp_path / "candidate", record="visit", answer="", column=2
    )
    difference = compare_observations(baseline, candidate, warm=candidate)
    assert difference is not None
    assert "column=1" in difference
    assert "column=2" in difference


def test_warm_proof_content_must_match_the_warm_inventory(
    tmp_path: Path,
) -> None:
    path = tmp_path / "warm"
    _ = trace(path, record="visit", answer="b")
    contents = path.read_text(encoding="utf-8")
    changed = contents.replace("a" * 64, "c" * 64, 1)
    _ = path.write_text(changed, encoding="utf-8")
    assert observation(path) is None


def test_reuse_requires_the_proven_reason(tmp_path: Path) -> None:
    path = tmp_path / "candidate"
    _ = trace(path, record="reuse", answer="b")
    contents = path.read_text(encoding="utf-8")
    _ = path.write_text(
        contents.replace('"proven"', '"fresh"'), encoding="utf-8"
    )
    assert observation(path) is None
