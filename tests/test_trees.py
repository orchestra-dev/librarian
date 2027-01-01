from os import utime
from pathlib import Path, PurePosixPath

import pytest
from pygit2 import Repository
from std.collections import FrozenList, FrozenOrderedDict
from std.record import amend, to

from librarian.core.hermetic import (
    EnvironmentFailed,
    Scratch,
    TreeSync,
    tree_run,
)
from librarian.core.keys import INTERPRETER_PROBE, interpreter_of
from librarian.core.resync import IndexPolicy
from librarian.shell.infrastructure.trees import TrackedTree
from tests import tracked_trees
from tests.calls import CallLog, call
from tests.commands import Invocation
from tests.support import init, stage, write_file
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


def test_a_batch_replaces_a_stale_staging_link_before_copying_siblings(
    tmp_path: Path,
) -> None:
    root = tracked_trees.repo(tmp_path)
    tree = tracked_trees.tree(root)
    _ = tracked_trees.synced(tree)
    staging = tree.path / "staging"
    saved = tree.root / "a.py"
    staging.symlink_to(saved)
    write_file(root, "pkg/deep/a.py", "A = 2\n")
    write_file(root, "pkg/deep/b.py", "B = 3\n")
    stage(root, "pkg/deep/a.py", "pkg/deep/b.py")
    assert tracked_trees.synced(tree).copied == 2
    assert not staging.is_symlink()
    assert not staging.exists()
    assert saved.read_text() == "A = 1\n"
    assert (tree.root / "pkg/deep/a.py").read_text() == "A = 2\n"
    assert (tree.root / "pkg/deep/b.py").read_text() == "B = 3\n"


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
    with tree.indexing() as prepare:
        prepared = prepare()
        assert isinstance(prepared, TreeSync)
        assert (prepared.root / "a.py").read_text() == "A = 1\n"
        assert (prepared.root / "pkg/b.py").read_text() == "B = 2\n"
        assert not (prepared.root / "generated.py").exists()
    assert tracked_trees.synced(tree).copied == 0


def test_indexing_keeps_only_a_verified_tree_after_a_source_edit(
    tmp_path: Path,
) -> None:
    root = tracked_trees.repo(tmp_path)
    tree = tracked_trees.tree(root)
    _ = tracked_trees.synced(tree)
    before = (tree.root / "pkg/b.py").stat()
    write_file(root, "a.py", "A = 100\n")
    with tree.indexing(policy=IndexPolicy.LOCAL) as prepare:
        updated = prepare()
        assert updated == TreeSync(root=tree.root, copied=1, removed=0)
        assert (tree.root / "a.py").read_text() == "A = 100\n"
        assert (tree.root / "pkg/b.py").stat().st_ino == before.st_ino
    _ = (tree.root / "a.py").write_text("A = 999\n")
    with tree.indexing(policy=IndexPolicy.LOCAL) as prepare:
        rebuilt = prepare()
        assert isinstance(rebuilt, TreeSync)
        assert (tree.root / "a.py").read_text() == "A = 100\n"


def test_indexing_checks_directories_link_targets_and_modes(
    tmp_path: Path,
) -> None:
    tree = tracked_trees.tree(tracked_trees.repo(tmp_path))
    _ = tracked_trees.synced(tree)
    (tree.root / "new_provider").mkdir()
    with tree.indexing(policy=IndexPolicy.LOCAL) as prepare:
        _ = prepare()
        assert not (tree.root / "new_provider").exists()
    (tree.root / "run.sh").chmod(0o644)
    with tree.indexing(policy=IndexPolicy.LOCAL) as prepare:
        _ = prepare()
        assert (tree.root / "run.sh").stat().st_mode & 0o777 == 0o755
    link = tree.root / "link.py"
    link.unlink()
    link.symlink_to("pkg/b.py")
    with tree.indexing(policy=IndexPolicy.LOCAL) as prepare:
        _ = prepare()
        assert link.readlink() == Path("a.py")


def test_a_rust_claim_keeps_the_verified_editable_package_and_drops_build_output(
    tmp_path: Path,
) -> None:
    root = tracked_trees.repo(tmp_path)
    write_file(root, "tools/pyproject.toml", "[project]\n")
    write_file(root, "src/lib.rs", "fn first() {}\n")
    stage(root, "tools/pyproject.toml", "src/lib.rs")
    tree = tracked_trees.tree(root)
    with tree.indexing(policy=IndexPolicy.CLAIM) as prepare:
        assert prepare() == TreeSync(root=tree.root, copied=7, removed=0)
    config = tree.root / "tools/pyproject.toml"
    before = config.stat()
    write_file(tree.root, "target/debug/build/generated.rs", "")
    write_file(root, "src/lib.rs", "fn second() {}\n")
    with tree.indexing(policy=IndexPolicy.CLAIM) as prepare:
        assert prepare() == TreeSync(root=tree.root, copied=1, removed=0)
        assert not (tree.root / "target").exists()
        assert (tree.root / "src/lib.rs").read_text() == "fn second() {}\n"
        assert config.stat().st_ino == before.st_ino
        assert config.stat().st_mtime_ns == before.st_mtime_ns


