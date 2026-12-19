from typing import Final
lazy from pathlib import Path

import pytest
from std.collections import FrozenList
lazy from std.collections import OrderedSequence

from librarian.core.selection import (
    Closure,
    Exactly,
    ImportedBy,
    Imports,
    OfRole,
    Under,
    Union,
)
from librarian.core.tree import File, FileTree, Role
from tests.examples import (
    imports_py_files,
    imports_rs_files,
    imports_ts_files,
    names_files,
)
from tests.recorded import RecordedIndexState, recorded_repo
from tests.support import tracked_file
lazy from tools.recordings import RecordingFiles

LANGUAGES: Final = FrozenList((
    ("py", imports_py_files()),
    ("ts", imports_ts_files()),
    ("rs", imports_rs_files()),
))
RUST: Final = "rs"
CRATE_ROOT: Final = "lib"


def _files(tree: FileTree, language: str, *names: str) -> OrderedSequence[File]:
    return FrozenList(
        tracked_file(tree, f"{name}.{language}") for name in names
    )


@pytest.mark.parametrize(("language", "files"), LANGUAGES)
@pytest.mark.parametrize("index_state", RecordedIndexState)
def test_imports_follow_imports_in_every_language(
    tmp_path: Path,
    language: str,
    files: RecordingFiles,
    *,
    index_state: RecordedIndexState,
) -> None:
    found = recorded_repo(
        files,
        tmp_path / "graph.db",
        index=index_state,
    )
    tree = found.tree
    first = Exactly(file=tracked_file(tree, f"a.{language}"))
    everything = Under(directory=tree.root)
    closure = Union(
        parts=FrozenList((
            first,
            Closure(step=Imports(of=first, within=everything)),
        ))
    )
    roots = (CRATE_ROOT,) if language == RUST else ()
    assert found.selected(closure) == _files(
        tree, language, "a", "b", "c", *roots
    )
    assert found.selected(
        OfRole(
            of=Closure(step=ImportedBy(of=closure, within=everything)),
            role=Role.TEST,
        )
    ) == _files(tree, language, "tests/reach")


def test_a_name_links_only_to_files_the_caller_imports(tmp_path: Path) -> None:
    found = recorded_repo(
        names_files(), tmp_path / "graph.db", index=RecordedIndexState.OMITTED
    )
    tree = found.tree
    assert found.selected(
        Imports(
            of=Exactly(file=tracked_file(tree, "a.py")),
            within=Under(directory=tree.root),
        )
    ) == FrozenList((tracked_file(tree, "b.py"),))
