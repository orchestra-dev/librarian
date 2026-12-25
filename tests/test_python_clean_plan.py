from pathlib import Path, PurePosixPath
from sys import get_int_max_str_digits, set_int_max_str_digits
from typing import Final
from warnings import catch_warnings

from pygit2 import init_repository
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.verification import LocalCheck
from librarian.shell.interfaces.verification import (
    PythonCleanDecision,
    PythonCleanPlan,
    PythonScanCompletion,
    python_clean_plan,
)

BOOLEAN: Final = LocalCheck("python bool-rules")
SYMBOLS: Final = LocalCheck("python symbol-rules")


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
        local=BOOLEAN,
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
        local=BOOLEAN,
    )
    assert _decision(second, caller).reuse
    _ = (tmp_path / "provider.py").write_text("Flag = bool")
    assert not second.finish()

    third = python_clean_plan(
        tmp_path,
        files=files,
        policy="",
        implementations=FrozenList(),
        local=BOOLEAN,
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
        local=BOOLEAN,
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
        local=BOOLEAN,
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
        local=BOOLEAN,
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
        local=BOOLEAN,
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
        local=BOOLEAN,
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
        local=BOOLEAN,
    )
    assert _decision(role_changed, caller).reason == "role-changed"
    policy_changed = python_clean_plan(
        root,
        files=files,
        policy="off",
        implementations=FrozenList(),
        local=BOOLEAN,
    )
    assert _decision(policy_changed, caller).reason == "context-changed"

    unenforced = python_clean_plan(
        root,
        files=files,
        policy="on",
        implementations=FrozenList(),
        local=None,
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
        local=BOOLEAN,
    )
    _ = first.read_file(caller)
    first.report(caller, completion=PythonScanCompletion.COMPLETE, findings=0)
    assert first.finish()

    relative_store = Path(".git/librarian/python-clean-v1")
    (stored,) = (root / relative_store).glob("*.json")
    original = python_clean_plan(
        peer,
        files=files,
        policy="on",
        implementations=FrozenList(),
        local=BOOLEAN,
    )
    assert _scanned(original, caller).finish()
    (foreign,) = (peer / relative_store).glob("*.json")
    _ = foreign.write_bytes(stored.read_bytes())
    copied = python_clean_plan(
        peer,
        files=files,
        policy="on",
        implementations=FrozenList(),
        local=BOOLEAN,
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
        local=BOOLEAN,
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
        local=BOOLEAN,
    )
    assert not _decision(corrupt, caller).reuse


def _scanned(plan: PythonCleanPlan, caller: PurePosixPath) -> PythonCleanPlan:
    _ = plan.read_file(caller)
    plan.report(caller, completion=PythonScanCompletion.COMPLETE, findings=0)
    return plan


def test_each_check_binds_its_own_verified_files(tmp_path: Path) -> None:
    _ = init_repository(tmp_path)
    caller = PurePosixPath("caller.py")
    _ = (tmp_path / caller).write_text("from vendor import Flag\n")

    def plan(check: LocalCheck) -> PythonCleanPlan:
        return python_clean_plan(
            tmp_path,
            files=FrozenOrderedDict(((caller, "runtime"),)),
            policy="same",
            implementations=FrozenList(),
            local=check,
        )

    first = plan(BOOLEAN)
    _ = first.reader(caller)("vendor")
    assert _scanned(first, caller).finish()
    assert first.binding is not None
    second = plan(SYMBOLS)
    assert not _decision(second, caller).reuse
    assert second.binding is None
    assert _scanned(second, caller).finish()
    assert second.binding is not None
    assert second.binding != first.binding
    assert plan(BOOLEAN).binding == first.binding
    assert plan(SYMBOLS).binding == second.binding
    _ = (tmp_path / "vendor.py").write_text("Flag = bool\n")
    assert plan(BOOLEAN).binding is None
    assert plan(SYMBOLS).binding == second.binding


