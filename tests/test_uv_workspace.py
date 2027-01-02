from typing import Final
lazy from pathlib import Path

import pytest
from std.collections import FrozenOrderedSet

from librarian.core.edges import EdgeKind
from librarian.core.selection import Exactly, Imports, Under
from tests.examples import package_files, workspace_files
from tests.recorded import RecordedRepo, recorded_repo
from tests.support import symbol, tracked_file

ALPHA_INIT: Final = "packages/alpha/src/alpha/__init__.py"
BETA_INIT: Final = "packages/beta/src/beta/__init__.py"


@pytest.fixture(scope="module")
def indexed_package(tmp_path_factory: pytest.TempPathFactory) -> RecordedRepo:
    return recorded_repo(
        package_files(), tmp_path_factory.mktemp("package") / "graph.db"
    )


def test_python_index_links_calls_between_workspace_packages(
    tmp_path: Path,
) -> None:
    graph = recorded_repo(workspace_files(), tmp_path / "graph.db").graph
    calls = graph.edges_to(
        symbol(f"{ALPHA_INIT}::total"), kinds=(EdgeKind.CALL,)
    )
    assert symbol(f"{BETA_INIT}::report") in FrozenOrderedSet.of(
        edge.src for edge in calls
    )


def test_a_module_imported_from_its_package_links_it_and_its_packages(
    indexed_package: RecordedRepo,
) -> None:
    tree = indexed_package.tree
    selected = indexed_package.selected(
        Imports(
            of=Exactly(file=tracked_file(tree, "tests/t.py")),
            within=Under(directory=tree.root),
        )
    )
    assert FrozenOrderedSet.of(str(file.path) for file in selected) == (
        FrozenOrderedSet(
            "src/pkg/__init__.py",
            "src/pkg/sub/__init__.py",
            "src/pkg/sub/mod.py",
        )
    )


def test_a_module_imported_under_an_alias_links_it(
    indexed_package: RecordedRepo,
) -> None:
    tree = indexed_package.tree
    selected = indexed_package.selected(
        Imports(
            of=Exactly(file=tracked_file(tree, "tests/aliased.py")),
            within=Under(directory=tree.root),
        )
    )
    assert "src/pkg/mod.py" in FrozenOrderedSet.of(
        str(file.path) for file in selected
    )
