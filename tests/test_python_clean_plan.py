from ast import parse
from os import utime
from pathlib import Path, PurePosixPath
from sys import get_int_max_str_digits, set_int_max_str_digits
from typing import Final
from warnings import catch_warnings

from pygit2 import init_repository
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.result import raised
lazy from std.collections import OrderedSet

from librarian.core.digests import chunks_digest
from librarian.core.verification import LocalCheck
from librarian.shell.interfaces.digests import DirectoryReads
from librarian.shell.interfaces.verification import (
    ParserEnvironment,
    PythonCleanDecision,
    PythonCleanPlan,
    PythonFeatureQuery,
    PythonScanCompletion,
    PythonScanPolicy,
    python_clean_plan,
)
from tests.calls import CallLog, call
lazy from librarian.core.symbol_kinds import ReadModule

BOOLEAN: Final = LocalCheck("python bool-rules")
SYMBOLS: Final = LocalCheck("python symbol-rules")
DEFAULT: Final = PythonScanPolicy(key="", implementations=FrozenList())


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
        policy=DEFAULT,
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
        policy=DEFAULT,
        local=BOOLEAN,
    )
    assert _decision(second, caller).reuse
    _ = (tmp_path / "provider.py").write_text("Flag = bool")
    assert not second.finish()

    third = python_clean_plan(
        tmp_path,
        files=files,
        policy=DEFAULT,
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
        policy=DEFAULT,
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
        policy=DEFAULT,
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
        policy=DEFAULT,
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
        policy=DEFAULT,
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
        policy=DEFAULT,
        local=BOOLEAN,
    )
    _ = first.read_file(caller)
    first.report(caller, completion=PythonScanCompletion.COMPLETE, findings=0)
    assert first.finish()
    assert caller in first.recorded

    role_changed = python_clean_plan(
        root,
        files=FrozenOrderedDict(((caller, "test"),)),
        policy=DEFAULT,
        local=BOOLEAN,
    )
    assert _decision(role_changed, caller).reason == "role-changed"
    policy_changed = python_clean_plan(
        root,
        files=files,
        policy=PythonScanPolicy(key="off", implementations=FrozenList()),
        local=BOOLEAN,
    )
    assert _decision(policy_changed, caller).reason == "context-changed"

    unenforced = python_clean_plan(
        root,
        files=files,
        policy=DEFAULT,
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
        policy=DEFAULT,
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
        policy=DEFAULT,
        local=BOOLEAN,
    )
    assert _scanned(original, caller).finish()
    (foreign,) = (peer / relative_store).glob("*.json")
    _ = foreign.write_bytes(stored.read_bytes())
    copied = python_clean_plan(
        peer,
        files=files,
        policy=DEFAULT,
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
        policy=DEFAULT,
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
        policy=DEFAULT,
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
            policy=DEFAULT,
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


def test_parser_inputs_require_the_same_files_within_a_command(
    tmp_path: Path,
) -> None:
    binary = tmp_path / "interpreter"
    _ = binary.write_bytes(b"first")
    version = binary.stat()
    marker = tmp_path / "command"
    marker.mkdir()
    shared = DirectoryReads(marker)
    parser = ParserEnvironment(
        settings="strict", files=FrozenOrderedSet((binary,))
    )
    original = chunks_digest(parser.chunks(reads=shared))
    assert original == chunks_digest(parser.chunks(reads=None))
    _ = binary.write_bytes(b"other")
    utime(binary, ns=(version.st_atime_ns, version.st_mtime_ns))
    edited = chunks_digest(parser.chunks(reads=shared))
    assert edited != original
    assert edited == chunks_digest(parser.chunks(reads=None))
    replacement = tmp_path / "replacement"
    _ = replacement.write_bytes(b"third")
    _ = replacement.replace(binary)
    assert chunks_digest(parser.chunks(reads=shared)) != edited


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
            policy=DEFAULT,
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
            policy=PythonScanPolicy(
                key="", implementations=FrozenList((rule,))
            ),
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
            policy=PythonScanPolicy(
                key="", implementations=FrozenList((package,))
            ),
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
            policy=PythonScanPolicy(
                key="", implementations=FrozenList((native.parent,))
            ),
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


CALLER: Final = PurePosixPath("caller.py")
PROVIDER: Final = (
    "__all__ = ['run']\n"
    "class Flag: enabled = 1\n"
    "@decorate\n"
    "async def run[T](text: T = 1) -> T:\n"
    "    return text.strip()\n"
)


def _caller_plan(tmp_path: Path) -> PythonCleanPlan:
    return python_clean_plan(
        tmp_path,
        files=FrozenOrderedDict(((CALLER, "runtime"),)),
        policy=DEFAULT,
        local=SYMBOLS,
    )


def _record_import(tmp_path: Path) -> PythonCleanPlan:
    _ = init_repository(tmp_path)
    _ = (tmp_path / CALLER).write_text("from facade import run\n")
    _ = (tmp_path / "facade.py").write_text("from provider import *\n")
    provider = tmp_path / "provider.py"
    _ = provider.write_text(PROVIDER)
    first = _caller_plan(tmp_path)
    source = raised(first.read_file(CALLER))
    kinds = first.reader(CALLER).symbols(parse(source), CALLER)
    fact = kinds.bound("run")
    assert fact is not None
    assert fact.file == provider
    first.report(CALLER, completion=PythonScanCompletion.COMPLETE, findings=0)
    assert first.finish()
    return first


def test_clean_caller_rebinds_only_an_uninspected_function_body(
    tmp_path: Path,
) -> None:
    first = _record_import(tmp_path)
    original = first.recorded.get(CALLER)
    assert original is not None
    assert "provider" in original.interfaces
    provider = tmp_path / "provider.py"
    _ = provider.write_text(PROVIDER.replace("strip", "lower"))
    changed = _caller_plan(tmp_path)
    decision = _decision(changed, CALLER)
    current = decision.evidence
    assert decision.reuse
    assert current is not None
    assert original.interfaces == current.interfaces
    assert original.imports != current.imports
    assert changed.binding != first.binding
    assert changed.finish()
    warm = _caller_plan(tmp_path)
    assert warm.binding == changed.binding
    assert _decision(warm, CALLER).reuse
    _ = provider.write_text(PROVIDER.replace("strip", "upper"))
    assert not warm.finish()


def test_imported_declarations_and_provider_choice_remain_required(
    tmp_path: Path,
) -> None:
    _ = _record_import(tmp_path)
    provider = tmp_path / "provider.py"
    for previous, replacement in (
        ("T = 1", "T = 2"),
        ("@decorate", "@another"),
        ("[T]", "[U]"),
        ("-> T", "-> U"),
        ("enabled = 1", "enabled = 2"),
        ("'run'", "'other'"),
        ("async def", "\nasync def"),
    ):
        _ = provider.write_text(PROVIDER.replace(previous, replacement))
        changed = _caller_plan(tmp_path)
        assert _decision(changed, CALLER).reason == "import-changed"
    _ = provider.write_text(PROVIDER.replace("strip()", "strip("))
    broken = _caller_plan(tmp_path)
    assert _decision(broken, CALLER).reason == "unknown-import"
    _ = provider.write_text(PROVIDER)
    _ = provider.with_suffix(".pyi").write_text(PROVIDER)
    shadowed = _caller_plan(tmp_path)
    assert _decision(shadowed, CALLER).reason == "import-changed"


def _inspect(
    plan: PythonCleanPlan,
    *,
    path: PurePosixPath,
    source: bytes,
) -> None:
    reader = plan.reader(path)
    index = reader.symbols(parse(source), path)
    fact = index.bound("run")
    assert fact is not None
    match path.stem:
        case "body":
            assert index.definition(fact) is not None
        case "raw":
            assert reader("provider").source is not None
        case "module":
            assert index.module("provider") is not None
        case "search":
            assert "provider" in index.module_evidence
        case "site":
            missing = parse("\nvalue", mode="eval")
            assert index.resolve(missing.body, module="provider") is None
        case "source":
            reader.require_source(PurePosixPath("provider.py"))
        case _:
            assert path == CALLER


def test_each_caller_proves_only_the_interface_it_observed(
    tmp_path: Path,
) -> None:
    _ = init_repository(tmp_path)
    provider = tmp_path / "provider.py"
    _ = provider.write_text("def run():\n    return value\n")
    readers = FrozenList(
        PurePosixPath(f"{kind}.py")
        for kind in ("body", "raw", "module", "search", "site", "source")
    )
    paths = FrozenList((CALLER, *readers))
    for file in paths:
        _ = (tmp_path / file).write_text("from provider import run\n")

    def plan() -> PythonCleanPlan:
        return python_clean_plan(
            tmp_path,
            files=FrozenOrderedDict((path, "runtime") for path in paths),
            policy=DEFAULT,
            local=BOOLEAN,
        )

    first = plan()
    for path in paths:
        source = raised(first.read_file(path))
        _inspect(first, path=path, source=source)
        first.report(path, completion=PythonScanCompletion.COMPLETE, findings=0)
    assert first.finish()
    assert FrozenList(first.recorded) == paths
    _ = provider.write_text("def run():\n    return other\n")
    changed = plan()
    assert _decision(changed, CALLER).reuse
    assert all(
        _decision(changed, path).reason == "import-changed" for path in readers
    )


def _feature_plan(
    root: Path,
    *,
    calls: CallLog,
    request: str = "feature",
) -> PythonCleanPlan:
    def provided(read: ReadModule) -> OrderedSet[str]:
        calls.add("evaluate", request)
        source = read("library").source
        return (
            FrozenOrderedSet((request,))
            if source is not None
            else FrozenOrderedSet()
        )

    return python_clean_plan(
        root,
        files=FrozenOrderedDict(((CALLER, "runtime"),)),
        policy=PythonScanPolicy(
            key="",
            implementations=FrozenList(),
            query=PythonFeatureQuery(key=request, evaluate=provided),
        ),
        local=SYMBOLS,
    )


def test_feature_answers_follow_their_own_reads_and_request(
    tmp_path: Path,
) -> None:
    _ = init_repository(tmp_path)
    _ = (tmp_path / CALLER).write_text("value = 1\n")
    calls = CallLog()
    first = _feature_plan(tmp_path, calls=calls)
    assert not first.provided
    assert _scanned(first, CALLER).finish()
    cold = call("evaluate", "feature")
    assert calls.calls == (cold,)
    warm = _feature_plan(tmp_path, calls=calls)
    assert warm.binding == first.binding
    assert _decision(warm, CALLER).reuse
    assert calls.calls == (cold,)
    _ = (tmp_path / "library.py").write_text("flag = 1\n")
    assert not warm.finish()
    added = _feature_plan(tmp_path, calls=calls)
    assert calls.calls == (cold, cold)
    assert "feature" in added.provided
    assert _decision(added, CALLER).reason == "context-changed"
    assert _scanned(added, CALLER).finish()
    assert added.binding != first.binding


def test_matching_feature_answer_keeps_clean_files_but_rebinds_its_inputs(
    tmp_path: Path,
) -> None:
    _ = init_repository(tmp_path)
    _ = (tmp_path / CALLER).write_text("value = 1\n")
    provider = tmp_path / "library.py"
    _ = provider.write_text("flag = 1\n")
    calls = CallLog()
    first = _feature_plan(tmp_path, calls=calls)
    assert _scanned(first, CALLER).finish()
    _ = provider.write_text("flag = 2\n")
    edited = _feature_plan(tmp_path, calls=calls)
    assert _decision(edited, CALLER).reuse
    assert edited.binding is None
    assert edited.finish()
    assert edited.binding is not None
    assert edited.binding != first.binding
    warm = _feature_plan(tmp_path, calls=calls)
    assert warm.binding == edited.binding
    assert len(calls.calls) == 2
    changed = _feature_plan(tmp_path, calls=calls, request="updated")
    assert _decision(changed, CALLER).reason == "context-changed"
    assert "updated" in changed.provided


def test_unproven_feature_queries_do_not_authorize_clean_scans(
    tmp_path: Path,
) -> None:
    _ = init_repository(tmp_path)
    _ = (tmp_path / CALLER).write_text("value = 1\n")
    provider = tmp_path / "library.py"
    calls = CallLog()
    first = _feature_plan(tmp_path, calls=calls)
    assert _scanned(first, CALLER).finish()
    _ = provider.write_text("flag = (\n")
    for _ in range(2):
        broken = _feature_plan(tmp_path, calls=calls)
        assert not broken.provided
        assert _decision(broken, CALLER).reason == "unknown-import"
        assert _scanned(broken, CALLER).finish()
        assert not broken.recorded
        assert broken.binding is None
    assert len(calls.calls) == 3
    unproven = _feature_plan(tmp_path, calls=calls)
    _ = provider.write_text("flag = 2\n")
    assert not unproven.finish()
