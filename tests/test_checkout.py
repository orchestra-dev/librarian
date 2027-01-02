from pathlib import Path, PurePosixPath

from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.codemap import NoMergeBase
from librarian.core.diff import StagedFile
from librarian.core.digests import blob_id
from librarian.core.tree import FileTree
from tests import checkout_fixture
from tests.support import (
    commit,
    init,
    repo_path,
    stage,
    unrelated_branch,
    write_file,
)


def test_changes_since_a_commit_come_from_the_diff_of_the_trees(
    repo: Path,
) -> None:
    checkout = checkout_fixture.checkout(repo)
    before = checkout.head_commit()
    _ = (repo / "notes.md").write_text("notes\n")
    stage(repo, "notes.md")
    commit(repo, "notes")
    assert checkout.changed_since(before) == ("notes.md",)
    assert checkout.changed_since(None) is None
    assert checkout.changed_since("0" * 40) is None


def test_untracked_files_are_listed_only_when_asked_for(repo: Path) -> None:
    _ = (repo / "new.py").write_text("def fresh():\n    return 1\n")
    checkout = checkout_fixture.checkout(repo)
    assert "new.py" in checkout.tracked_files(status=checkout.status())
    assert "new.py" not in checkout.tracked_files()


def test_unrelated_histories_have_no_merge_base(repo: Path) -> None:
    unrelated_branch(repo, "other")
    checkout = checkout_fixture.checkout(repo)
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
    checkout = checkout_fixture.checkout(root)
    tree = checkout.tree()
    assert isinstance(tree, FileTree)
    digests = checkout.digests(tree, status=checkout.status())
    contents = FrozenOrderedDict.of_pairs(
        (str(path), found.content) for path, found in digests.items()
    )
    assert contents == FrozenOrderedDict(
        ("edited.py", blob_id(b"y = 2\n")), ("kept.py", blob_id(b"x = 1\n"))
    )


def test_symlink_digests_match_the_git_blob_before_and_after_staging(
    repo: Path,
) -> None:
    checkout = checkout_fixture.checkout(repo)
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


def test_the_checkout_keys_the_bytes_before_git_normalizes_line_endings(
    repo: Path,
) -> None:
    write_file(repo, ".gitattributes", "*.json text eol=crlf\n")
    _ = (repo / "rates.json").write_bytes(b"1.25\r\n")
    stage(repo, ".gitattributes", "rates.json")
    checkout = checkout_fixture.checkout(repo)
    tree = checkout.tree()
    assert isinstance(tree, FileTree)
    digests = checkout.digests(tree, status=checkout.status())
    digest = digests.get(repo_path("rates.json"))
    assert digest is not None
    assert digest.content == blob_id(b"1.25\r\n")


def test_staged_uses_one_diff_between_head_and_index_even_after_worktree_edits(
    tmp_path: Path,
) -> None:
    init(tmp_path)
    checkout = checkout_fixture.checkout(tmp_path)
    write_file(tmp_path, "kept.py", "x = 1\n")
    write_file(tmp_path, "old.py", "y = 1\n")
    stage(tmp_path)
    assert FrozenList.of(checkout.staged()) == (
        StagedFile(path=PurePosixPath("kept.py"), old=None, new=b"x = 1\n"),
        StagedFile(path=PurePosixPath("old.py"), old=None, new=b"y = 1\n"),
    )
    commit(tmp_path, "initial")
    assert not FrozenList.of(checkout.staged())
    write_file(tmp_path, "kept.py", "x = 2\n")
    write_file(tmp_path, "new.py", "z = 1\n")
    (tmp_path / "old.py").unlink()
    stage(tmp_path)
    write_file(tmp_path, "kept.py", "x = 3\n")
    assert FrozenList.of(checkout.staged()) == (
        StagedFile(
            path=PurePosixPath("kept.py"), old=b"x = 1\n", new=b"x = 2\n"
        ),
        StagedFile(path=PurePosixPath("new.py"), old=None, new=b"z = 1\n"),
        StagedFile(path=PurePosixPath("old.py"), old=b"y = 1\n", new=None),
    )
