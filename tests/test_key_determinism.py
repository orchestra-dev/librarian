from dataclasses import replace
from os import environ
from secrets import token_hex
from shutil import copytree, rmtree
from typing import Final, assert_never, final
lazy from collections.abc import Iterator
lazy from pathlib import Path

import pytest
from pygit2 import Commit, Repository, Signature, init_repository
from pygit2.enums import ResetMode
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.command import executed
from std.record import record
from std.result import raised
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core import holds, units
from librarian.core.keys import Version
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
from librarian.shell.application import Librarian, sync_notes
from librarian.shell.infrastructure.shared.processes import (
    Process,
    ProcessOutput,
    start_process,
)
from librarian.shell.interfaces.library import Keys
from librarian.shell.pytest_audit import AuditStatus, PytestRun
from librarian.shell.pytest_audit_trail import SESSION, TRAIL, AuditGap
from librarian.shell.runtime import run
from tests.examples import shop_files
from tests.fakes import RecordedIndex
from tests.support import PYTEST_READS, PYTHON, RECORDER
from tools.recordings import recorded
lazy from librarian.core.reaches import UnitKey
lazy from librarian.core.symbols import SymbolId
lazy from librarian.core.units import Reach, Subject

SHOP: Final = shop_files().repo.name
INDEX: Final = recorded(shop_files())
INDEXED: Final = RecordedIndex(data=INDEX.index)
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
REACHING_RATES: Final = FrozenOrderedSet((
    "pytest:tests/test_billing.py::test_total",
    "pytest:tests/test_billing.py::test_quote",
))
REACHING_SCALE: Final = FrozenOrderedSet((
    "pytest:tests/test_billing.py::test_lazy_first",
    "pytest:tests/test_other.py::test_lazy_second",
))
SAMPLE: Final = FrozenList((
    "tests/test_billing.py::test_total",
    "tests/test_billing.py::test_quote",
))
SAMPLED_RUN: Final = f"{QUIET} -rA {' '.join(SAMPLE)}"
SAMPLED: Final = FrozenOrderedSet(f"pytest:{node}" for node in SAMPLE)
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


@final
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
    base: Path, name: str, extra: OrderedMapping[str, str] = PLAIN
) -> FrozenOrderedDict[str, str]:
    home = base / "homes" / name
    return FrozenOrderedDict((
        ("PATH", environ.get("PATH", "")),
        ("HOME", str(home)),
        ("GIT_CONFIG_GLOBAL", str(home / ".gitconfig")),
        ("XDG_CACHE_HOME", str(home / "cache")),
        ("XDG_STATE_HOME", str(home / "state")),
        ("LANG", "C.UTF-8"),
        *extra.items(),
    ))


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
    repository.remotes.create(REMOTE, str(origin)).push([
        f"refs/heads/{BRANCH}"
    ])
    return origin


def _cloned(origin: Path, clone: Path) -> Path:
    repository = init_repository(clone, initial_head=BRANCH)
    _ = repository.remotes.create(REMOTE, str(origin)).fetch([FETCHED])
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
    return start_process(
        Process(
            arguments=FrozenList((PYTHON, "-m", "pytest", "-p", RECORDER)),
            cwd=clone,
            environment=FrozenOrderedDict((("PYTEST_ADDOPTS", QUIET),))
            | FrozenOrderedDict.of(environment),
            output=output,
        )
    )


def _audit_shop(
    root: Path,
    *,
    trail: Path,
    environment: OrderedMapping[str, str],
    expected: int = 0,
) -> PytestRun:
    session = token_hex(16)
    found = raised(
        run(
            executed(
                (PYTHON, "-m", "pytest", "-p", PYTEST_READS),
                cwd=root,
                env=FrozenOrderedDict.of(environ)
                | FrozenOrderedDict((
                    ("PYTEST_ADDOPTS", "-q"),
                    ("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1"),
                    ("PYTEST_XDIST_WORKER", ""),
                    (TRAIL, str(trail)),
                    (SESSION, session),
                    ("SHOP_MODE", "standard"),
                ))
                | FrozenOrderedDict.of(environment),
            )
        )
    )
    assert found.status == expected
    assert (b"3 failed, 2 passed" if expected else b"5 passed") in found.stdout
    return PytestRun(
        root=root, trail=trail, status=found.status, session=session
    )


