from os import environ, utime
from shutil import copytree, rmtree
from typing import Final, assert_never
lazy from collections.abc import Iterable, Iterator
lazy from pathlib import Path

import pytest
from pygit2 import Commit, Repository, Signature, init_repository
from pygit2.enums import ResetMode
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.command import Argv, executed
from std.effect import settled
from std.record import amend, record, to
from std.result import Ok, raised
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet
lazy from std.effect import Effect

from librarian.core import holds, units
from librarian.core.codemap import map_data, summary
from librarian.core.declarations import AlwaysRuns
from librarian.core.explanations import ChangedKey, UnchangedKey
from librarian.core.hermetic import (
    FixedInput,
    InputEffect,
    ProcessProfile,
    PytestResult,
    RunnerProfile,
)
from librarian.core.holds import Aspect, ReadFact
from librarian.core.indexers import RUST_ANALYZER, SCIP_PYTHON
from librarian.core.keys import Invocation, Pins, Snapshot, Version
from librarian.core.observations import Synced
from librarian.core.outcomes import Observed, Passed
from librarian.core.recordings import file_cases
from librarian.core.tree import File, Role
from librarian.core.units import (
    Check,
    Composed,
    EveryMutation,
    InFile,
    InPart,
    Interface,
    Local,
    Mutant,
    NamedTest,
    Recorded,
    RuleId,
    RuleTool,
    Tool,
    ToolName,
    Unit,
    Whole,
)
from librarian.shell.application import Librarian, publish_notes, sync_notes
from librarian.shell.infrastructure.shared.processes import (
    Inherit,
    Process,
    ProcessOutput,
    Stopped,
    start_process,
)
from librarian.shell.infrastructure.trees import TrackedTree
from librarian.shell.interfaces.library import Keys, MapRun, verification_map
from librarian.shell.outcome_plan import (
    OutcomePlan,
    Revision,
    UnitAddress,
    attest_plan,
    plan_json,
)
from librarian.shell.outcome_request import MainPublication
from librarian.shell.outcome_scope import OUTCOME_SCOPE
from librarian.shell.pytest_audit import AuditStatus, PytestRun
from librarian.shell.pytest_audit_trail import (
    READ_TRAIL,
    REPOSITORY,
    SESSION,
    TRAIL,
    AuditGap,
    ReadTrail,
)
from librarian.shell.runtime import run
from tests.examples import shop_files
from tests.indexer import RecordedIndex
from tests.scip_fixtures import doc
from tests.support import (
    PYTEST_READS,
    PYTHON,
    RECORDER,
    entry,
    push_head,
    repo_path,
)
from tools.recordings import recorded
lazy from librarian.core.reaches import UnitKey
lazy from librarian.core.scip import IndexerPin
lazy from librarian.core.symbols import SymbolId
lazy from librarian.core.units import Reach, Subject
lazy from librarian.shell.interfaces.library import UnitComparison

SHOP: Final = shop_files().repo.name
WHO: Final = Signature("fixture", "fixture@localhost", 0, 0)
REMOTE: Final = "origin"
BRANCH: Final = "main"
FETCHED: Final = f"+refs/heads/*:refs/remotes/{REMOTE}/*"
EVERY_CASE: Final = "*"
QUIET: Final = "-q -p no:cacheprovider"
REVERSED: Final = (
    f"{QUIET} tests/test_other.py tests/test_billing.py::test_lazy_first"
    " tests/test_billing.py::test_quote tests/test_billing.py::test_total"
)
PLAIN: Final = FrozenOrderedDict[str, str]()
RATES: Final = "shop/rates.json"
EDITED_RATES: Final = '{"vat": 1.25, "service": 2.0}\n'
REACHING_RATES: Final = FrozenOrderedSet(
    "pytest:tests/test_billing.py::test_total",
    "pytest:tests/test_billing.py::test_quote",
)
REACHING_SCALE: Final = FrozenOrderedSet(
    "pytest:tests/test_billing.py::test_lazy_first",
    "pytest:tests/test_other.py::test_lazy_second",
)
SAMPLE: Final = FrozenList(
    "tests/test_billing.py::test_total", "tests/test_billing.py::test_quote"
)
SAMPLED_RUN: Final = f"{QUIET} -rA {' '.join(SAMPLE)}"
SAMPLED: Final = FrozenOrderedSet.of(f"pytest:{node}" for node in SAMPLE)
OUTCOMES: Final = ("PASSED ", "FAILED ", "ERROR ")
GIT_CONFIG: Final = """[status]
\tshowUntrackedFiles = no
[core]
\tuntrackedCache = true
\texcludesFile = ~/ignored
[init]
\tdefaultBranch = trunk
"""
type Keyed = FrozenOrderedDict[str, UnitKey]
type Outcomes = FrozenOrderedSet[str]


def _check(name: str, reach: Reach) -> Check:
    return Check(
        tool=Tool(name=ToolName(name), version=Version("1")),
        rule=RuleTool(id=RuleId(name)),
        config=FrozenList(),
        reach=reach,
    )


LOCAL: Final = _check("local", Local())
INTERFACE: Final = _check("interface", Interface())
PYTEST: Final = _check("pytest", Recorded())
MUTMUT: Final = _check("mutmut", Composed(by=PYTEST))


@record
class Checkouts:
    origin: Path
    base: Path
    used: Keyed
    fresh: Keyed
    elsewhere: Keyed
    renamed: Keyed
    unnoted: Keyed
    reused: Keyed
    rehomed: Keyed
    rebuilt: Keyed
    configured: Keyed
    edited: Keyed
    edited_elsewhere: Keyed
    rerun: Keyed
    outcomes: Outcomes
    rerun_outcomes: Outcomes


def _environment(
    base: Path,
    name: str,
    extra: OrderedMapping[str, str] = PLAIN,
) -> FrozenOrderedDict[str, str]:
    home = base / "homes" / name
    return FrozenOrderedDict(
        ("PATH", environ.get("PATH", "")),
        ("HOME", str(home)),
        ("GIT_CONFIG_GLOBAL", str(home / ".gitconfig")),
        ("XDG_CACHE_HOME", str(home / "cache")),
        ("XDG_STATE_HOME", str(home / "state")),
        ("LANG", "C.UTF-8"),
        *extra.items(),
    )


def _committed(repository: Repository, message: str) -> None:
    repository.index.add_all()
    repository.index.write()
    _ = repository.create_commit(
        "HEAD",
        WHO,
        WHO,
        message,
        repository.index.write_tree(),
        [] if repository.head_is_unborn else [repository.head.target],
    )


def _origin(base: Path) -> Path:
    source = base / "source"
    _ = copytree(shop_files().repo, source)
    repository = init_repository(source, initial_head=BRANCH)
    _committed(repository, "fixture")
    origin = base / "origin.git"
    _ = init_repository(origin, bare=True, initial_head=BRANCH)
    _ = repository.remotes.create(REMOTE, str(origin))
    push_head(repository)
    return origin


def _cloned(origin: Path, clone: Path) -> Path:
    repository = init_repository(clone, initial_head=BRANCH)
    remote = repository.remotes.create(REMOTE, str(origin), FETCHED)
    _ = remote.fetch()
    tip = repository.lookup_reference(f"refs/remotes/{REMOTE}/{BRANCH}").target
    _ = repository.references.create(f"refs/heads/{BRANCH}", tip)
    repository.reset(tip, ResetMode.HARD)
    return clone


