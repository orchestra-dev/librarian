from dataclasses import replace
from pathlib import Path, PurePosixPath

from pygit2 import Repository
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.hermetic import (
    EnvironmentFailed,
    Scratch,
    TreeSync,
    tree_run,
)
from librarian.core.keys import INTERPRETER_PROBE, interpreter_of
from tests import tracked_trees
from tests.calls import CallLog, call
from tests.commands import Invocation
from tests.support import init, write_file
from tests.tracked_trees import (
    TRACKED,
    UV_SYNC,
)


def test_the_tree_lives_in_its_checkouts_git_dir(tmp_path: Path) -> None:
    root = tracked_trees.repo(tmp_path)
    tree = tracked_trees.tree(root)
    assert tree.root == (root / ".git").resolve() / "librarian/tree/tree"
    assert tree.venv == tree.root.with_name("venv")


def test_a_sync_copies_only_the_tracked_files(tmp_path: Path) -> None:
    root = tracked_trees.repo(tmp_path)
    tree = tracked_trees.tree(root)
    assert tracked_trees.synced(tree) == TreeSync(
        root=tree.root, copied=5, removed=0
    )
    assert tracked_trees.files(tree.root) == FrozenList((
        ".gitignore",
        "a.py",
        "link.py",
        "pkg/b.py",
        "run.sh",
    ))
    assert (tree.root / "pkg/b.py").read_text() == "B = 2\n"
    assert (tree.root / "link.py").readlink() == Path("a.py")
    assert (tree.root / "run.sh").stat().st_mode & 0o777 == 0o755
    assert (tree.root / "a.py").stat().st_mode & 0o777 == 0o644


def test_a_sync_after_one_edit_copies_that_file_alone(tmp_path: Path) -> None:
    root = tracked_trees.repo(tmp_path)
    tree = tracked_trees.tree(root)
    _ = tracked_trees.synced(tree)
    kept = (tree.root / "pkg/b.py").stat().st_ino
    assert tracked_trees.synced(tree) == TreeSync(
        root=tree.root, copied=0, removed=0
    )
    write_file(root, "a.py", "A = 10\n")
    write_file(root, "untracked.py", "U = 30\n")
    assert tracked_trees.synced(tree) == TreeSync(
        root=tree.root, copied=1, removed=0
    )
    assert (tree.root / "a.py").read_text() == "A = 10\n"
    assert (tree.root / "pkg/b.py").stat().st_ino == kept


def test_a_sync_prunes_what_left_the_index_and_its_empty_folders(
    tmp_path: Path,
) -> None:
    root = tracked_trees.repo(tmp_path)
    tree = tracked_trees.tree(root)
    _ = tracked_trees.synced(tree)
    index = Repository(root).index
    index.remove("pkg/b.py")
    index.write()
    (root / "run.sh").unlink()
    assert tracked_trees.synced(tree) == TreeSync(
        root=tree.root, copied=0, removed=2
    )
    assert tracked_trees.files(tree.root) == FrozenList((
        ".gitignore",
        "a.py",
        "link.py",
    ))
    assert not (tree.root / "pkg").exists()


def test_a_lost_manifest_rebuilds_the_tree_from_scratch(tmp_path: Path) -> None:
    root = tracked_trees.repo(tmp_path)
    tree = tracked_trees.tree(root)
    _ = tracked_trees.synced(tree)
    write_file(tree.root, "stray.py", "")
    _ = (tree.path / "tree.json").write_text("not json")
    assert tracked_trees.synced(tree).copied == len(TRACKED) + 1
    assert not (tree.root / "stray.py").exists()


def test_the_analyzer_never_inherits_writes_to_a_previous_copy(
    tmp_path: Path,
) -> None:
    tree = tracked_trees.tree(tracked_trees.repo(tmp_path))
    tracked_trees.dirty(tracked_trees.synced(tree).root)
    with tree.indexing() as prepared:
        assert isinstance(prepared, TreeSync)
        assert (prepared.root / "a.py").read_text() == "A = 1\n"
        assert (prepared.root / "pkg/b.py").read_text() == "B = 2\n"
        assert not (prepared.root / "generated.py").exists()
    assert tracked_trees.synced(tree).copied == 0


def test_a_tree_without_an_environment_resolves_no_interpreter(
    tmp_path: Path,
) -> None:
    log = CallLog()
    tree = tracked_trees.tree(
        tracked_trees.repo(tmp_path), starts=tracked_trees.starting(log)
    )
    assert tree.interpreter() is None
    assert not log.calls


def test_the_interpreter_is_the_one_the_trees_environment_resolves(
    tmp_path: Path,
) -> None:
    printed = "cpython\n3.15.2\n3.15.2 (main) [Clang]\nx86_64\n0\n"
    log = CallLog()
    tree = tracked_trees.tree(
        tracked_trees.repo(tmp_path),
        starts=tracked_trees.starting(log, printed=printed),
    )
    python = tree.venv / "bin/python"
    python.parent.mkdir(parents=True)
    python.touch()
    assert tree.interpreter() == interpreter_of(printed)
    assert log.calls == FrozenList((
        call(
            "start",
            Invocation(
                arguments=FrozenList((
                    str(python),
                    "-I",
                    "-S",
                    "-c",
                    INTERPRETER_PROBE,
                )),
                cwd=tree.path,
                environment=FrozenOrderedDict(),
                output="CAPTURE",
                inherit="NONE",
            ),
        ),
    ))


def test_failed_environment_refresh_is_retried_before_keying(
    tmp_path: Path,
) -> None:
    root = tmp_path / "shop"
    init(root)
    tracked_trees.locked_project(root, "1")
    tree = tracked_trees.tree(root)
    tracked_trees.installed_tool(tree.venv, "1")
    _ = tracked_trees.synced(tree)
    tracked_trees.locked_project(root, "2")
    failed = replace(tree, start=tracked_trees.failed_start)
    assert failed.synced() == EnvironmentFailed(command=UV_SYNC)
    assert failed.synced() == EnvironmentFailed(command=UV_SYNC)
    assert isinstance(tracked_trees.synced(tree), TreeSync)


def test_the_fixed_environment_names_every_variable_a_run_sees() -> None:
    scratch = Scratch.within(PurePosixPath("/s"))
    found = tree_run(
        PurePosixPath("/t/tree"),
        venv=PurePosixPath("/t/venv"),
        scratch=scratch,
        plugins=PurePosixPath("/p"),
    )
    assert found.environment == FrozenOrderedDict((
        ("PATH", "/t/venv/bin:/usr/bin:/bin"),
        ("HOME", "/s/home"),
        ("TMPDIR", "/s/tmp"),
        ("LANG", "C.UTF-8"),
        ("LC_ALL", "C.UTF-8"),
        ("TZ", "UTC"),
        ("PYTHONHASHSEED", "0"),
        ("PYTHONNOUSERSITE", "1"),
        ("PYTHONSAFEPATH", "1"),
        ("PYTHONPYCACHEPREFIX", "/s/pycache"),
        ("GIT_CEILING_DIRECTORIES", "/t"),
        ("HYPOTHESIS_STORAGE_DIRECTORY", "/s/hypothesis"),
        ("PYTHONPATH", "/p"),
    ))
    assert scratch.folders() == FrozenList(
        PurePosixPath(f"/s/{name}")
        for name in ("home", "tmp", "pycache", "hypothesis")
    )
