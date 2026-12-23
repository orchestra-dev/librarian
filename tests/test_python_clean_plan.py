from hashlib import sha256
from pathlib import Path, PurePosixPath

from pygit2 import init_repository
from std.collections import FrozenList, FrozenOrderedDict

from librarian.shell.interfaces.verification import (
    PythonCleanDecision,
    PythonCleanEnforcement,
    PythonCleanPlan,
    PythonScanCompletion,
    python_clean_plan,
)


def _decision(
    plan: PythonCleanPlan,
    path: PurePosixPath,
) -> PythonCleanDecision:
    found = plan.decisions.get(path)
    assert found is not None
    return found


def test_clean_plan_rechecks_missing_imports(tmp_path: Path) -> None:
    _ = init_repository(tmp_path)
    caller = PurePosixPath("caller.py")
    _ = (tmp_path / caller).write_text("import provider")
    files = FrozenOrderedDict[PurePosixPath, str](((caller, "runtime"),))
    first = python_clean_plan(
        tmp_path,
        files=files,
        policy="",
        implementations=FrozenList(),
        enforced=PythonCleanEnforcement.ENFORCED,
    )
    assert not _decision(first, caller).reuse
    _ = first.read_file(caller)
    _ = first.reader(caller)("provider")
    first.report(caller, completion=PythonScanCompletion.COMPLETE, findings=0)
    assert first.finish()

    second = python_clean_plan(
        tmp_path,
        files=files,
        policy="",
        implementations=FrozenList(),
        enforced=PythonCleanEnforcement.ENFORCED,
    )
    assert _decision(second, caller).reuse
    _ = (tmp_path / "provider.py").write_text("Flag = bool")
    assert not second.finish()

    third = python_clean_plan(
        tmp_path,
        files=files,
        policy="",
        implementations=FrozenList(),
        enforced=PythonCleanEnforcement.ENFORCED,
    )
    assert not _decision(third, caller).reuse


def test_clean_plan_tracks_stub_precedence_and_unrelated_files(
    tmp_path: Path,
) -> None:
    _ = init_repository(tmp_path)
    caller = PurePosixPath("caller.py")
    unrelated = PurePosixPath("other.py")
    for file in (caller, unrelated):
        _ = (tmp_path / file).write_text("Flag = int")
    _ = (tmp_path / "provider.py").write_text("Flag = int")
    plan = python_clean_plan(
        tmp_path,
        files=FrozenOrderedDict((
            (caller, "runtime"),
            (unrelated, "runtime"),
        )),
        policy="",
        implementations=FrozenList(),
        enforced=PythonCleanEnforcement.ENFORCED,
    )
    _ = plan.reader(caller)("provider")
    for selected in (caller, unrelated):
        _ = plan.read_file(selected)
        plan.report(
            selected, completion=PythonScanCompletion.COMPLETE, findings=0
        )
    assert plan.finish()

    _ = (tmp_path / "provider.pyi").write_text("Flag = bool")
    next_plan = python_clean_plan(
        tmp_path,
        files=FrozenOrderedDict((
            (caller, "runtime"),
            (unrelated, "runtime"),
        )),
        policy="",
        implementations=FrozenList(),
        enforced=PythonCleanEnforcement.ENFORCED,
    )
    assert _decision(next_plan, caller).reason == "import-changed"
    assert _decision(next_plan, unrelated).reuse


def test_clean_plan_rejects_unknown_lookups_and_raw_findings(
    tmp_path: Path,
) -> None:
    _ = init_repository(tmp_path)
    unknown = PurePosixPath("unknown.py")
    finding = PurePosixPath("finding.py")
    _ = (tmp_path / unknown).write_text("import broken")
    _ = (tmp_path / finding).write_text("Flag = bool")
    _ = (tmp_path / "broken.py").write_text("Flag =")
    files = FrozenOrderedDict[PurePosixPath, str]((
        (unknown, "runtime"),
        (finding, "runtime"),
    ))
    first = python_clean_plan(
        tmp_path,
        files=files,
        policy="",
        implementations=FrozenList(),
        enforced=PythonCleanEnforcement.ENFORCED,
    )
    _ = first.read_file(unknown)
    _ = first.read_file(finding)
    _ = first.reader(unknown)("broken")
    first.report(unknown, completion=PythonScanCompletion.COMPLETE, findings=0)
    first.report(finding, completion=PythonScanCompletion.COMPLETE, findings=1)
    assert first.finish()
    assert not first.recorded
    second = python_clean_plan(
        tmp_path,
        files=files,
        policy="",
        implementations=FrozenList(),
        enforced=PythonCleanEnforcement.ENFORCED,
    )
    assert all(not decision.reuse for decision in second.decisions.values())