def _record(
    clone: Path,
    *,
    environment: OrderedMapping[str, str],
    output: ProcessOutput = ProcessOutput.DIAGNOSTIC,
) -> str:
    recording = start_process(
        Process(
            arguments=FrozenList(PYTHON, "-m", "pytest", "-p", RECORDER),
            cwd=clone,
            environment=FrozenOrderedDict(("PYTEST_ADDOPTS", QUIET))
            | FrozenOrderedDict.of(environment),
            output=output,
        )
    )
    return raised(recording > run)


def _audit_shop(
    keys: Keys,
    root: Path,
    *,
    directory: Path,
    environment: OrderedMapping[str, str],
    expected: int = 0,
) -> PytestRun:
    request = keys.pytest.prepare_audit(
        _function_units(keys), root=root, directory=directory
    )
    found = raised(
        Argv(PYTHON, "-m", "pytest", "-p", PYTEST_READS)
        >> executed(
            cwd=root,
            env=FrozenOrderedDict.of(environ)
            | FrozenOrderedDict(
                ("PYTEST_ADDOPTS", "-q"),
                ("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1"),
                ("PYTEST_XDIST_WORKER", ""),
                *request.environment.items(),
                ("SHOP_MODE", "standard"),
            )
            | FrozenOrderedDict.of(environment),
        )
        > run
    )
    assert found.status == expected
    assert (b"3 failed, 2 passed" if expected else b"5 passed") in found.stdout
    return PytestRun(request=request, status=found.status)


SHOP_PROFILE: Final = RunnerProfile(
    recipe=repo_path("pyproject.toml"),
    inputs=FrozenOrderedDict.of_pairs(
        (effect, FixedInput()) for effect in InputEffect
    ),
)
ENFORCED: Final = FrozenOrderedSet(SHOP_PROFILE)


def _function_units(keys: Keys) -> OrderedSequence[Unit]:
    invocation = Invocation(
        arguments=FrozenList(PYTHON, "-m", "pytest", "-p", PYTEST_READS)
    )
    return FrozenList.of(
        amend(
            unit,
            to(
                Unit,
                check=amend(
                    unit.check,
                    to(Check, execution=SHOP_PROFILE, invocation=invocation),
                ),
            ),
        )
        for unit in _units(keys)
        if isinstance(unit.subject, units.TestCase)
    )


def _matching_functions(keys: Keys) -> OrderedSet[str]:
    keyed = keys.unit_keys(_function_units(keys), enforced=ENFORCED)
    noted = keys.pytest.audited_outcomes(
        key for key in keyed.values() if isinstance(key, str)
    )
    return FrozenOrderedSet.of(
        f"pytest:{_where(unit.subject)}"
        for unit, key in keyed.items()
        if isinstance(key, str) and noted.get(key) is not None
    )


@record
class _AuditShops:
    baseline: Path
    reader: Path
    environment: FrozenOrderedDict[str, str]
    declared: str
    revision: holds.Commit


def _audit_shops(tmp_path: Path) -> _AuditShops:
    origin = _origin(tmp_path)
    baseline = _cloned(origin, tmp_path / "baseline")
    environment = _environment(
        tmp_path, "audit", FrozenOrderedDict((OUTCOME_SCOPE, BRANCH))
    )
    config = "pyproject.toml"
    declared = (baseline / config).read_text()
    without_data, _, _ = declared.partition("[tool.librarian]")
    _ = (baseline / config).write_text(without_data)
    repository = Repository(baseline)
    _committed(repository, "Omit the data declaration")
    push_head(repository)
    reader = _cloned(origin, tmp_path / "reader")
    return _AuditShops(
        baseline=baseline,
        reader=reader,
        environment=environment,
        declared=declared,
        revision=holds.Commit(str(repository.head.target)),
    )


def _share_checks(
    shops: _AuditShops,
    static: OrderedMapping[Unit, UnitKey],
) -> None:
    plan = OutcomePlan(
        commit=Revision(shops.revision),
        keys=FrozenList.of(
            UnitAddress(key) for key in static.values() if isinstance(key, str)
        ),
    )
    attest_plan(Repository(shops.baseline), plan)
    manifest = shops.baseline.parent / "checks.json"
    _ = manifest.write_text(plan_json(plan))
    _sync(shops.baseline, shops.environment)
    assert publish_notes(
        shops.baseline,
        operation=MainPublication(path=manifest),
        environment=shops.environment,
    )
    _sync(shops.reader, shops.environment)


def _before_audit(shops: _AuditShops, keys: Keys) -> Keys:
    wanted = _function_units(keys)
    static = keys.unit_keys(wanted, enforced=ENFORCED)
    keys.observe_all(
        FrozenOrderedDict.of_pairs(
            (key, Observed(outcome=Passed(), commit=shops.revision))
            for key in static.values()
            if isinstance(key, str)
        )
    )
    _share_checks(shops, static)
    _ = (shops.reader / RATES).write_text('{"vat": 1.50}\n')
    elsewhere = _keys(shops.reader, shops.environment)
    assert (
        elsewhere.unit_keys(_function_units(elsewhere), enforced=ENFORCED)
        == static
    )
    assert not _matching_functions(elsewhere)
    noted = elsewhere.outcomes(
        key for key in static.values() if isinstance(key, str)
    )
    assert len(noted) == len(static)
    assert all(outcome is not None for outcome in noted.values())
    return elsewhere


def _assert_audit_rejections(
    elsewhere: Keys,
    *,
    static: OrderedMapping[Unit, UnitKey],
) -> None:
    assert _matching_functions(elsewhere) == REACHING_SCALE
    evidence = elsewhere.analysis.explain(
        _function_units(elsewhere), enforced=ENFORCED
    )
    assert (
        FrozenOrderedSet.of(
            f"pytest:{_where(unit.subject)}"
            for unit, detail in evidence.items()
            if detail.rejection is not None
        )
        == REACHING_RATES
    )
    assert all(detail.execution is None for detail in evidence.values())
    report = verification_map(
        elsewhere,
        elsewhere,
        run=MapRun(
            base="other checkout",
            units=FrozenList.of(static),
            enforced=FrozenList.of(ENFORCED),
        ),
    )
    assert (
        sum("file audit rejected" in check.reason for check in report.checks)
        == 2
    )
    assert "file audit rejected" in summary(report)
    assert not any(check.reason.startswith("Reuse") for check in report.checks)
    billing = elsewhere.outcomes(
        key
        for unit, key in static.items()
        if f"pytest:{_where(unit.subject)}" in REACHING_RATES
        and isinstance(key, str)
    )
    assert len(billing) == len(REACHING_RATES)
    assert all(outcome is None for outcome in billing.values())


def test_a_pytest_read_prevents_reusing_a_stale_shop_pass(
    tmp_path: Path,
) -> None:
    shops = _audit_shops(tmp_path)
    keys = _keys(shops.baseline, shops.environment)
    wanted = _function_units(keys)
    static = keys.unit_keys(wanted, enforced=ENFORCED)
    execution = _audit_shop(
        keys,
        shops.baseline,
        directory=tmp_path,
        environment=shops.environment,
    )
    elsewhere = _before_audit(shops, keys)
    result = keys.pytest.audit(
        execution, commit=shops.revision, enforced=ENFORCED
    )
    assert FrozenOrderedSet.of(
        (f"pytest:{_where(unit.subject)}", str(path))
        for unit, finding in result.units.items()
        for path in finding.undeclared
    ) == FrozenOrderedSet.of((unit, RATES) for unit in REACHING_RATES)
    assert (
        _keys(shops.baseline, shops.environment).unit_keys(
            wanted, enforced=ENFORCED
        )
        == static
    )
    _share_checks(shops, static)
    _assert_audit_rejections(elsewhere, static=static)
    fast = shops.environment | FrozenOrderedDict(("SHOP_MODE", "fast"))
    rerun = _audit_shop(
        keys, shops.baseline, directory=tmp_path, environment=fast
    )
    _ = keys.pytest.audit(rerun, commit=shops.revision, enforced=ENFORCED)
    assert _matching_functions(keys) == REACHING_SCALE