def _function_units(keys: Keys) -> OrderedSequence[Unit]:
    return FrozenList(
        unit
        for unit in _units(keys)
        if isinstance(unit.subject, units.TestCase)
    )


def _matching_functions(keys: Keys) -> OrderedSet[str]:
    keyed = keys.unit_keys(_function_units(keys))
    noted = keys.audited_outcomes(
        key for key in keyed.values() if isinstance(key, str)
    )
    return FrozenOrderedSet(
        f"pytest:{_where(unit.subject)}"
        for unit, key in keyed.items()
        if isinstance(key, str) and noted.get(key) is not None
    )


@final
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
    reader = _cloned(origin, tmp_path / "reader")
    environment = _environment(tmp_path, "audit")
    config = "pyproject.toml"
    declared = (baseline / config).read_text()
    without_data, _, _ = declared.partition("[tool.librarian]")
    for checkout in (baseline, reader):
        _ = (checkout / config).write_text(without_data)
    return _AuditShops(
        baseline=baseline,
        reader=reader,
        environment=environment,
        declared=declared,
        revision=holds.Commit(str(Repository(baseline).head.target)),
    )


def _before_audit(shops: _AuditShops, keys: Keys) -> Keys:
    wanted = _function_units(keys)
    static = keys.unit_keys(wanted)
    keys.observe_all(
        FrozenOrderedDict(
            (key, Observed(outcome=Passed(), commit=shops.revision))
            for key in static.values()
            if isinstance(key, str)
        )
    )
    _sync(shops.baseline, shops.environment)
    _sync(shops.reader, shops.environment)
    _ = (shops.reader / RATES).write_text('{"vat": 1.50}\n')
    elsewhere = _keys(shops.reader, shops.environment)
    assert elsewhere.unit_keys(_function_units(elsewhere)) == static
    assert not _matching_functions(elsewhere)
    assert all(
        isinstance(key, str) and elsewhere.outcome(key) is not None
        for key in static.values()
    )
    return elsewhere


def test_a_pytest_read_prevents_reusing_a_stale_shop_pass(
    tmp_path: Path,
) -> None:
    shops = _audit_shops(tmp_path)
    keys = _keys(shops.baseline, shops.environment)
    wanted = _function_units(keys)
    static = keys.unit_keys(wanted)
    execution = _audit_shop(
        shops.baseline,
        trail=tmp_path / "shop-reads.json",
        environment=shops.environment,
    )
    elsewhere = _before_audit(shops, keys)
    result = keys.audit_pytest(
        wanted, execution=execution, commit=shops.revision
    )
    assert FrozenOrderedSet(
        (f"pytest:{_where(unit.subject)}", str(path))
        for unit, finding in result.units.items()
        for path in finding.undeclared
    ) == FrozenOrderedSet((unit, RATES) for unit in REACHING_RATES)
    assert _keys(shops.baseline, shops.environment).unit_keys(wanted) == static
    _sync(shops.baseline, shops.environment)
    _sync(shops.reader, shops.environment)
    assert _matching_functions(elsewhere) == REACHING_SCALE
    for unit, key in static.items():
        if f"pytest:{_where(unit.subject)}" not in REACHING_RATES:
            continue
        assert isinstance(key, str)
        assert elsewhere.outcome(key) is None
    fast = shops.environment | FrozenOrderedDict((("SHOP_MODE", "fast"),))
    rerun = _audit_shop(
        shops.baseline, trail=tmp_path / "fast-reads.json", environment=fast
    )
    _ = keys.audit_pytest(wanted, execution=rerun, commit=shops.revision)
    assert _matching_functions(keys) == REACHING_SCALE


