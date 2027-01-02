from enum import Enum, auto
from pathlib import Path, PurePosixPath
from shutil import rmtree

import pytest
from pygit2 import Repository
from std.collections import FrozenList
from std.result import raised
from std.runtime import run

from librarian.core.hermetic import Scratch, tree_run
from librarian.shell.infrastructure.checkout import Checkout
from librarian.shell.infrastructure.index.store import IndexFiles, busy
from librarian.shell.infrastructure.trees import TrackedTree
from tests import checkout_fixture
from tests.support import add_worktree


class Removal(Enum):
    CHECKOUT = auto()
    PRUNED = auto()


def _remove_worktree(
    repo: Path,
    *,
    checkout: Checkout,
    removal: Removal,
) -> None:
    state = raised(checkout.places(None) > run).graph.parent
    rmtree(checkout.root)
    if removal is Removal.PRUNED:
        Repository(repo).lookup_worktree("linked").prune()
    else:
        rmtree(state)
    assert state.parent.exists() == (removal is Removal.CHECKOUT)
    assert not state.exists()


@pytest.mark.parametrize("removal", FrozenList.of(Removal))
def test_delayed_writers_cannot_restore_a_removed_worktree(
    repo: Path,
    removal: Removal,
) -> None:
    linked = repo / "linked"
    add_worktree(repo, "linked", linked)
    checkout = checkout_fixture.checkout(linked)
    tree = TrackedTree.of(checkout.repository)
    database = raised(checkout.places(None) > run).graph
    index = raised(
        IndexFiles.beside(database, override=None, cache=repo / "cache") > run
    )
    _ = tree.synced()
    assert not busy(index)
    _remove_worktree(repo, checkout=checkout, removal=removal)
    with pytest.raises(FileNotFoundError):
        _ = raised(checkout.places(None) > run).graph
    with pytest.raises(FileNotFoundError):
        _ = tree.synced()
    with pytest.raises(FileNotFoundError):
        _ = busy(index)
    assert not database.parent.exists()
    assert database.parent.parent.exists() == (removal is Removal.CHECKOUT)
    assert not linked.exists()


def test_explicit_state_paths_can_create_their_parents(repo: Path) -> None:
    custom = repo / "elsewhere" / "db" / "graph.db"
    override = repo / "other" / "nested" / "index.scip"
    places = raised(checkout_fixture.checkout(repo).places(str(custom)) > run)
    assert places.graph == custom
    assert custom.parent.is_dir()
    index = raised(
        IndexFiles.beside(custom, override=str(override), cache=repo / "cache")
        > run
    )
    assert not busy(index)
    assert override.parent.is_dir()


def test_a_tree_run_inside_the_git_dir_discovers_no_repository(
    repo: Path,
) -> None:
    tree = TrackedTree.of(Repository(repo))
    tree.root.mkdir(parents=True)
    scratch = Scratch.within(PurePosixPath(tree.path / "runs/run"))
    found = tree_run(
        PurePosixPath(tree.root),
        venv=PurePosixPath(tree.venv),
        scratch=scratch,
        plugins=None,
    )
    assert Checkout.at(tree.root, environment=found.environment) is None
    assert Checkout.at(repo, environment=found.environment) is not None