def _audited_shop(shops: _AuditShops, *, directory: Path) -> Keys:
    root = shops.baseline
    _ = (root / "pyproject.toml").write_text(shops.declared)
    fixed = _keys(root, shops.environment)
    execution = _audit_shop(
        fixed, root, directory=directory, environment=shops.environment
    )
    blocked = fixed.pytest.audit(execution, commit=shops.revision)
    assert blocked.units
    assert all(
        isinstance(entry.key, AlwaysRuns)
        and entry.status is AuditStatus.UNKEYABLE
        for entry in blocked.units.values()
    )
    assert not _matching_functions(fixed)
    result = fixed.pytest.audit(
        execution, commit=shops.revision, enforced=ENFORCED
    )
    assert not result.gaps
    assert _matching_functions(fixed) == REACHING_RATES | REACHING_SCALE
    return fixed


def test_declaring_the_shop_read_restores_selective_reuse(
    tmp_path: Path,
) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    fixed = _audited_shop(shops, directory=tmp_path)
    functions = _function_units(fixed)
    approved = fixed.pytest.audited_outcomes(
        key
        for key in fixed.unit_keys(functions, enforced=ENFORCED).values()
        if isinstance(key, str)
    )
    run = MapRun(
        base=str(shops.revision),
        units=FrozenList.of(functions),
        reusable=FrozenOrderedDict.of(approved),
        enforced=FrozenList.of(ENFORCED),
    )
    _ = (root / RATES).write_text('{"vat": 1.50}\n')
    changed = _keys(root, shops.environment)
    assert _matching_functions(changed) == REACHING_SCALE
    report = verification_map(fixed, changed, run=run)
    assert sum(check.reason.startswith("Reuse") for check in report.checks) == 2
    assert (
        sum(
            RATES in " ".join(check.changed_inputs or ())
            for check in report.checks
        )
        == 2
    )
    assert map_data(report).checks == report.checks
    assert summary(report).count("Reuse recorded pass") == 2
    unenforced = amend(run, to(MapRun, enforced=FrozenList()))
    report_only = verification_map(fixed, changed, run=unenforced)
    assert not any(
        check.reason.startswith("Reuse") for check in report_only.checks
    )
    failure = _audit_shop(
        changed,
        root,
        directory=tmp_path,
        environment=shops.environment,
        expected=1,
    )
    _ = changed.pytest.audit(failure, commit=shops.revision, enforced=ENFORCED)
    assert _matching_functions(changed) == REACHING_SCALE


def test_removing_a_declaration_and_its_file_keeps_the_previous_checks_reachable(
    tmp_path: Path,
) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    manifest = root / "pyproject.toml"
    undeclared = manifest.read_text()
    _ = manifest.write_text(shops.declared)
    before = _keys(root, shops.environment)
    _ = manifest.write_text(undeclared)
    (root / RATES).unlink()
    after = _keys(root, shops.environment)
    run = MapRun(base="declared", units=FrozenList.of(_function_units(before)))
    view = map_data(verification_map(before, after, run=run))
    assert RATES in view.changed_files
    names = FrozenOrderedDict.of_pairs(
        (str(check.id), check.name) for check in view.checks
    )
    assert FrozenOrderedSet.of(
        (entry(names, edge.consumer), edge.kind)
        for edge in view.relationships
        if edge.input == RATES and edge.consumer in names
    ) == FrozenOrderedSet.of(
        (f"pytest · {test}", kind)
        for test in SAMPLE
        for kind in ("previous_lookup", "previous_read")
    )


def test_an_audit_can_only_publish_for_the_snapshot_it_checked(
    tmp_path: Path,
) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "pyproject.toml").write_text(shops.declared)
    original = _keys(root, shops.environment)
    passed = _audit_shop(
        original, root, directory=tmp_path, environment=shops.environment
    )
    _ = (root / RATES).write_text('{"vat": 1.50}\n')
    changed = _keys(root, shops.environment)
    wrong = changed.pytest.audit(
        passed, commit=shops.revision, enforced=ENFORCED
    )
    assert not _matching_functions(changed)
    assert wrong.gaps == (AuditGap.SNAPSHOT_CHANGED,)
    failed = _audit_shop(
        changed,
        root,
        directory=tmp_path,
        environment=shops.environment,
        expected=1,
    )
    unrelated = original.pytest.audit(
        failed, commit=shops.revision, enforced=ENFORCED
    )
    assert unrelated.gaps == (AuditGap.SNAPSHOT_CHANGED,)
    assert not _matching_functions(original)


def test_an_edit_during_pytest_invalidates_the_run(tmp_path: Path) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "pyproject.toml").write_text(shops.declared)
    _ = (root / "conftest.py").write_text(
        """from pathlib import Path


def pytest_sessionfinish():
    Path("shop/rates.json").write_text('{"vat": 1.50}')
"""
    )
    _committed(Repository(root), "Track the pytest configuration")
    keys = _keys(root, shops.environment, indexer=_with_setup())
    report = _audit_shop(
        keys, root, directory=tmp_path, environment=shops.environment
    )
    result = keys.pytest.audit(report, commit=shops.revision, enforced=ENFORCED)
    assert not _matching_functions(keys)
    assert result.gaps == (AuditGap.SNAPSHOT_CHANGED,)


def test_a_previously_absent_conftest_cannot_supply_a_passing_audit(
    tmp_path: Path,
) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "pyproject.toml").write_text(shops.declared)
    _ = (root / RATES).write_text('{"vat": 1.50}\n')
    keys = _keys(root, shops.environment)
    setup = root / "conftest.py"
    _ = setup.write_text(
        """import shop.billing


def free(items):
    return 5.0 * len(items)


shop.billing.total = free
"""
    )
    report = _audit_shop(
        keys, root, directory=tmp_path, environment=shops.environment
    )
    setup.unlink()
    wrong = keys.pytest.audit(report, commit=shops.revision, enforced=ENFORCED)
    assert not _matching_functions(keys)
    assert wrong.gaps == (AuditGap.SNAPSHOT_CHANGED,)
    _ = _audit_shop(
        keys,
        root,
        directory=tmp_path,
        environment=shops.environment,
        expected=1,
    )


def test_shared_pytest_setup_reads_protect_every_shop_function(
    tmp_path: Path,
) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "module-input.txt").write_text("module")
    _ = (root / "fixture-input.txt").write_text("fixture")
    _ = (root / "conftest.py").write_text(
        """from pathlib import Path
import pytest

MODULE = Path("module-input.txt").read_text()

@pytest.fixture(scope="session", autouse=True)
def shared():
    return Path("fixture-input.txt").read_text()
"""
    )
    _committed(Repository(root), "Track the pytest configuration")
    keys = _keys(root, shops.environment, indexer=_with_setup())
    execution = _audit_shop(
        keys, root, directory=tmp_path, environment=shops.environment
    )
    result = keys.pytest.audit(
        execution, commit=shops.revision, enforced=ENFORCED
    )
    assert not result.gaps
    assert FrozenOrderedSet.of(
        entry.status for entry in result.units.values()
    ) == FrozenOrderedSet(AuditStatus.UNDECLARED_READS)
    setup = FrozenOrderedSet("module-input.txt", "fixture-input.txt")
    assert all(
        not (setup - FrozenOrderedSet.of(map(str, entry.undeclared)))
        for entry in result.units.values()
    )
    assert not _matching_functions(keys)