def test_declaring_the_shop_read_restores_selective_reuse(
    tmp_path: Path,
) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "pyproject.toml").write_text(shops.declared)
    fixed = _keys(root, shops.environment)
    execution = _audit_shop(
        root, trail=tmp_path / "fixed-reads.json", environment=shops.environment
    )
    result = fixed.audit_pytest(
        _function_units(fixed), execution=execution, commit=shops.revision
    )
    assert not result.gaps
    assert _matching_functions(fixed) == REACHING_RATES | REACHING_SCALE
    _ = (root / RATES).write_text('{"vat": 1.50}\n')
    changed = _keys(root, shops.environment)
    assert _matching_functions(changed) == REACHING_SCALE
    failure = _audit_shop(
        root,
        trail=tmp_path / "changed-reads.json",
        environment=shops.environment,
        expected=1,
    )
    _ = changed.audit_pytest(
        _function_units(changed), execution=failure, commit=shops.revision
    )
    assert _matching_functions(changed) == REACHING_SCALE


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
    keys = _keys(root, shops.environment)
    execution = _audit_shop(
        root, trail=tmp_path / "setup-reads.json", environment=shops.environment
    )
    result = keys.audit_pytest(
        _function_units(keys), execution=execution, commit=shops.revision
    )
    assert not result.gaps
    assert FrozenOrderedSet(
        entry.status for entry in result.units.values()
    ) == FrozenOrderedSet((AuditStatus.UNDECLARED_READS,))
    setup = FrozenOrderedSet(("module-input.txt", "fixture-input.txt"))
    assert all(
        not (setup - FrozenOrderedSet(map(str, entry.undeclared)))
        for entry in result.units.values()
    )
    assert not _matching_functions(keys)


def test_an_unavailable_pytest_trail_publishes_no_outcome(
    tmp_path: Path,
) -> None:
    shops = _audit_shops(tmp_path)
    keys = _keys(shops.baseline, shops.environment)
    trail = tmp_path / "absent.json"
    execution = PytestRun(
        root=shops.baseline, trail=trail, session="expected", status=0
    )
    for _ in range(2):
        result = keys.audit_pytest(
            _function_units(keys), execution=execution, commit=shops.revision
        )
        assert result.gaps == (AuditGap.TRAIL_UNAVAILABLE,)
        assert FrozenOrderedSet(
            entry.status for entry in result.units.values()
        ) == FrozenOrderedSet((AuditStatus.INCOMPLETE,))
        assert not _matching_functions(keys)
        _ = trail.write_text("{")


def test_unobserved_file_access_rejects_reuse_across_the_pytest_run(
    tmp_path: Path,
) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "conftest.py").write_text(
        """import sqlite3
import subprocess
import sys
import pytest

@pytest.fixture(scope="session", autouse=True)
def shared():
    sqlite3.connect("native.sqlite").close()
    subprocess.run([sys.executable, "-c", "pass"], check=True)
"""
    )
    keys = _keys(root, shops.environment)
    execution = _audit_shop(
        root, trail=tmp_path / "gaps.json", environment=shops.environment
    )
    result = keys.audit_pytest(
        _function_units(keys), execution=execution, commit=shops.revision
    )
    assert FrozenOrderedSet(result.gaps) == FrozenOrderedSet((
        AuditGap.NATIVE_IO,
        AuditGap.SUBPROCESS,
    ))
    assert not _matching_functions(keys)


def test_a_symlinked_shop_input_blocks_audited_reuse(tmp_path: Path) -> None:
    shops = _audit_shops(tmp_path)
    root = shops.baseline
    _ = (root / "pyproject.toml").write_text(shops.declared)
    rates = root / RATES
    actual = rates.with_name("actual.json")
    _ = actual.write_bytes(rates.read_bytes())
    rates.unlink()
    rates.symlink_to(actual.name)
    keys = _keys(root, shops.environment)
    execution = _audit_shop(
        root,
        trail=tmp_path / "symlink-reads.json",
        environment=shops.environment,
    )
    result = keys.audit_pytest(
        _function_units(keys), execution=execution, commit=shops.revision
    )
    assert result.gaps == (AuditGap.UNRESOLVED_PATH,)
    assert not _matching_functions(keys)


def _sync(clone: Path, environment: OrderedMapping[str, str]) -> None:
    assert isinstance(
        sync_notes(clone, remote=REMOTE, environment=environment), Synced
    )


def _keys(clone: Path, environment: OrderedMapping[str, str]) -> Keys:
    librarian = Librarian.at(clone, environment=environment)
    assert librarian is not None
    keys = Keys.opened(replace(librarian, indexer=INDEXED))
    assert isinstance(keys, Keys)
    return keys


