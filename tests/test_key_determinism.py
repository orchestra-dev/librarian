from dataclasses import replace
from os import environ
from shutil import copytree
from subprocess import run
from sys import executable
from typing import Final, final
lazy from collections.abc import Iterator, Mapping, Sequence
lazy from pathlib import Path

import pytest
from pygit2 import (
    Commit,
    Repository,
    Signature,
    clone_repository,
    init_repository,
)
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.core import units
from librarian.core.indexers import SEPARATOR
from librarian.core.keys import Version
from librarian.core.observations import Synced
from librarian.core.recordings import file_cases
from librarian.core.tree import File, Role
from librarian.core.units import (
    Check,
    Composed,
    InFile,
    InPart,
    Interface,
    Local,
    Mutant,
    NamedTest,
    Recorded,
    RuleTool,
    Tool,
    ToolName,
    Unit,
    Whole,
)
from librarian.shell.application import INDEXER_ENV, Librarian, sync_notes
from librarian.shell.interfaces.library import Keys
from tests.fakes import RecordedIndex
from tests.support import RECORDER
from tools.recordings import REPOS, recorded
lazy from librarian.core.reaches import UnitKey
lazy from librarian.core.recordings import CaseName, CaseRecording
lazy from librarian.core.symbols import SymbolId
lazy from librarian.core.units import Reach, Subject

SHOP: Final = "shop"
INDEX: Final = recorded(SHOP)
INDEXED: Final = RecordedIndex(data=INDEX.index)
WHO: Final = Signature("fixture", "fixture@localhost", 0, 0)
REMOTE: Final = "origin"
RATES: Final = "shop/rates.json"
PYTEST_LABEL: Final = "pytest:"
EVERY_CASE: Final = "*"
TOTAL: Final = f"{PYTEST_LABEL}tests/test_billing.py::test_total"
QUIET: Final = "-q -p no:cacheprovider"
REVERSED: Final = (
    f"{QUIET} tests/test_other.py tests/test_billing.py::test_lazy_first"
    " tests/test_billing.py::test_quote tests/test_billing.py::test_total"
)
PLAIN: Final = FrozenOrderedDict[str, str]()
type Keyed = FrozenOrderedDict[str, UnitKey]