CACHED_READ: Final = """from functools import cache

@cache
def notes():
    return open("notes.txt").read()

NOTES = notes()
"""


@pytest.mark.parametrize(
    "reading",
    FrozenList('NOTES = open("notes.txt").read()\n', CACHED_READ),
)
def test_a_read_a_module_keeps_rejects_only_tests_using_the_module(
    tmp_path: Path,
    reading: str,
) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "pyproject.toml").write_text(shops.declared)
    _ = (root / "notes.txt").write_text("read on import")
    module = root / "tests/test_other.py"
    _ = module.write_text(f"{module.read_text()}\n\n{reading}")
    _committed(Repository(root), "Read notes while a test module loads")
    keys = _keys(root, shops.environment)
    execution = _audit_shop(
        keys, root, directory=tmp_path, environment=shops.environment
    )
    _ = keys.pytest.audit(execution, commit=shops.revision, enforced=ENFORCED)
    assert _matching_functions(keys) == (
        REACHING_RATES | REACHING_SCALE
    ) - FrozenOrderedSet("pytest:tests/test_other.py::test_lazy_second")


STARTED: Final = """exec(
    compile("open('notes.txt').read()", __file__, "exec"),
    {"__name__": "__main__"},
)
"""
LOADING: Final = (
    ("import ctypes\n", REACHING_RATES | REACHING_SCALE),
    ("import ctypes\n\nctypes.CDLL('libc.so.6')\n", FrozenOrderedSet[str]()),
    (STARTED, FrozenOrderedSet[str]()),
)


@pytest.mark.parametrize(("setup", "reusable"), LOADING)
def test_only_loading_the_interpreter_itself_leaves_tests_reusable(
    tmp_path: Path,
    setup: str,
    reusable: OrderedSet[str],
) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "pyproject.toml").write_text(shops.declared)
    _ = (root / "notes.txt").write_text("read while starting")
    _ = (root / "conftest.py").write_text(setup)
    _committed(Repository(root), "Track the pytest configuration")
    keys = _keys(root, shops.environment, indexer=_with_setup())
    execution = _audit_shop(
        keys, root, directory=tmp_path, environment=shops.environment
    )
    _ = keys.pytest.audit(execution, commit=shops.revision, enforced=ENFORCED)
    assert _matching_functions(keys) == reusable


def test_an_unavailable_pytest_trail_publishes_no_outcome(
    tmp_path: Path,
) -> None:
    shops = _audit_shops(tmp_path)
    keys = _keys(shops.baseline, shops.environment)
    request = keys.pytest.prepare_audit(
        _function_units(keys), root=shops.baseline, directory=tmp_path
    )
    trail = request.trail
    trail.unlink()
    execution = PytestRun(request=request, status=0)
    for _ in range(2):
        result = keys.pytest.audit(
            execution, commit=shops.revision, enforced=ENFORCED
        )
        assert result.gaps == (AuditGap.TRAIL_UNAVAILABLE,)
        assert FrozenOrderedSet.of(
            entry.status for entry in result.units.values()
        ) == FrozenOrderedSet(AuditStatus.INCOMPLETE)
        assert not _matching_functions(keys)
        _ = trail.write_text("{")


def test_malformed_audit_fields_cannot_publish_passes(tmp_path: Path) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "pyproject.toml").write_text(shops.declared)
    keys = _keys(root, shops.environment)
    execution = _audit_shop(
        keys, root, directory=tmp_path, environment=shops.environment
    )
    path = execution.request.trail
    original = path.read_text()
    trail = raised(READ_TRAIL.parse(original))
    first = next(iter(trail.cases)).test
    for field, invalid in (
        ('"status":0', '"status":false'),
        ('"version":1', '"version":true'),
        (f'"test":"{first}"', '"test":12'),
        (f'"test":"{first}"', '"test":[]'),
    ):
        damaged = original.replace(field, invalid, 1)
        assert damaged != original
        _ = path.write_text(damaged)
        result = keys.pytest.audit(
            execution, commit=shops.revision, enforced=ENFORCED
        )
        assert result.gaps == (AuditGap.TRAIL_UNAVAILABLE,)
        assert not _matching_functions(keys)
    _ = path.write_text(original)
    restored = keys.pytest.audit(
        execution, commit=shops.revision, enforced=ENFORCED
    )
    assert not restored.gaps
    assert _matching_functions(keys) == REACHING_RATES | REACHING_SCALE


def test_an_unbound_audit_cannot_reject_other_runs(tmp_path: Path) -> None:
    shops = _audit_shops(tmp_path)
    keys = _keys(shops.baseline, shops.environment)
    execution = _audit_shop(
        keys, shops.baseline, directory=tmp_path, environment=shops.environment
    )
    path = execution.request.trail
    original = path.read_text()
    trail = raised(READ_TRAIL.parse(original))
    unbound = amend(
        trail, to(ReadTrail, gaps=FrozenList(AuditGap.TRAIL_UNAVAILABLE))
    )
    document = raised(READ_TRAIL.render(unbound))
    _ = path.write_text(document)
    result = keys.pytest.audit(
        execution, commit=shops.revision, enforced=ENFORCED
    )
    assert result.gaps == (AuditGap.TRAIL_UNAVAILABLE,)
    explanations = keys.analysis.explain(
        _function_units(keys), enforced=ENFORCED
    )
    assert all(detail.rejection is None for detail in explanations.values())
    assert not _matching_functions(keys)


def test_unobserved_file_access_rejects_reuse_across_the_pytest_run(
    tmp_path: Path,
) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "conftest.py").write_text(
        """import sqlite3
import subprocess
import sys

sqlite3.connect("native.sqlite").close()
subprocess.run([sys.executable, "-c", "pass"], check=True)
"""
    )
    _committed(Repository(root), "Track the pytest configuration")
    keys = _keys(root, shops.environment, indexer=_with_setup())
    execution = _audit_shop(
        keys, root, directory=tmp_path, environment=shops.environment
    )
    result = keys.pytest.audit(
        execution, commit=shops.revision, enforced=ENFORCED
    )
    assert FrozenOrderedSet.of(result.gaps) == FrozenOrderedSet(
        AuditGap.NATIVE_IO, AuditGap.SUBPROCESS
    )
    assert not _matching_functions(keys)


def test_a_subprocess_in_one_test_rejects_only_that_test(
    tmp_path: Path,
) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "pyproject.toml").write_text(shops.declared)
    _ = (root / "conftest.py").write_text(
        """import socket
import subprocess
import sys
import pytest

@pytest.fixture(autouse=True)
def reaching(request):
    if request.node.originalname == "test_quote":
        subprocess.run([sys.executable, "-c", "pass"], check=True)
    if request.node.name == "test_lazy_second":
        socket.getaddrinfo("localhost", 80)
"""
    )
    _committed(Repository(root), "Track the pytest configuration")
    keys = _keys(root, shops.environment, indexer=_with_setup())
    execution = _audit_shop(
        keys, root, directory=tmp_path, environment=shops.environment
    )
    result = keys.pytest.audit(
        execution, commit=shops.revision, enforced=ENFORCED
    )
    assert not result.gaps
    assert _matching_functions(keys) == FrozenOrderedSet(
        "pytest:tests/test_billing.py::test_total",
        "pytest:tests/test_billing.py::test_lazy_first",
    )


