from pathlib import Path
from shutil import copytree
from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core import units
from librarian.core.keys import Key, Version
from librarian.core.units import (
    Check,
    Composed,
    Recorded,
    RuleTool,
    ToolName,
    Unit,
)
from librarian.shell.application import INDEXER_ENV
from librarian.shell.interfaces.cli import OK, main
from librarian.shell.interfaces.library import Keys
from librarian.shell.interfaces.vitest import (
    CASE,
    WireFunctionStart,
    WireImport,
    WireModuleStart,
    WireStart,
    WireTest,
)
from tests.program import librarian_at
from tests.support import commit, entry, init, stage, symbol, tracked_file

FIXTURE: Final = Path(__file__).parent / "data" / "vitest"
TEST_FILE: Final = "tests/calc.test.ts"
SOURCE: Final = "calc.ts"
DOUBLES: Final = "calc > doubles"
NO_INDEXER: Final = FrozenOrderedDict({INDEXER_ENV: ""})
CHECK: Final = Check(
    tool=units.Tool(name=ToolName("vitest"), version=Version("5")),
    rule=RuleTool(id="vitest"),
    config=FrozenList(),
    reach=Recorded(),
)
MUTANTS: Final = Check(
    tool=units.Tool(name=ToolName("stryker"), version=Version("9")),
    rule=RuleTool(id="stryker"),
    config=FrozenList(),
    reach=Composed(by=CHECK),
)


def _repo(tmp_path: Path) -> Path:
    root = copytree(FIXTURE, tmp_path / "repo")
    init(root)
    stage(root)
    commit(root, "init")
    return root


def _start(root: Path, path: str, line: int | None) -> WireStart:
    file = str(root / path)
    match line:
        case None:
            return WireModuleStart(kind="module", file=file)
        case number:
            return WireFunctionStart(kind="function", file=file, line=number)


def _case(root: Path, test: str | None, *starts: tuple[str, int | None]) -> str:
    file = str(root / TEST_FILE)
    started = FrozenList(_start(root, path, line) for path, line in starts)
    match test:
        case None:
            case = WireImport(kind="import", file=file, starts=started)
        case name:
            case = WireTest(kind="test", file=file, test=name, starts=started)
    return CASE.dump_json(case).decode()


def _recorded_runs(root: Path) -> Path:
    runs = root.parent / "runs.jsonl"
    _ = runs.write_text(
        "\n".join((
            _case(
                root, None, (TEST_FILE, None), (TEST_FILE, 4), (SOURCE, None)
            ),
            _case(root, DOUBLES, (TEST_FILE, 5), (SOURCE, 1)),
            _case(root, "calc > triples", (TEST_FILE, 9), (SOURCE, 5)),
        )),
        encoding="utf-8",
    )
    return runs


def _record(root: Path) -> None:
    runs = _recorded_runs(root)
    argv = ("--repo", str(root), "vitest", "record", str(runs))
    assert main(argv, environment=NO_INDEXER) == OK


def _keys(root: Path) -> Keys:
    keys = Keys.opened(librarian_at(root))
    assert isinstance(keys, Keys)
    return keys


def _keyed(keys: Keys, unit: Unit) -> Key:
    found = entry(keys.unit_keys((unit,)), unit)
    assert isinstance(found, str)
    return Key(found)


def _key(root: Path) -> Key:
    keys = _keys(root)
    test = units.NamedTest(
        file=tracked_file(keys.tree, TEST_FILE), name=DOUBLES
    )
    return _keyed(keys, Unit(check=CHECK, subject=test))


def _mutant_key(root: Path) -> Key:
    keys = _keys(root)
    double = keys.session.graph.by_id.get(symbol(f"{SOURCE}::double"))
    assert double is not None
    mutant = units.Mutant(symbol=double, mutation="double-1")
    return _keyed(keys, Unit(check=MUTANTS, subject=mutant))


def _edit(root: Path, old: str, new: str) -> Path:
    path = root / SOURCE
    _ = path.write_text(
        path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8"
    )
    return root


def _assert_keyed_by_recording(root: Path) -> None:
    recorded = _key(root)
    assert _key(_edit(root, "value * 3", "value * 4")) == recorded
    assert _key(_edit(root, "value * 2", "value + value")) != recorded


def test_a_vitest_case_keys_from_what_it_ran(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _record(root)
    _assert_keyed_by_recording(root)


def test_a_mutant_is_covered_by_the_vitest_cases_that_ran_it(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path)
    uncovered = _mutant_key(root)
    _record(root)
    covered = _mutant_key(root)
    assert covered != uncovered
    assert _mutant_key(_edit(root, "value * 3", "value * 4")) == covered


def test_vitest_setup_names_the_setup_file(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(("vitest", "setup")) == OK
    assert Path(capsys.readouterr().out.strip()).is_file()


def test_an_unrecorded_case_keys_by_everything_its_file_uses(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path)
    unrecorded = _key(root)
    assert _key(_edit(root, "value * 3", "value * 4")) != unrecorded