def test_clean_plan_requires_same_role_policy_and_enforcement(
    tmp_path: Path,
) -> None:
    root = tmp_path / "primary"
    _ = init_repository(root)
    caller = PurePosixPath("caller.py")
    _ = (root / caller).write_text("Flag = int")
    files = FrozenOrderedDict[PurePosixPath, str](((caller, "runtime"),))
    first = python_clean_plan(
        root,
        files=files,
        policy="on",
        implementations=FrozenList(),
        enforced=PythonCleanEnforcement.ENFORCED,
    )
    _ = first.read_file(caller)
    first.report(caller, completion=PythonScanCompletion.COMPLETE, findings=0)
    assert first.finish()
    assert caller in first.recorded

    role_changed = python_clean_plan(
        root,
        files=FrozenOrderedDict(((caller, "test"),)),
        policy="on",
        implementations=FrozenList(),
        enforced=PythonCleanEnforcement.ENFORCED,
    )
    assert _decision(role_changed, caller).reason == "role-changed"
    policy_changed = python_clean_plan(
        root,
        files=files,
        policy="off",
        implementations=FrozenList(),
        enforced=PythonCleanEnforcement.ENFORCED,
    )
    assert _decision(policy_changed, caller).reason == "context-changed"

    unenforced = python_clean_plan(
        root,
        files=files,
        policy="on",
        implementations=FrozenList(),
        enforced=PythonCleanEnforcement.UNENFORCED,
    )
    assert _decision(unenforced, caller).reason == "unenforced"


def test_clean_plan_rejects_foreign_evidence(tmp_path: Path) -> None:
    root = tmp_path / "primary"
    peer = tmp_path / "secondary"
    _ = init_repository(root)
    _ = init_repository(peer)
    caller = PurePosixPath("caller.py")
    _ = (root / caller).write_text("Flag = int")
    _ = (peer / caller).write_text("Flag = int")
    files = FrozenOrderedDict[PurePosixPath, str](((caller, "runtime"),))
    first = python_clean_plan(
        root,
        files=files,
        policy="on",
        implementations=FrozenList(),
        enforced=PythonCleanEnforcement.ENFORCED,
    )
    _ = first.read_file(caller)
    first.report(caller, completion=PythonScanCompletion.COMPLETE, findings=0)
    assert first.finish()

    relative_store = Path(".git/librarian/python-clean-v1")
    (stored,) = (root / relative_store).glob("*.json")
    (peer / relative_store).mkdir(parents=True)
    foreign = f"{sha256(str(peer).encode()).hexdigest()}.json"
    _ = (peer / relative_store / foreign).write_bytes(stored.read_bytes())
    copied = python_clean_plan(
        peer,
        files=files,
        policy="on",
        implementations=FrozenList(),
        enforced=PythonCleanEnforcement.ENFORCED,
    )
    assert not _decision(copied, caller).reuse


def test_clean_plan_discards_corrupt_evidence(tmp_path: Path) -> None:
    _ = init_repository(tmp_path)
    caller = PurePosixPath("caller.py")
    _ = (tmp_path / caller).write_text("Flag = int")
    files = FrozenOrderedDict[PurePosixPath, str](((caller, "runtime"),))
    first = python_clean_plan(
        tmp_path,
        files=files,
        policy="on",
        implementations=FrozenList(),
        enforced=PythonCleanEnforcement.ENFORCED,
    )
    _ = first.read_file(caller)
    first.report(caller, completion=PythonScanCompletion.COMPLETE, findings=0)
    assert first.finish()

    (stored,) = (tmp_path / ".git/librarian/python-clean-v1").glob("*.json")
    _ = stored.write_text("{")
    corrupt = python_clean_plan(
        tmp_path,
        files=files,
        policy="on",
        implementations=FrozenList(),
        enforced=PythonCleanEnforcement.ENFORCED,
    )
    assert not _decision(corrupt, caller).reuse


def _scanned(plan: PythonCleanPlan, caller: PurePosixPath) -> PythonCleanPlan:
    _ = plan.read_file(caller)
    plan.report(caller, completion=PythonScanCompletion.COMPLETE, findings=0)
    return plan


def test_rule_edits_and_drift_invalidate_clean_results(tmp_path: Path) -> None:
    _ = init_repository(tmp_path)
    caller = PurePosixPath("caller.py")
    _ = (tmp_path / caller).write_text("value = 42\n")
    rule = tmp_path / "rule.py"
    _ = rule.write_text("limit = 3\n")

    def plan() -> PythonCleanPlan:
        return python_clean_plan(
            tmp_path,
            files=FrozenOrderedDict(((caller, "runtime"),)),
            policy="",
            implementations=FrozenList((rule,)),
            enforced=PythonCleanEnforcement.ENFORCED,
        )

    assert _scanned(plan(), caller).finish()
    warm = plan()
    assert _decision(warm, caller).reuse
    _ = rule.write_text("limit = 4\n")
    assert not warm.finish()
    changed = _scanned(plan(), caller)
    assert _decision(changed, caller).reason == "context-changed"
    rule.unlink()
    assert not changed.finish()
    assert not changed.recorded
    assert _decision(plan(), caller).reason == "uncontrolled"