SHARED_LAUNCH: Final = """import subprocess
import sys
from threading import Thread
import pytest

def launch():
    subprocess.run([sys.executable, "-c", "pass"], check=True)

@pytest.fixture(scope="session")
def launched():
    launch()

@pytest.fixture(autouse=True)
def reaching(request):
    if request.node.originalname in {"test_quote", "test_lazy_first"}:
        request.getfixturevalue("launched")
    if request.node.name == "test_lazy_second":
        worker = Thread(target=launch)
        worker.start()
        worker.join()
"""


SERIAL: Final = FrozenOrderedDict[str, str]()
PARALLEL: Final = FrozenOrderedDict(("PYTEST_ADDOPTS", "-q -p xdist -n 2"))


def _shared_launch(
    tmp_path: Path,
    *,
    conftest: str,
    options: OrderedMapping[str, str] = SERIAL,
) -> OrderedSet[str]:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "pyproject.toml").write_text(shops.declared)
    _ = (root / "conftest.py").write_text(conftest)
    _committed(Repository(root), "Track the pytest configuration")
    keys = _keys(root, shops.environment, indexer=_with_setup())
    execution = _audit_shop(
        keys,
        root,
        directory=tmp_path,
        environment=FrozenOrderedDict.of(shops.environment) | options,
    )
    _ = keys.pytest.audit(execution, commit=shops.revision, enforced=ENFORCED)
    return _matching_functions(keys)


@pytest.mark.parametrize("options", FrozenList(SERIAL, PARALLEL))
def test_a_launch_in_shared_setup_rejects_every_test_that_uses_it(
    tmp_path: Path,
    options: OrderedMapping[str, str],
) -> None:
    assert _shared_launch(
        tmp_path, conftest=SHARED_LAUNCH, options=options
    ) == FrozenOrderedSet("pytest:tests/test_billing.py::test_total")


def test_parallel_workers_keep_every_clean_test(tmp_path: Path) -> None:
    assert (
        _shared_launch(tmp_path, conftest="", options=PARALLEL)
        == REACHING_RATES | REACHING_SCALE
    )


LAUNCH_FOR_WORKER: Final = """def pytest_configure_node(node):
    open(__file__).close()
    subprocess.run([sys.executable, "-c", "pass"], check=True)
"""
LOSE_WORKER: Final = """def pytest_sessionfinish(session):
    if hasattr(session.config, "workerinput"):
        worker = os.environ["PYTEST_XDIST_WORKER"]
        trail = os.environ["LIBRARIAN_PYTEST_READS"]
        os.mkdir(f"{trail}.{worker}")
"""


@pytest.mark.parametrize("launch", FrozenList(LAUNCH_FOR_WORKER, LOSE_WORKER))
def test_a_parallel_run_with_unrecorded_work_keeps_no_test(
    tmp_path: Path,
    launch: str,
) -> None:
    conftest = f"import os\nimport subprocess\nimport sys\n\n{launch}"
    assert not _shared_launch(tmp_path, conftest=conftest, options=PARALLEL)


def test_shared_setup_that_looks_up_fixtures_rejects_the_whole_run(
    tmp_path: Path,
) -> None:
    looking = SHARED_LAUNCH.replace("def launched():", "def launched(request):")
    assert not _shared_launch(tmp_path, conftest=looking)


POOLED: Final = """import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
import pytest

POOL = ThreadPoolExecutor(1)

def launch():
    subprocess.run([sys.executable, "-c", "pass"], check=True)

@pytest.fixture(autouse=True)
def reaching(request):
    if request.node.originalname == "test_total":
        POOL.submit(int).result()
    if request.node.originalname == "test_quote":
        POOL.submit(launch).result()
"""


def test_work_on_a_kept_thread_rejects_the_test_that_started_the_thread_too(
    tmp_path: Path,
) -> None:
    assert _shared_launch(tmp_path, conftest=POOLED) == REACHING_SCALE


def test_work_on_a_thread_older_than_the_tests_rejects_the_whole_run(
    tmp_path: Path,
) -> None:
    older = f"{POOLED}\nPOOL.submit(int).result()\n"
    assert not _shared_launch(tmp_path, conftest=older)


def test_a_launch_behind_a_cached_function_rejects_the_whole_run(
    tmp_path: Path,
) -> None:
    cached = SHARED_LAUNCH.replace(
        "def launch():", "from functools import cache\n\n@cache\ndef launch():"
    )
    assert not _shared_launch(tmp_path, conftest=cached)


SCRATCH: Final = """import tempfile
from pathlib import Path
import pytest

@pytest.fixture(autouse=True)
def scratch(tmp_path):
    note = tmp_path / "note.txt"
    note.write_text("made here")
    assert note.read_text() == "made here"
    folder = Path(tempfile.mkdtemp())
    (folder / "more.txt").write_text("also made here")
    assert (folder / "more.txt").read_text() == "also made here"
"""


def test_files_a_run_creates_outside_the_repository_are_not_its_inputs(
    tmp_path: Path,
) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "pyproject.toml").write_text(shops.declared)
    _ = (root / "conftest.py").write_text(SCRATCH)
    _committed(Repository(root), "Track the pytest configuration")
    keys = _keys(root, shops.environment, indexer=_with_setup())
    execution = _audit_shop(
        keys, root, directory=tmp_path, environment=shops.environment
    )
    result = keys.pytest.audit(
        execution, commit=shops.revision, enforced=ENFORCED
    )
    assert not result.gaps
    assert len(_matching_functions(keys)) == len(_function_units(keys))


LIBRARIES: Final = """import os
from importlib.metadata import version
from pathlib import Path
import pytest

@pytest.fixture(autouse=True)
def libraries():
    assert version("pytest")
    assert Path(os.__file__).read_text()
    assert Path(pytest.__file__).read_text()
"""


def test_installed_library_reads_block_reuse_without_a_lock_file_in_the_key(
    tmp_path: Path,
) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "pyproject.toml").write_text(shops.declared)
    _ = (root / "conftest.py").write_text(LIBRARIES)
    _committed(Repository(root), "Track the pytest configuration")
    keys = _keys(root, shops.environment, indexer=_with_setup())
    execution = _audit_shop(
        keys, root, directory=tmp_path, environment=shops.environment
    )
    result = keys.pytest.audit(
        execution, commit=shops.revision, enforced=ENFORCED
    )
    assert not result.gaps
    assert all(
        unit.status is AuditStatus.UNRESOLVED_READS
        for unit in result.units.values()
    )
    assert not _matching_functions(keys)