def _cases(keys: Keys, file: File) -> OrderedSequence[units.TestCase]:
    session = keys.session
    graph = session.graph
    return FrozenList(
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
    symbols = keys.symbols_in(file)
    if file.role is Role.SOURCE and isinstance(symbols, FrozenList):
        for symbol in symbols:
            yield Unit(
                check=MUTMUT,
                subject=Mutant(symbol=symbol, mutation=EveryMutation()),
            )


def _units(keys: Keys) -> FrozenList[Unit]:
    return FrozenList((
        Unit(check=LOCAL, subject=Whole()),
        *(
            unit
            for node in keys.tree.nodes.values()
            if isinstance(node, File)
            for unit in _file_units(keys, node)
        ),
    ))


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
    keys = _keys(clone, environment)
    found = keys.unit_keys(_units(keys))
    return FrozenOrderedDict(
        (f"{unit.check.tool.name}:{_where(unit.subject)}", key)
        for unit, key in found.items()
    )


def _noted(
    origin: Path, clone: Path, environment: OrderedMapping[str, str]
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
        | FrozenOrderedDict((
            ("SHOP_MODE", "fast"),
            ("PYTEST_ADDOPTS", REVERSED),
        )),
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
        FrozenOrderedDict((
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("SHOP_CACHE", "warm"),
        )),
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
    origin: Path, clone: Path, environment: OrderedMapping[str, str]
) -> Keyed:
    _ = _cloned(origin, clone)
    _sync(clone, environment)
    _ = (clone / RATES).write_text(EDITED_RATES)
    return _keyed(clone, environment)


def _outcomes(clone: Path, environment: OrderedMapping[str, str]) -> Outcomes:
    found = _record(
        clone,
        environment=FrozenOrderedDict.of(environment)
        | FrozenOrderedDict((("PYTEST_ADDOPTS", SAMPLED_RUN),)),
        output=ProcessOutput.CAPTURE,
    )
    return FrozenOrderedSet(
        line for line in found.splitlines() if line.startswith(OUTCOMES)
    )


@final
@record
class Rerun:
    keyed: Keyed
    outcomes: Outcomes


def _rerun(origin: Path, base: Path) -> Rerun:
    environment = _environment(
        base, "rerun", FrozenOrderedDict((("TZ", "America/Lima"),))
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
    return Checkouts(
        origin=origin,
        base=base,
        used=used,
        fresh=fresh,
        elsewhere=_noted(
            origin,
            base / "elsewhere" / SHOP,
            _environment(
                base,
                "elsewhere",
                FrozenOrderedDict((
                    ("SHOP_MODE", "fast"),
                    ("TZ", "Asia/Tokyo"),
                )),
            ),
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
            _environment(
                base,
                "edited-elsewhere",
                FrozenOrderedDict((("TZ", "Asia/Tokyo"),)),
            ),
        ),
        rerun=rerun.keyed,
        outcomes=_outcomes(fresh_clone, fresh_environment),
        rerun_outcomes=rerun.outcomes,
    )


def _changed(before: Keyed, after: Keyed) -> OrderedSet[str]:
    return FrozenOrderedSet(
        label for label, key in after.items() if before.get(label) != key
    )


def _tests(labels: OrderedSet[str]) -> OrderedSet[str]:
    return FrozenOrderedSet(
        label
        for label in labels
        if label.startswith("pytest:") and not label.endswith(EVERY_CASE)
    )


def _sampled(keyed: Keyed) -> Keyed:
    return FrozenOrderedDict(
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


def test_a_rerun_outside_the_supports_keeps_their_keys_and_outcomes(
    checkouts: Checkouts,
) -> None:
    assert _sampled(checkouts.rerun) == _sampled(checkouts.used)
    assert checkouts.rerun_outcomes == checkouts.outcomes
    assert checkouts.outcomes
    assert FrozenOrderedSet(_sampled(checkouts.used)) == SAMPLED


def test_a_function_local_import_rekeys_only_its_tests(
    checkouts: Checkouts,
) -> None:
    assert _tests(_changed(checkouts.used, checkouts.rerun)) == REACHING_SCALE
