from dataclasses import field
from fcntl import LOCK_EX, flock
from hashlib import blake2b
from pathlib import Path, PurePosixPath
from shutil import rmtree
from typing import Final, final

from hypothesis import settings
from pygit2 import Repository
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.core.hermetic import (
    EnvironmentFailed,
    InsideRepository,
    Scratch,
    TreeRun,
    stale_copies,
    tree_run,
)
from librarian.core.keys import INTERPRETER_PROBE, interpreter_of
from librarian.shell.infrastructure.shared.processes import Process
from librarian.shell.infrastructure.trees import TrackedTree, TreeSync
from librarian.shell.plugins.librarian_hermetic import hermetic
from tests.fakes import CallLog, call
from tests.support import entry, init, stage, write_file

UV_SYNC: Final = FrozenList((
    "uv",
    "sync",
    "--frozen",
    "--all-packages",
    "--all-groups",
    "--quiet",
))
TRACKED: Final = FrozenOrderedDict((
    (".gitignore", "ignored/\n*.log\n"),
    ("a.py", "A = 1\n"),
    ("pkg/b.py", "B = 2\n"),
    ("run.sh", "#!/bin/sh\n"),
))


@final
@record
class Starts:
    log: CallLog = field(default_factory=CallLog)
    fails: bool = False
    printed: str = ""

    def __call__(self, process: Process) -> str:
        self.log.add("start", process)
        if self.fails:
            raise ChildProcessError(process.arguments)
        return self.printed


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    init(root)
    for path, text in TRACKED.items():
        write_file(root, path, text)
    (root / "run.sh").chmod(0o755)
    (root / "link.py").symlink_to("a.py")
    stage(root)
    write_file(root, "untracked.py", "U = 3\n")
    write_file(root, "ignored/c.py", "C = 4\n")
    write_file(root, "build.log", "log\n")
    return root


def _tree(
    root: Path, *, cache: Path, starts: Starts | None = None
) -> TrackedTree:
    found = TrackedTree.of(
        Repository(root),
        environment=FrozenOrderedDict((("XDG_CACHE_HOME", str(cache)),)),
    )
    return TrackedTree(
        repository=found.repository,
        path=found.path,
        start=starts or Starts(),
    )


def _files(root: Path) -> FrozenList[str]:
    return FrozenList(
        sorted(
            path.relative_to(root).as_posix()
            for path in root.rglob("*")
            if not path.is_dir() or path.is_symlink()
        )
    )


def _synced(tree: TrackedTree) -> TreeSync:
    synced = tree.synced()
    assert isinstance(synced, TreeSync)
    return synced


def test_the_tree_lives_in_the_cache_home_under_its_git_dir(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path)
    tree = _tree(root, cache=tmp_path / "cache")
    git_dir = (root / ".git").resolve().as_posix()
    digest = blake2b(git_dir.encode(), digest_size=8).hexdigest()
    assert tree.root == tmp_path / "cache" / "librarian/trees" / digest / "tree"
    assert tree.venv == tree.root.with_name("venv")