def test_a_claim_rebuilds_a_changed_projection_with_its_original_timestamp(
    tmp_path: Path,
) -> None:
    tree = tracked_trees.tree(tracked_trees.repo(tmp_path))
    initial = tracked_trees.synced(tree)
    config = tree.root / "a.py"
    before = config.stat()
    _ = config.write_text("A = 9\n")
    utime(config, ns=(before.st_atime_ns, before.st_mtime_ns))
    with tree.indexing(policy=IndexPolicy.CLAIM) as prepare:
        assert prepare() == initial
        assert config.read_text() == "A = 1\n"


def test_a_claim_keeps_tracked_target_files_and_rejects_extra_inputs(
    tmp_path: Path,
) -> None:
    root = tracked_trees.repo(tmp_path)
    write_file(root, "target/source.rs", "fn kept() {}\n")
    stage(root, "target/source.rs")
    tree = tracked_trees.tree(root)
    initial = tracked_trees.synced(tree)
    with tree.indexing(policy=IndexPolicy.CLAIM) as prepare:
        assert prepare() == TreeSync(root=tree.root, copied=0, removed=0)
    write_file(tree.root, "target/unknown.rs", "")
    with tree.indexing(policy=IndexPolicy.CLAIM) as prepare:
        assert prepare() == initial
        assert (tree.root / "target/source.rs").read_text() == "fn kept() {}\n"
        assert not (tree.root / "target/unknown.rs").exists()


def test_a_claim_never_clears_output_through_redirected_directories(
    tmp_path: Path,
) -> None:
    tree = tracked_trees.tree(tracked_trees.repo(tmp_path))
    initial = tracked_trees.synced(tree)
    outside = tmp_path / "outside"
    write_file(outside, "target/kept.rs", "fn kept() {}\n")
    (tree.root / "target").symlink_to(outside / "target")
    with tree.indexing(policy=IndexPolicy.CLAIM) as prepare:
        assert prepare() == initial
        assert not (tree.root / "target").is_symlink()
    _ = tree.root.rename(tree.path / "saved")
    tree.root.symlink_to(outside)
    with tree.indexing(policy=IndexPolicy.CLAIM) as prepare:
        assert prepare() == initial
        assert not tree.root.is_symlink()
    _ = tree.path.rename(tree.path.with_name("original"))
    tree.path.symlink_to(outside)
    with (
        pytest.raises(PermissionError),
        tree.indexing(policy=IndexPolicy.CLAIM) as prepare,
    ):
        _ = prepare()
    assert (outside / "target/kept.rs").read_text() == "fn kept() {}\n"
    assert not (outside / "tree.lock").exists()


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
    failed = amend(tree, to(TrackedTree, start=tracked_trees.failed_start))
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


def test_a_directory_cannot_take_the_place_of_an_edited_file(
    tmp_path: Path,
) -> None:
    root = tracked_trees.repo(tmp_path)
    tree = tracked_trees.tree(root)
    _ = tracked_trees.synced(tree)
    target = tree.root / "a.py"
    target.unlink()
    target.mkdir()
    write_file(root, "a.py", "A = 20\n")
    with tree.indexing(policy=IndexPolicy.LOCAL) as prepare:
        result = prepare()
        assert isinstance(result, TreeSync)
        assert target.read_text() == "A = 20\n"


def test_an_index_tree_redirected_to_a_directory_is_replaced(
    tmp_path: Path,
) -> None:
    tree = tracked_trees.tree(tracked_trees.repo(tmp_path))
    _ = tracked_trees.synced(tree)
    redirected = tree.root.rename(tree.path / "external")
    tree.root.symlink_to(redirected, target_is_directory=True)
    _ = (redirected / "a.py").write_text("A = 5\n")
    with tree.indexing(policy=IndexPolicy.LOCAL) as prepare:
        result = prepare()
        assert isinstance(result, TreeSync)
        assert not tree.root.is_symlink()
        assert (result.root / "a.py").read_text() == "A = 1\n"
    assert (redirected / "a.py").read_text() == "A = 5\n"


def test_shared_indexing_rebuilds_even_an_unchanged_private_copy(
    tmp_path: Path,
) -> None:
    tree = tracked_trees.tree(tracked_trees.repo(tmp_path))
    original = tracked_trees.synced(tree)
    with tree.indexing() as prepare:
        result = prepare()
        assert result == original