def test_a_file_from_outside_the_repository_rejects_only_tests_reading_it(
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "pyproject.toml").write_text(shops.declared)
    foreign = tmp_path_factory.mktemp("elsewhere") / "foreign.txt"
    _ = foreign.write_text("made before the run")
    _ = (root / "conftest.py").write_text(
        f"""from pathlib import Path
import pytest

@pytest.fixture(autouse=True)
def reaching(request):
    if request.node.originalname == "test_quote":
        assert Path({str(foreign)!r}).read_text()
"""
    )
    _committed(Repository(root), "Track the pytest configuration")
    keys = _keys(root, shops.environment, indexer=_with_setup())
    execution = _audit_shop(
        keys, root, directory=tmp_path, environment=shops.environment
    )
    _ = keys.pytest.audit(execution, commit=shops.revision, enforced=ENFORCED)
    assert _matching_functions(keys) == (
        REACHING_RATES | REACHING_SCALE
    ) - FrozenOrderedSet("pytest:tests/test_billing.py::test_quote")


def test_a_nested_project_records_tests_and_reads_from_the_repository_root(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    project = repository / "part"
    project.mkdir(parents=True)
    _ = (repository / "shared.txt").write_text("shared")
    _ = (project / "pytest.ini").write_text("[pytest]\n")
    _ = (project / "test_nested.py").write_text(
        """from pathlib import Path

def test_reads():
    assert Path("../shared.txt").read_text() == "shared"
"""
    )
    trail = tmp_path / "trail.json"
    found = raised(
        Argv(PYTHON, "-m", "pytest", "-p", PYTEST_READS)
        >> executed(
            cwd=project,
            env=FrozenOrderedDict.of(environ)
            | FrozenOrderedDict(
                ("PYTEST_ADDOPTS", "-q"),
                ("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1"),
                ("PYTEST_XDIST_WORKER", ""),
                (TRAIL, str(trail)),
                (SESSION, "nested"),
                (REPOSITORY, str(repository)),
            ),
        )
        > run
    )
    assert not found.status
    text = trail.read_text()
    recorded = raised(READ_TRAIL.parse(text))
    assert recorded.root == str(repository)
    assert FrozenList.of(str(case.test) for case in recorded.cases) == (
        "part/test_nested.py::test_reads",
    )
    assert FrozenList.of(
        (str(each.path), str(each.test)) for each in recorded.reads
    ) == (("shared.txt", "part/test_nested.py::test_reads"),)
    assert AuditGap.UNSUPPORTED_RUN not in recorded.gaps


def test_a_symlinked_shop_input_blocks_audited_reuse(tmp_path: Path) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "pyproject.toml").write_text(shops.declared)
    before = _keys(root, shops.environment)
    assert repo_path(RATES) in before.session.graph.configs.settings
    rates = root / RATES
    actual = rates.with_name("actual.json")
    _ = actual.write_bytes(rates.read_bytes())
    rates.unlink()
    rates.symlink_to(actual.name)
    keys = _keys(root, shops.environment)
    refreshed = before.refreshed()
    assert isinstance(refreshed, Keys)
    assert repo_path(RATES) not in keys.session.graph.configs.settings
    assert refreshed.session == keys.session
    execution = _audit_shop(
        keys,
        root,
        directory=tmp_path,
        environment=shops.environment,
    )
    result = keys.pytest.audit(
        execution, commit=shops.revision, enforced=ENFORCED
    )
    assert result.gaps == (AuditGap.UNRESOLVED_PATH,)
    assert not _matching_functions(keys)


def _sync(clone: Path, environment: OrderedMapping[str, str]) -> None:
    assert isinstance(
        sync_notes(clone, remote=REMOTE, environment=environment), Synced
    )


def _indexed() -> RecordedIndex:
    return RecordedIndex(data=recorded(shop_files()).index)


def _with_setup() -> RecordedIndex:
    return RecordedIndex(data=recorded(shop_files()).index + doc("conftest.py"))


def _keys(
    clone: Path,
    environment: OrderedMapping[str, str],
    *,
    indexer: RecordedIndex | None = None,
) -> Keys:
    librarian = Librarian.at(clone, environment=environment)
    assert librarian is not None
    chosen = indexer if indexer is not None else _indexed()
    keys = Keys.opened(amend(librarian, to(Librarian, indexer=chosen)))
    assert isinstance(keys, Keys)
    return keys


def _shop_runner(clone: Path, *, mode: str) -> Keys:
    environment = _environment(
        clone.parent, mode, FrozenOrderedDict(("SHOP_MODE", mode))
    )
    librarian = Librarian.at(clone, environment=environment)
    assert librarian is not None

    def start(process: Process) -> Effect[str, Stopped]:
        if process.inherit is Inherit.NONE:
            revised_process = amend(
                process,
                to(
                    Process,
                    arguments=FrozenList(PYTHON, *process.arguments[1:]),
                ),
            )
            return start_process(
                revised_process,
                inherited=environment,
            )
        return settled(Ok(""))

    tracked_tree = TrackedTree.of(Repository(clone))
    tree = amend(tracked_tree, to(TrackedTree, start=start))
    indexer = _indexed()
    keys = Keys.opened(
        amend(librarian, to(Librarian, indexer=indexer, tree=tree))
    )
    assert isinstance(keys, Keys)
    return keys


def test_shop_quotes_use_the_tracked_tree_in_both_caller_environments(
    tmp_path: Path,
) -> None:
    clone = _cloned(_origin(tmp_path), tmp_path / "run" / SHOP)
    _ = (clone / RATES).write_text('{"vat": 1.50, "service": 2.0}\n')
    profile = ProcessProfile()
    selected = FrozenList("tests/test_billing.py::test_quote")
    ordinary = _shop_runner(clone, mode="ordinary")
    fast = _shop_runner(clone, mode="fast")
    quote = next(
        unit
        for unit in _units(ordinary)
        if isinstance(unit.subject, units.TestCase)
        and str(unit.subject.test.id).endswith("::test_quote")
    )
    profiled = amend(
        quote, to(Unit, check=amend(quote.check, to(Check, execution=profile)))
    )
    assert ordinary.analysis.static_unit_keys((
        profiled,
    )) == fast.analysis.static_unit_keys((profiled,))
    item_unit_keys = entry(ordinary.unit_keys((profiled,)), profiled)
    assert isinstance(item_unit_keys, AlwaysRuns)
    failed = ordinary.pytest.run(selected, profile=profile)
    assert isinstance(failed, PytestResult)
    assert failed.exit_code == 1
    assert InputEffect.CLOCK in failed.limitation.inputs
    assert fast.pytest.run(selected, profile=profile) == failed


def _cases(keys: Keys, file: File) -> OrderedSequence[units.TestCase]:
    session = keys.session
    graph = session.graph
    return FrozenList.of(
        units.TestCase(test=test, case=None)
        for each in file_cases(
            file.path,
            graph=graph,
            collection=session.collection.for_path(file.path),
        )
        or ()
        if (test := graph.by_id.get(each.test)) is not None
    )


def _file_units(keys: Keys, file: File) -> Iterator[Unit]:
    yield Unit(check=LOCAL, subject=InFile(file=file))
    yield Unit(check=INTERFACE, subject=InFile(file=file))
    if file.role is Role.TEST:
        yield Unit(check=PYTEST, subject=NamedTest(file=file, name=EVERY_CASE))
        for case in _cases(keys, file):
            yield Unit(check=PYTEST, subject=case)
    match keys.symbols_in(file):
        case FrozenList() as symbols if file.role is Role.SOURCE:
            for symbol in symbols:
                yield Unit(
                    check=MUTMUT,
                    subject=Mutant(symbol=symbol, mutation=EveryMutation()),
                )
        case _:
            pass


def _units(keys: Keys) -> FrozenList[Unit]:
    return FrozenList(
        Unit(check=LOCAL, subject=Whole()),
        *(
            unit
            for node in keys.tree.nodes.values()
            if isinstance(node, File)
            for unit in _file_units(keys, node)
        ),
    )


