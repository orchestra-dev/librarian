from enum import Enum, auto
from pathlib import Path, PurePosixPath
from shutil import rmtree

import pytest
from pygit2 import Repository
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.codemap import NoMergeBase
from librarian.core.digests import Digest, blob_id
from librarian.core.hermetic import Scratch, tree_run
from librarian.core.tree import FileTree
from librarian.shell.file_reads import paths_absent
from librarian.shell.infrastructure.checkout import Checkout
from librarian.shell.infrastructure.index import IndexFiles
from librarian.shell.infrastructure.trees import TrackedTree
from librarian.shell.tracked_files import unchanged
from tests.support import (
    add_worktree,
    commit,
    init,
    repo_path,
    stage,
    unrelated_branch,
    write_file,
)


def _checkout(repo: Path) -> Checkout:
    found = Checkout.at(repo, environment=FrozenOrderedDict[str, str]())
    assert found is not None
    return found


class Removal(Enum):
    CHECKOUT = auto()
    PRUNED = auto()


def _remove_worktree(
    repo: Path,
    *,
    checkout: Checkout,
    removal: Removal,
) -> None:
    state = checkout.graph_database(None).parent
    rmtree(checkout.root)
    if removal is Removal.PRUNED:
        Repository(repo).lookup_worktree("linked").prune()
    else:
        rmtree(state)
    assert state.parent.exists() == (removal is Removal.CHECKOUT)
    assert not state.exists()


@pytest.mark.parametrize("removal", FrozenList(Removal))
def test_delayed_writers_cannot_restore_a_removed_worktree(
    repo: Path,
    removal: Removal,
) -> None:
    linked = repo / "linked"
    add_worktree(repo, "linked", linked)
    checkout = _checkout(linked)
    tree = TrackedTree.of(checkout.repository)
    database = checkout.graph_database(None)
    index = IndexFiles.beside(database, override=None, cache=repo / "cache")
    _ = tree.synced()
    assert not index.busy()
    _remove_worktree(repo, checkout=checkout, removal=removal)
    with pytest.raises(FileNotFoundError):
        _ = checkout.graph_database(None)
    with pytest.raises(FileNotFoundError):
        _ = tree.synced()
    with pytest.raises(FileNotFoundError):
        _ = index.busy()
    assert not database.parent.exists()
    assert database.parent.parent.exists() == (removal is Removal.CHECKOUT)
    assert not linked.exists()


def test_explicit_state_paths_can_create_their_parents(repo: Path) -> None:
    custom = repo / "elsewhere" / "db" / "graph.db"
    override = repo / "other" / "nested" / "index.scip"
    assert _checkout(repo).graph_database(str(custom)) == custom
    assert custom.parent.is_dir()
    index = IndexFiles.beside(
        custom, override=str(override), cache=repo / "cache"
    )
    assert not index.busy()
    assert override.parent.is_dir()


def test_changes_since_a_commit_come_from_the_diff_of_the_trees(
    repo: Path,
) -> None:
    checkout = _checkout(repo)
    before = checkout.head_commit()
    _ = (repo / "notes.md").write_text("notes\n")
    stage(repo, "notes.md")
    commit(repo, "notes")
    assert checkout.changed_since(before) == ("notes.md",)
    assert checkout.changed_since(None) is None
    assert checkout.changed_since("0" * 40) is None


def test_untracked_files_are_listed_only_when_asked_for(repo: Path) -> None:
    _ = (repo / "new.py").write_text("def fresh():\n    return 1\n")
    checkout = _checkout(repo)
    assert "new.py" in checkout.tracked_files(status=checkout.status())
    assert "new.py" not in checkout.tracked_files()


def test_unrelated_histories_have_no_merge_base(repo: Path) -> None:
    unrelated_branch(repo, "other")
    checkout = _checkout(repo)
    assert checkout.merge_base("other") == NoMergeBase(revision="other")
    assert checkout.merge_base("HEAD") == checkout.head_commit()


def test_edited_and_clean_files_read_as_the_same_kind_of_blob_id(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    init(root)
    write_file(root, "kept.py", "x = 1\n")
    write_file(root, "edited.py", "y = 1\n")
    stage(root)
    commit(root, "init")
    write_file(root, "edited.py", "y = 2\n")
    checkout = _checkout(root)
    tree = checkout.tree()
    assert isinstance(tree, FileTree)
    digests = checkout.digests(tree, status=checkout.status())
    contents = FrozenOrderedDict(
        (str(path), found.content) for path, found in digests.items()
    )
    assert contents == FrozenOrderedDict((
        ("edited.py", blob_id(b"y = 2\n")),
        ("kept.py", blob_id(b"x = 1\n")),
    ))


def test_symlink_digests_match_the_git_blob_before_and_after_staging(
    repo: Path,
) -> None:
    checkout = _checkout(repo)
    link = repo / "alias"
    link.symlink_to("old")
    stage(repo, "alias")
    link.unlink()
    link.symlink_to("./new")
    tree = checkout.tree()
    assert isinstance(tree, FileTree)
    before = checkout.digests(tree, status=checkout.status())
    stage(repo, "alias")
    after = checkout.digests(tree, status=checkout.status())
    assert before == after
    assert any(digest.content == blob_id(b"./new") for digest in after.values())


def test_an_edit_hidden_by_git_status_cannot_use_the_staged_blob(
    repo: Path,
) -> None:
    path = "rates.json"
    staged = FrozenOrderedDict[str, Digest](((path, blob_id(b"1.25\n")),))
    write_file(repo, path, "1.25\n")
    assert unchanged(repo, staged) == staged
    write_file(repo, path, "1.50\n")
    assert not unchanged(repo, staged)
    write_file(repo, path, "1.25\n")
    assert unchanged(repo, staged) == staged


def test_the_checkout_keys_the_bytes_before_git_normalizes_line_endings(
    repo: Path,
) -> None:
    write_file(repo, ".gitattributes", "*.json text eol=crlf\n")
    _ = (repo / "rates.json").write_bytes(b"1.25\r\n")
    stage(repo, ".gitattributes", "rates.json")
    checkout = _checkout(repo)
    tree = checkout.tree()
    assert isinstance(tree, FileTree)
    digests = checkout.digests(tree, status=checkout.status())
    digest = digests.get(repo_path("rates.json"))
    assert digest is not None
    assert digest.content == blob_id(b"1.25\r\n")


def test_a_tree_run_inside_the_git_dir_discovers_no_repository(
    repo: Path,
) -> None:
    tree = TrackedTree.of(Repository(repo))
    tree.root.mkdir(parents=True)
    found = tree_run(
        PurePosixPath(tree.root),
        venv=PurePosixPath(tree.venv),
        scratch=Scratch.within(PurePosixPath(tree.path / "runs/run")),
        plugins=None,
    )
    assert Checkout.at(tree.root, environment=found.environment) is None
    assert Checkout.at(repo, environment=found.environment) is not None


def test_an_inaccessible_lookup_is_not_evidence_of_absence(
    tmp_path: Path,
) -> None:
    candidate = "pkg/config.py"
    assert paths_absent(tmp_path, (candidate,))
    pkg = tmp_path / "pkg"
    pkg.symlink_to("pkg")
    assert not paths_absent(tmp_path, (candidate,))