def _check(name: str, reach: Reach) -> Check:
    return Check(
        tool=Tool(name=ToolName(name), version=Version("1")),
        rule=RuleTool(id=name),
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


def _environment(
    base: Path, name: str, extra: Mapping[str, str] = PLAIN
) -> FrozenOrderedDict[str, str]:
    home = base / "homes" / name
    return FrozenOrderedDict({
        "PATH": environ.get("PATH", ""),
        "HOME": str(home),
        "XDG_CACHE_HOME": str(home / "cache"),
        "XDG_STATE_HOME": str(home / "state"),
        "LANG": "C.UTF-8",
        "PYTEST_ADDOPTS": QUIET,
        INDEXER_ENV: SEPARATOR.join(INDEX.commands),
        **extra,
    })


def _committed(repository: Repository, message: str) -> None:
    repository.index.add_all()
    repository.index.write()
    parents = [] if repository.head_is_unborn else [repository.head.target]
    _ = repository.create_commit(
        "HEAD", WHO, WHO, message, repository.index.write_tree(), parents
    )


def _origin(base: Path) -> Path:
    source = base / "source"
    _ = copytree(REPOS / SHOP, source)
    _committed(init_repository(source, initial_head="main"), "fixture")
    bare = base / "origin.git"
    _ = clone_repository(str(source), str(bare), bare=True)
    return bare


def _cloned(origin: Path, clone: Path) -> Path:
    _ = clone_repository(str(origin), str(clone))
    return clone


def _record(clone: Path, *, environment: Mapping[str, str]) -> None:
    finished = run(
        (executable, "-m", "pytest", "-p", RECORDER),
        cwd=clone,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert finished.returncode == 0, finished.stdout + finished.stderr


def _sync(clone: Path, environment: Mapping[str, str]) -> None:
    assert isinstance(
        sync_notes(clone, remote=REMOTE, environment=environment), Synced
    )


def _keys(clone: Path, environment: Mapping[str, str]) -> Keys:
    librarian = Librarian.at(clone, environment=environment)
    assert librarian is not None
    keys = Keys.opened(replace(librarian, indexer=INDEXED))
    assert isinstance(keys, Keys)
    return keys


def _cases(keys: Keys, file: File) -> FrozenList[units.TestCase]:
    graph = keys.session.graph
    found = keys.recording(file.path)
    listed: Sequence[CaseRecording] | Sequence[CaseName] = (
        found.cases
        if found is not None
        else file_cases(file.path, graph=graph) or ()
    )
    return FrozenList(
        units.TestCase(test=test, case=each.case)
        for each in listed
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
                check=MUTMUT, subject=Mutant(symbol=symbol, mutation="*")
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
    return str(test) if case is None else f"{test}[{case}]"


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


def _keyed(clone: Path, environment: Mapping[str, str]) -> Keyed:
    keys = _keys(clone, environment)
    found = keys.unit_keys(_units(keys))
    return FrozenOrderedDict(
        (f"{unit.check.tool.name}:{_where(unit.subject)}", key)
        for unit, key in found.items()
    )


def _noted(origin: Path, clone: Path, environment: Mapping[str, str]) -> Keyed:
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


def _used(origin: Path, base: Path) -> Keyed:
    environment = _environment(base, "used")
    used = _cloned(origin, base / "work" / SHOP)
    _ = _keyed(used, environment)
    _record(
        used,
        environment=environment
        | {"SHOP_MODE": "fast", "PYTEST_ADDOPTS": REVERSED},
    )
    _record(used, environment=environment)
    _sync(used, environment)
    other_environment = _environment(base, "other")
    other = _branched(origin, base / "other" / SHOP)
    _sync(other, other_environment)
    _record(other, environment=other_environment)
    _sync(other, other_environment)
    _sync(used, environment)
    return _keyed(used, environment)


@pytest.fixture(scope="module")
def checkouts(tmp_path_factory: pytest.TempPathFactory) -> Checkouts:
    base = tmp_path_factory.mktemp("determinism")
    origin = _origin(base)
    unnoted_environment = _environment(base, "unnoted")
    unnoted = _keyed(
        _cloned(origin, base / "unnoted" / SHOP), unnoted_environment
    )
    used = _used(origin, base)
    return Checkouts(
        origin=origin,
        base=base,
        used=used,
        fresh=_noted(
            origin, base / "fresh" / SHOP, _environment(base, "fresh")
        ),
        elsewhere=_noted(
            origin,
            base / "elsewhere" / SHOP,
            _environment(
                base,
                "elsewhere",
                FrozenOrderedDict({"SHOP_MODE": "fast", "TZ": "Asia/Tokyo"}),
            ),
        ),
        renamed=_noted(
            origin, base / "renamed" / "store", _environment(base, "renamed")
        ),
        unnoted=unnoted,
    )


def test_fresh_clones_key_every_unit_as_the_long_used_checkout(
    checkouts: Checkouts,
) -> None:
    assert checkouts.fresh == checkouts.used
    assert checkouts.elsewhere == checkouts.used
    assert checkouts.renamed == checkouts.used


def test_recorded_cases_key_apart_from_a_clone_without_notes(
    checkouts: Checkouts,
) -> None:
    cases = FrozenOrderedSet(
        label
        for label in checkouts.used
        if label.startswith(PYTEST_LABEL)
        and not label.endswith(f"::{EVERY_CASE}")
    )
    alike = FrozenOrderedSet(
        label
        for label in cases
        if checkouts.used[label] == checkouts.unnoted.get(label)
    )
    assert cases
    assert not alike


def test_an_edit_a_recorded_test_opened_rekeys_it(checkouts: Checkouts) -> None:
    environment = _environment(checkouts.base, "edited")
    clone = checkouts.base / "edited" / SHOP
    before = _noted(checkouts.origin, clone, environment)
    _ = (clone / RATES).write_text('{"vat": 1.5}\n')
    after = _keyed(clone, environment)
    assert after[TOTAL] != before[TOTAL]