def _repinned(keys: Keys, pin: IndexerPin) -> Keys:
    snapshot = keys.session
    pins = FrozenList(
        *(each for each in snapshot.pins.indexers if each.name != pin.name), pin
    )
    session = amend(
        snapshot,
        to(Snapshot, pins=amend(snapshot.pins, to(Pins, indexers=pins))),
    )
    return amend(
        keys,
        to(
            Keys,
            session=session,
        ),
    )


def test_shop_keys_ignore_rust_analyzer_and_recover_after_a_python_pin_revert(
    tmp_path: Path,
) -> None:
    clone = _cloned(_origin(tmp_path), tmp_path / SHOP)
    keys = _keys(clone, _environment(tmp_path, "pins"))
    wanted = _units(keys)
    baseline = keys.analysis.static_unit_keys(wanted)
    assert all(isinstance(key, str) for key in baseline.values())
    rust = _repinned(
        keys, amend(RUST_ANALYZER, to(IndexerPin, version="other"))
    )
    python = _repinned(
        keys, amend(SCIP_PYTHON, to(IndexerPin, version="other"))
    )
    assert rust.analysis.static_unit_keys(wanted) == baseline
    changed = python.analysis.static_unit_keys(wanted)
    assert FrozenOrderedSet.of(
        unit for unit in wanted if entry(changed, unit) != entry(baseline, unit)
    ) == FrozenOrderedSet.of(unit for unit in wanted if unit.check != LOCAL)
    assert (
        _repinned(python, SCIP_PYTHON).analysis.static_unit_keys(wanted)
        == baseline
    )


def _case(test: SymbolId, case: str | None) -> str:
    return f"{test}[{case}]" if case is not None else str(test)


def _where(subject: Subject) -> str:
    match subject:
        case Whole():
            return "whole"
        case InPart(part=part):
            return str(part)
        case InFile(file=file):
            return str(file.path)
        case NamedTest(file=file, name=name):
            return f"{file.path}::{name}"
        case units.TestCase(test=test, case=case):
            return _case(test.id, case)
        case Mutant(symbol=symbol):
            return str(symbol.id)
        case _:
            assert_never(subject)


def _keyed(clone: Path, environment: OrderedMapping[str, str]) -> Keyed:
    return _labels(_keys(clone, environment))


def _labels(keys: Keys) -> Keyed:
    found = keys.analysis.static_unit_keys(_units(keys))
    return FrozenOrderedDict.of_pairs(
        (f"{unit.check.tool.name}:{_where(unit.subject)}", key)
        for unit, key in found.items()
    )


def _noted(
    origin: Path,
    clone: Path,
    environment: OrderedMapping[str, str],
) -> Keyed:
    _ = _cloned(origin, clone)
    _sync(clone, environment)
    return _keyed(clone, environment)


def _branched(origin: Path, clone: Path) -> Path:
    repository = Repository(_cloned(origin, clone))
    billing = clone / "shop/billing.py"
    _ = billing.write_text(
        billing.read_text().replace(
            "return sum(price(item) for item in items)",
            "return sum(item * 1.25 for item in items)",
        )
    )
    _ = repository.branches.local.create("other", repository.head.peel(Commit))
    repository.set_head("refs/heads/other")
    _committed(repository, "other")
    return clone