def test_a_sync_copies_only_the_tracked_files(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    tree = _tree(root, cache=tmp_path / "cache")
    assert _synced(tree) == TreeSync(root=tree.root, copied=5, removed=0)
    assert _files(tree.root) == FrozenList((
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
    root = _repo(tmp_path)
    tree = _tree(root, cache=tmp_path / "cache")
    _ = _synced(tree)
    kept = (tree.root / "pkg/b.py").stat().st_ino
    assert _synced(tree) == TreeSync(root=tree.root, copied=0, removed=0)
    write_file(root, "a.py", "A = 10\n")
    write_file(root, "untracked.py", "U = 30\n")
    assert _synced(tree) == TreeSync(root=tree.root, copied=1, removed=0)
    assert (tree.root / "a.py").read_text() == "A = 10\n"
    assert (tree.root / "pkg/b.py").stat().st_ino == kept


def test_a_sync_prunes_what_left_the_index_and_its_empty_folders(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path)
    tree = _tree(root, cache=tmp_path / "cache")
    _ = _synced(tree)
    index = Repository(root).index
    index.remove("pkg/b.py")
    index.write()
    (root / "run.sh").unlink()
    assert _synced(tree) == TreeSync(root=tree.root, copied=0, removed=2)
    assert _files(tree.root) == FrozenList((".gitignore", "a.py", "link.py"))
    assert not (tree.root / "pkg").exists()


def test_a_lost_manifest_rebuilds_the_tree_from_scratch(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    tree = _tree(root, cache=tmp_path / "cache")
    _ = _synced(tree)
    write_file(tree.root, "stray.py", "")
    _ = (tree.path / "tree.json").write_text("not json")
    assert _synced(tree).copied == len(TRACKED) + 1
    assert not (tree.root / "stray.py").exists()


def test_a_sync_names_the_checkout_its_copy_belongs_to(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path)
    tree = _tree(root, cache=tmp_path / "cache")
    _ = _synced(tree)
    named = (tree.path / "checkout").read_text()
    assert named == (root / ".git").resolve().as_posix()


def test_only_copies_whose_named_checkout_is_gone_are_stale() -> None:
    owners = FrozenOrderedDict[str, PurePosixPath | None]((
        ("gone", PurePosixPath("/gone/.git")),
        ("kept", PurePosixPath("/kept/.git")),
        ("unnamed", None),
    ))
    existing = FrozenOrderedSet((PurePosixPath("/kept/.git"),))
    assert stale_copies(owners, existing=existing) == FrozenOrderedSet((
        "gone",
    ))


def _deleted_checkout(tmp_path: Path, *, cache: Path) -> TrackedTree:
    tree = _tree(_repo(tmp_path / "deleted"), cache=cache)
    _ = _synced(tree)
    rmtree(tmp_path / "deleted")
    return tree


def test_a_sync_removes_the_copies_of_checkouts_that_are_gone(
    tmp_path: Path,
) -> None:
    cache = tmp_path / "cache"
    gone = _deleted_checkout(tmp_path, cache=cache)
    kept = _tree(_repo(tmp_path / "kept"), cache=cache)
    _ = _synced(kept)
    unnamed = gone.path.with_name("unnamed")
    (unnamed / "tree").mkdir(parents=True)
    current = _tree(_repo(tmp_path / "current"), cache=cache)
    _ = _synced(current)
    assert FrozenOrderedSet(
        path.name for path in gone.path.parent.iterdir()
    ) == (FrozenOrderedSet((kept.path.name, current.path.name, "unnamed")))


def test_a_sync_leaves_a_gone_checkouts_copy_another_process_holds(
    tmp_path: Path,
) -> None:
    cache = tmp_path / "cache"
    gone = _deleted_checkout(tmp_path, cache=cache)
    current = _tree(_repo(tmp_path / "current"), cache=cache)
    with (gone.path / "tree.lock").open("rb") as held:
        flock(held, LOCK_EX)
        _ = _synced(current)
    assert (gone.path / "tree.json").is_file()


def test_a_tree_inside_a_repository_is_refused(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    tree = _tree(root, cache=root / "cache")
    assert tree.synced() == InsideRepository(path=PurePosixPath(tree.path))


def test_a_tree_without_an_environment_resolves_no_interpreter(
    tmp_path: Path,
) -> None:
    starts = Starts()
    tree = _tree(_repo(tmp_path), cache=tmp_path / "cache", starts=starts)
    assert tree.interpreter() is None
    assert not starts.log.calls


def test_the_interpreter_is_the_one_the_trees_environment_resolves(
    tmp_path: Path,
) -> None:
    printed = "cpython\n3.15.2\n3.15.2 (main) [Clang]\nx86_64\n"
    starts = Starts(printed=printed)
    tree = _tree(_repo(tmp_path), cache=tmp_path / "cache", starts=starts)
    python = tree.venv / "bin/python"
    python.parent.mkdir(parents=True)
    python.touch()
    assert tree.interpreter() == interpreter_of(printed)
    assert starts.log.calls == FrozenList((
        call(
            "start",
            Process(
                arguments=FrozenList((
                    str(python),
                    "-I",
                    "-S",
                    "-c",
                    INTERPRETER_PROBE,
                )),
                cwd=tree.path,
                environment=FrozenOrderedDict(),
                captured=True,
            ),
        ),
    ))


def _run(tree: TrackedTree) -> TreeRun:
    with tree.run() as found:
        assert isinstance(found, TreeRun)
        assert all(
            Path(entry(found.environment, name)).is_dir()
            for name in ("HOME", "TMPDIR", "PYTHONPYCACHEPREFIX")
        )
        return found


def test_a_run_syncs_the_environment_from_the_lock_in_the_tree(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path)
    starts = Starts()
    tree = _tree(root, cache=tmp_path / "cache", starts=starts)
    found = _run(tree)
    assert starts.log.calls == FrozenList((
        call(
            "start",
            Process(
                arguments=UV_SYNC,
                cwd=tree.root,
                environment=FrozenOrderedDict((
                    ("UV_PROJECT_ENVIRONMENT", str(tree.venv)),
                )),
                captured=True,
            ),
        ),
    ))
    assert found.root == PurePosixPath(tree.root)
    assert found.command == FrozenList((
        str(tree.venv / "bin/python"),
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",
    ))
    assert "PYTHONPATH" not in found.environment
    assert not Path(entry(found.environment, "HOME")).exists()
    assert _files(tree.root) == FrozenList((
        ".gitignore",
        "a.py",
        "link.py",
        "pkg/b.py",
        "run.sh",
    ))


def test_a_run_loads_the_hermetic_profile_where_hypothesis_is_locked(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path)
    tree = _tree(root, cache=tmp_path / "cache")
    installed = "lib/python3.15/site-packages/hypothesis-6.0.dist-info"
    (tree.venv / installed).mkdir(parents=True)
    found = _run(tree)
    assert found.command == FrozenList((
        str(tree.venv / "bin/python"),
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",
        "-p",
        "librarian_hermetic",
    ))
    plugins = Path(entry(found.environment, "PYTHONPATH"))
    assert (plugins / "librarian_hermetic.py").is_file()


def test_a_run_whose_environment_fails_to_sync_says_so(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    starts = Starts(fails=True)
    tree = _tree(root, cache=tmp_path / "cache", starts=starts)
    with tree.run() as found:
        assert found == EnvironmentFailed(command=UV_SYNC)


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
        ("HYPOTHESIS_STORAGE_DIRECTORY", "/s/hypothesis"),
        ("PYTHONPATH", "/p"),
    ))
    assert scratch.folders() == FrozenList(
        PurePosixPath(f"/s/{name}")
        for name in ("home", "tmp", "pycache", "hypothesis")
    )


def test_the_hermetic_profile_drops_the_database_and_derandomizes() -> None:
    found = hermetic(settings(max_examples=3))
    assert (found.database, found.derandomize, found.max_examples) == (
        None,
        True,
        3,
    )