def test_parser_changes_invalidate_reuse_and_publication(
    tmp_path: Path,
) -> None:
    _ = init_repository(tmp_path)
    caller = PurePosixPath("caller.py")
    _ = (tmp_path / caller).write_text("value = " + "1" * 1000 + "\n")

    def plan() -> PythonCleanPlan:
        return python_clean_plan(
            tmp_path,
            files=FrozenOrderedDict(((caller, "runtime"),)),
            policy="",
            implementations=FrozenList(),
            local=BOOLEAN,
        )

    original = get_int_max_str_digits()
    try:
        set_int_max_str_digits(4300)
        assert _scanned(plan(), caller).finish()
        warm = plan()
        assert _decision(warm, caller).reuse
        set_int_max_str_digits(640)
        assert not warm.finish()
        assert _decision(plan(), caller).reason == "context-changed"
        set_int_max_str_digits(4300)
        assert plan().binding == warm.binding
        with catch_warnings(action="error", category=SyntaxWarning):
            assert plan().binding is None
    finally:
        set_int_max_str_digits(original)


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
            local=BOOLEAN,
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


def test_new_helper_in_a_scanner_package_invalidates_its_proofs(
    tmp_path: Path,
) -> None:
    _ = init_repository(tmp_path)
    caller = PurePosixPath("caller.py")
    _ = (tmp_path / caller).write_text("value = 42\n")
    package = tmp_path / "scanner"
    nested = package / "shell"
    nested.mkdir(parents=True)
    _ = (package / "__init__.py").write_text("")

    def plan() -> PythonCleanPlan:
        return python_clean_plan(
            tmp_path,
            files=FrozenOrderedDict(((caller, "ordinary"),)),
            policy="",
            implementations=FrozenList((package,)),
            local=SYMBOLS,
        )

    assert _scanned(plan(), caller).finish()
    warm = plan()
    assert _decision(warm, caller).reuse
    helper = nested / "python_symbols.py"
    _ = helper.write_text("strategy = 1\n")
    assert not warm.finish()
    changed = plan()
    assert _decision(changed, caller).reason == "context-changed"
    assert changed.binding is None
    assert _scanned(changed, caller).finish()
    _ = helper.write_text("strategy = 2\n")
    assert _decision(plan(), caller).reason == "context-changed"


def _sample(tmp_path: Path, *, caller: PurePosixPath) -> tuple[Path, Path]:
    _ = init_repository(tmp_path)
    _ = (tmp_path / caller).write_text("from lib.defs import Flag\n")
    package = tmp_path / "lib"
    package.mkdir()
    parent = package / "__init__.py"
    _ = parent.write_text("enabled = True\n")
    _ = (package / "defs.py").write_text("Flag = int\n")
    rules = tmp_path / "rules"
    rules.mkdir()
    native = rules / "_language.so"
    _ = native.write_bytes(b"original")

    return parent, native


def test_replay_requires_unchanged_parsed_parents_and_native_rules(
    tmp_path: Path,
) -> None:
    caller = PurePosixPath("usage.py")
    parent, native = _sample(tmp_path, caller=caller)

    def plan() -> PythonCleanPlan:
        return python_clean_plan(
            tmp_path,
            files=FrozenOrderedDict(((caller, "runtime"),)),
            policy="",
            implementations=FrozenList((native.parent,)),
            local=SYMBOLS,
        )

    first = plan()
    _ = first.reader(caller)("lib.defs")
    assert _scanned(first, caller).finish()
    warm = plan()
    assert _decision(warm, caller).reuse
    _ = parent.write_text("enabled = (\n")
    assert not warm.finish()
    broken = plan()
    assert _decision(broken, caller).reason == "unknown-import"
    assert broken.binding is None
    _ = parent.write_text("enabled = True\n")
    _ = native.write_bytes(b"modified")
    changed = plan()
    assert _decision(changed, caller).reason == "context-changed"
    assert changed.binding is None