def _written(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(text, encoding="utf-8")


def _detoured(clone: Path) -> None:
    repository = Repository(clone)
    lazy = clone / "shop/lazy.py"
    original = lazy.read_text()
    _ = lazy.write_text(original.replace("SCALE = 3", "SCALE = 4"))
    _committed(repository, "detour")
    _ = lazy.write_text(original)
    _committed(repository, "back")


def _used(
    origin: Path,
    clone: Path,
    *,
    base: Path,
    environment: OrderedMapping[str, str],
) -> Keyed:
    used = _cloned(origin, clone)
    _detoured(used)
    _ = _keyed(used, environment)
    _ = _record(
        used,
        environment=FrozenOrderedDict.of(environment)
        | FrozenOrderedDict(
            ("SHOP_MODE", "fast"), ("PYTEST_ADDOPTS", REVERSED)
        ),
    )
    _ = _record(used, environment=environment)
    _sync(used, environment)
    other_environment = _environment(base, "other")
    other = _branched(origin, base / "other" / SHOP)
    _sync(other, other_environment)
    _ = _record(other, environment=other_environment)
    _sync(other, other_environment)
    _sync(used, environment)
    return _keyed(used, environment)


def _rebuilt(clone: Path, environment: OrderedMapping[str, str]) -> Keyed:
    rmtree(clone / ".git" / "librarian")
    return _keyed(clone, environment)


def _untracked(clone: Path) -> None:
    _written(
        clone / "shop/untracked.py", "def untracked() -> int:\n    return 1\n"
    )
    _written(
        clone / "tests/test_untracked.py",
        "def test_untracked() -> None:\n    assert True\n",
    )


def _configured(origin: Path, base: Path) -> Keyed:
    home = base / "homes" / "configured"
    environment = _environment(
        base,
        "configured",
        FrozenOrderedDict(
            ("PYTHONDONTWRITEBYTECODE", "1"), ("SHOP_CACHE", "warm")
        ),
    )
    _written(home / ".gitconfig", GIT_CONFIG)
    _written(home / "ignored", "*.log\n")
    _written(home / "cache" / "librarian" / "stale.db", "stale")
    clone = _cloned(origin, base / "configured" / SHOP)
    _sync(clone, environment)
    _written(clone / ".git/info/exclude", "scratch/\n")
    _written(clone / "scratch/notes.py", "NOTES = 1\n")
    _written(clone / "build.log", "built\n")
    _written(clone / "shop/__pycache__/billing.cpython-312.pyc", "stale")
    _written(clone / ".pytest_cache/v/cache/lastfailed", "{}\n")
    _untracked(clone)
    return _keyed(clone, environment)


def _edited(
    origin: Path,
    clone: Path,
    environment: OrderedMapping[str, str],
) -> Keyed:
    _ = _cloned(origin, clone)
    _sync(clone, environment)
    _ = (clone / RATES).write_text(EDITED_RATES)
    return _keyed(clone, environment)


def _outcomes(clone: Path, environment: OrderedMapping[str, str]) -> Outcomes:
    found = _record(
        clone,
        environment=FrozenOrderedDict.of(environment)
        | FrozenOrderedDict(("PYTEST_ADDOPTS", SAMPLED_RUN)),
        output=ProcessOutput.CAPTURE,
    )
    return FrozenOrderedSet.of(
        line for line in found.splitlines() if line.startswith(OUTCOMES)
    )


@record
class Rerun:
    keyed: Keyed
    outcomes: Outcomes


def _rerun(origin: Path, base: Path) -> Rerun:
    environment = _environment(
        base, "rerun", FrozenOrderedDict(("TZ", "America/Lima"))
    )
    clone = _cloned(origin, base / "rerun" / SHOP)
    _sync(clone, environment)
    lazy = clone / "shop/lazy.py"
    _ = lazy.write_text(lazy.read_text().replace("SCALE = 3", "SCALE = 4"))
    _untracked(clone)
    return Rerun(
        keyed=_keyed(clone, environment),
        outcomes=_outcomes(clone, environment),
    )


@pytest.fixture(scope="module")
def checkouts(tmp_path_factory: pytest.TempPathFactory) -> Checkouts:
    base = tmp_path_factory.mktemp("determinism")
    origin = _origin(base)
    unnoted_environment = _environment(base, "unnoted")
    unnoted = _keyed(
        _cloned(origin, base / "unnoted" / SHOP), unnoted_environment
    )
    used_clone = base / "work" / SHOP
    used_environment = _environment(base, "used")
    used = _used(origin, used_clone, base=base, environment=used_environment)
    fresh_clone = base / "fresh" / SHOP
    fresh_environment = _environment(base, "fresh")
    fresh = _noted(origin, fresh_clone, fresh_environment)
    rerun = _rerun(origin, base)
    environment = _environment(
        base,
        "elsewhere",
        FrozenOrderedDict(("SHOP_MODE", "fast"), ("TZ", "Asia/Tokyo")),
    )
    input_environment = _environment(
        base,
        "edited-elsewhere",
        FrozenOrderedDict(("TZ", "Asia/Tokyo")),
    )
    return Checkouts(
        origin=origin,
        base=base,
        used=used,
        fresh=fresh,
        elsewhere=_noted(
            origin,
            base / "elsewhere" / SHOP,
            environment,
        ),
        renamed=_noted(
            origin, base / "renamed" / "store", _environment(base, "renamed")
        ),
        unnoted=unnoted,
        reused=_keyed(fresh_clone, fresh_environment),
        rehomed=_keyed(fresh_clone, _environment(base, "rehomed")),
        rebuilt=_rebuilt(used_clone, used_environment),
        configured=_configured(origin, base),
        edited=_edited(
            origin, base / "edited" / SHOP, _environment(base, "edited")
        ),
        edited_elsewhere=_edited(
            origin,
            base / "edited-elsewhere" / "store",
            input_environment,
        ),
        rerun=rerun.keyed,
        outcomes=_outcomes(fresh_clone, fresh_environment),
        rerun_outcomes=rerun.outcomes,
    )


def _changed(before: Keyed, after: Keyed) -> OrderedSet[str]:
    return FrozenOrderedSet.of(
        label for label, key in after.items() if before.get(label) != key
    )


def _tests(labels: OrderedSet[str]) -> OrderedSet[str]:
    return FrozenOrderedSet.of(
        label
        for label in labels
        if label.startswith("pytest:") and not label.endswith(EVERY_CASE)
    )


def _sampled(keyed: Keyed) -> Keyed:
    return FrozenOrderedDict.of_pairs(
        (label, key) for label, key in keyed.items() if label in SAMPLED
    )


def test_fresh_clones_key_every_unit_as_the_long_used_checkout(
    checkouts: Checkouts,
) -> None:
    assert checkouts.fresh == checkouts.used
    assert checkouts.elsewhere == checkouts.used
    assert checkouts.renamed == checkouts.used


def test_a_clone_without_notes_keys_every_unit_as_the_used_checkout(
    checkouts: Checkouts,
) -> None:
    assert checkouts.unnoted == checkouts.used


def test_a_reused_or_rebuilt_index_keys_every_unit_as_a_fresh_one(
    checkouts: Checkouts,
) -> None:
    assert checkouts.reused == checkouts.fresh
    assert checkouts.rebuilt == checkouts.fresh


def test_one_checkout_keys_every_unit_alike_under_another_home(
    checkouts: Checkouts,
) -> None:
    assert checkouts.rehomed == checkouts.fresh


def test_git_config_caches_and_files_outside_the_index_change_no_key(
    checkouts: Checkouts,
) -> None:
    assert checkouts.configured == checkouts.used


def test_a_data_edit_rekeys_only_the_tests_that_reach_it(
    checkouts: Checkouts,
) -> None:
    changed = _changed(checkouts.used, checkouts.edited)
    assert _tests(changed) == REACHING_RATES
    assert checkouts.edited_elsewhere == checkouts.edited


def _passed(
    keys: Keys,
    *,
    tests: Iterable[Unit],
    commit: holds.Commit,
) -> Observed:
    observed = Observed(outcome=Passed(), commit=commit)
    static = keys.analysis.static_unit_keys(tests)
    passes = FrozenOrderedDict.of_pairs(
        (key, observed) for key in static.values() if isinstance(key, str)
    )
    assert len(passes) == len(static)
    keys.observe_all(passes)
    return observed


def _vat_effects(
    comparisons: Iterable[UnitComparison],
    *,
    passed: Observed,
) -> None:
    vat = ReadFact(target=repo_path(RATES), aspect=Aspect.BODY)
    for comparison in comparisons:
        assert comparison.after is not None
        assert comparison.changes is not None
        label = f"pytest:{_where(comparison.after.unit.subject)}"
        billing = label in REACHING_RATES
        assert (vat in comparison.changes.reads) == billing
        assert comparison.key_change == (
            ChangedKey() if billing else UnchangedKey()
        )
        assert comparison.after.outcome == (None if billing else passed)


def test_shop_explains_the_vat_edit_and_the_result_restored_by_a_revert(
    tmp_path: Path,
) -> None:
    environment = _environment(tmp_path, "explanation")
    clone = _cloned(_origin(tmp_path), tmp_path / "explained" / SHOP)
    before = _keys(clone, environment)
    tests = FrozenList.of(
        unit
        for unit in _units(before)
        if isinstance(unit.subject, units.TestCase)
    )
    repo = Repository(clone)
    baseline = repo.head.peel(Commit)
    observed = _passed(
        before, tests=tests, commit=holds.Commit(str(baseline.id))
    )

    rates = clone / RATES
    original = rates.read_text()
    _ = rates.write_text(original.replace("1.25", "1.50"))
    _committed(repo, "edit VAT")
    after = _keys(clone, environment)
    _vat_effects(before.analysis.compare(after, units=tests), passed=observed)

    _ = rates.write_text(original)
    _committed(repo, "restore VAT")
    restored = _keys(clone, environment)
    assert restored.analysis.explain(tests) == before.analysis.explain(tests)


def test_a_rerun_outside_the_supports_keeps_their_keys_and_outcomes(
    checkouts: Checkouts,
) -> None:
    assert _sampled(checkouts.rerun) == _sampled(checkouts.used)
    assert checkouts.rerun_outcomes == checkouts.outcomes
    assert checkouts.outcomes
    assert FrozenOrderedSet.of(_sampled(checkouts.used)) == SAMPLED


def test_a_function_local_import_rekeys_only_its_tests(
    checkouts: Checkouts,
) -> None:
    assert _tests(_changed(checkouts.used, checkouts.rerun)) == REACHING_SCALE


def test_same_size_edits_and_reverts_rekey_even_with_the_original_timestamp(
    tmp_path: Path,
) -> None:
    clone = _cloned(_origin(tmp_path), tmp_path / SHOP)
    environment = _environment(tmp_path, "used")
    original = _keys(clone, environment)
    path = clone / "shop/lazy.py"
    stat = path.stat()
    times = (stat.st_atime_ns, stat.st_mtime_ns)
    source = path.read_text()
    _ = path.write_text(source.replace("SCALE = 3", "SCALE = 4"))
    utime(path, ns=times)
    edited = original.refreshed()
    assert isinstance(edited, Keys)
    change = _changed(_labels(original), _labels(edited))
    assert _tests(change) == REACHING_SCALE
    _ = path.write_text(source)
    utime(path, ns=times)
    _committed(Repository(clone), "restore scale")
    assert _keyed(clone, environment) == _labels(original)
