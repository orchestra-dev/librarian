import json
from pathlib import Path
from shutil import copytree
from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core import units
from librarian.core.keys import Key, Version
from librarian.core.symbols import TOPLEVEL, SymbolId
from librarian.core.units import Check, Recorded, RuleTool, ToolName, Unit
from librarian.shell.application import INDEXER_ENV
from librarian.shell.interfaces.cli import OK, main
from librarian.shell.interfaces.library import Keys
from tests.program import librarian_at
from tests.support import commit, entry, init, repo_path, stage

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


def _repo(tmp_path: Path) -> Path:
    root = copytree(FIXTURE, tmp_path / "repo")
    init(root)
    stage(root)
    commit(root, "init")
    return root


def _case(root: Path, test: str | None, *starts: tuple[str, int | None]) -> str:
    return json.dumps({
        "file": str(root / TEST_FILE),
        "test": test,
        "starts": [
            {"file": str(root / path), "line": line} for path, line in starts
        ],
    })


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


def _key(root: Path) -> Key:
    keys = Keys.opened(librarian_at(root))
    assert isinstance(keys, Keys)
    test = keys.session.graph.by_id.get(
        SymbolId(path=repo_path(TEST_FILE), qualname=TOPLEVEL)
    )
    assert test is not None
    unit = Unit(check=CHECK, subject=units.TestCase(test=test, case=DOUBLES))
    found = entry(keys.unit_keys((unit,)), unit)
    assert isinstance(found, str)
    return Key(found)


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
    runs = _recorded_runs(root)
    argv = ("--repo", str(root), "vitest", "record", str(runs))
    assert main(argv, environment=NO_INDEXER) == OK
    _assert_keyed_by_recording(root)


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
