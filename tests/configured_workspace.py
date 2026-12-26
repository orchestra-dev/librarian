from pathlib import Path
from typing import Final

from librarian.core.indexers import Disabled
from librarian.core.keys import Interpreter, Snapshot, Threading, Version
from librarian.core.resync import Since
from librarian.core.scip import NO_CONTENTS
from librarian.shell.application import Librarian
from tests.fakes import TREE_ROOT, FakeNotes, FakeOutcomes, FakeTree
from tests.indexer import EMPTY_INDEX
from tests.stores import FakeGraph, FakeHolds, FakeIndex, FakeWorktree


def librarian(worktree: FakeWorktree) -> Librarian:
    return Librarian(
        checkout=worktree,
        holds=FakeHolds(),
        graph=FakeGraph(),
        notes=FakeNotes(),
        outcomes=FakeOutcomes(),
        index=FakeIndex(stored=NO_CONTENTS),
        indexer=EMPTY_INDEX,
        tree=FakeTree(root=TREE_ROOT),
        indexers=Disabled(),
    )


def opened(librarian: Librarian, *, since: Since | None = None) -> Snapshot:
    found = librarian.keys(since=since)
    assert isinstance(found, Snapshot)
    return found


RESOLVED: Final = Interpreter(
    implementation="cpython",
    version=Version("3.15.2"),
    build="3.15.2 (main) [Clang]",
    machine="x86_64",
    threading=Threading.GIL,
)


LOCKED: Final = """\
[[package]]
name = "ruff"
version = "1.0"

[[package]]
name = "six"
version = "1.0"
"""


def installed(root: Path, name: str, *, top_level: str) -> Path:
    found = root / f".venv/lib/python3.15/site-packages/{name}-1.0.dist-info"
    found.mkdir(parents=True)
    _ = (found / "METADATA").write_text(f"Name: {name}\nVersion: 1.0\n")
    _ = (found / "RECORD").write_text(f"{found.name}/METADATA,,\n")
    _ = (found / "top_level.txt").write_text(top_level)
    return found


TOML_CHECKS: Final = (
    'python_files = ["check_*.py"]\npython_functions = ["verify_*"]\n'
)
