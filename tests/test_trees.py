from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Final
lazy from collections.abc import Callable

from hypothesis import settings
from pygit2 import Repository
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.hermetic import (
    EnvironmentFailed,
    InputEffect,
    Isolation,
    PytestProfile,
    PytestResult,
    Scratch,
    TreeRun,
    tree_run,
)
from librarian.core.keys import (
    INTERPRETER_PROBE,
    Snapshot,
    Unlocked,
    interpreter_of,
)
from librarian.shell.infrastructure.shared.processes import (
    EnvironmentMode,
    Process,
    ProcessOutput,
)
from librarian.shell.infrastructure.trees import TrackedTree, TreeSync
from librarian.shell.plugins.librarian_hermetic import hermetic
from tests.fakes import CallLog, call
from tests.program import librarian_at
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


def _starting(log: CallLog, *, printed: str = "") -> Callable[[Process], str]:
    def start(process: Process) -> str:
        log.add("start", process)
        return printed

    return start


def _failed_start(process: Process) -> str:
    raise ChildProcessError(process.arguments)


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
    root: Path, *, starts: Callable[[Process], str] | None = None
) -> TrackedTree:
    found = TrackedTree.of(Repository(root))
    return TrackedTree(
        repository=found.repository,
        path=found.path,
        start=starts or _starting(CallLog()),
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


def test_the_tree_lives_in_its_checkouts_git_dir(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    tree = _tree(root)
    assert tree.root == (root / ".git").resolve() / "librarian/tree/tree"
    assert tree.venv == tree.root.with_name("venv")


def test_a_sync_copies_only_the_tracked_files(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    tree = _tree(root)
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
    tree = _tree(root)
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
    tree = _tree(root)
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
    tree = _tree(root)
    _ = _synced(tree)
    write_file(tree.root, "stray.py", "")
    _ = (tree.path / "tree.json").write_text("not json")
    assert _synced(tree).copied == len(TRACKED) + 1
    assert not (tree.root / "stray.py").exists()


def test_a_tree_without_an_environment_resolves_no_interpreter(
    tmp_path: Path,
) -> None:
    log = CallLog()
    tree = _tree(_repo(tmp_path), starts=_starting(log))
    assert tree.interpreter() is None
    assert not log.calls


def test_the_interpreter_is_the_one_the_trees_environment_resolves(
    tmp_path: Path,
) -> None:
    printed = "cpython\n3.15.2\n3.15.2 (main) [Clang]\nx86_64\n0\n"
    log = CallLog()
    tree = _tree(_repo(tmp_path), starts=_starting(log, printed=printed))
    python = tree.venv / "bin/python"
    python.parent.mkdir(parents=True)
    python.touch()
    assert tree.interpreter() == interpreter_of(printed)
    assert log.calls == FrozenList((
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
                output=ProcessOutput.CAPTURE,
                environment_mode=EnvironmentMode.EXACT,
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
    log = CallLog()
    tree = _tree(root, starts=_starting(log))
    found = _run(tree)
    assert log.calls == FrozenList((
        call(
            "start",
            Process(
                arguments=UV_SYNC,
                cwd=tree.root,
                environment=FrozenOrderedDict((
                    ("UV_PROJECT_ENVIRONMENT", str(tree.venv)),
                )),
                output=ProcessOutput.CAPTURE,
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
    tree = _tree(root)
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
    tree = _tree(root, starts=_failed_start)
    with tree.run() as found:
        assert found == EnvironmentFailed(command=UV_SYNC)


def test_unavailable_namespaces_leave_a_fixed_tree_run_without_reuse(
    tmp_path: Path,
) -> None:
    def start(process: Process) -> str:
        if process.arguments != UV_SYNC:
            raise FileNotFoundError
        return ""

    tree = _tree(_repo(tmp_path), starts=start)
    profile = PytestProfile(isolation=Isolation.NAMESPACES)
    with tree.run(profile=profile) as found:
        assert isinstance(found, TreeRun)
        python, *_ = found.command
        assert python == str(tree.venv / "bin/python")
        assert found.isolation is Isolation.TRACKED_TREE
        assert found.requested == profile
        assert InputEffect.NETWORK in found.limitation.inputs
        assert "namespace isolation is unavailable" in str(found.limitation)


def test_a_second_run_ignores_files_generated_in_the_first(
    tmp_path: Path,
) -> None:
    tree = _tree(_repo(tmp_path))
    with tree.run() as first:
        assert isinstance(first, TreeRun)
        write_file(Path(first.root), "generated.py", "")
    with tree.run() as second:
        assert isinstance(second, TreeRun)
        assert not (Path(second.root) / "generated.py").exists()


def test_namespace_fallback_executes_pytest_with_an_exact_environment(
    tmp_path: Path,
) -> None:
    log = CallLog()

    def start(process: Process) -> str:
        executable, *_ = process.arguments
        if executable == "/usr/bin/bwrap":
            raise FileNotFoundError
        log.add("start", process.arguments, process.environment_mode)
        return ""

    tree = _tree(_repo(tmp_path), starts=start)
    profile = PytestProfile(isolation=Isolation.NAMESPACES)
    result = tree.pytest(("test_example.py",), profile=profile)
    assert isinstance(result, PytestResult)
    assert result.exit_code == 0
    assert result.limitation.unavailable is Isolation.NAMESPACES
    assert next(reversed(log.calls)) == call(
        "start",
        FrozenList((
            str(tree.venv / "bin/python"),
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "test_example.py",
        )),
        EnvironmentMode.EXACT,
    )


def _locked_project(root: Path, version: str) -> None:
    write_file(
        root, "pyproject.toml", '[project]\nname = "shop"\nversion = "1"\n'
    )
    write_file(
        root, "uv.lock", f'[[package]]\nname = "tool"\nversion = "{version}"\n'
    )
    stage(root, "pyproject.toml", "uv.lock")


def _installed_tool(venv: Path, version: str) -> None:
    write_file(
        venv,
        "lib/python3.15/site-packages/tool.dist-info/METADATA",
        f"Name: tool\nVersion: {version}\n",
    )


def _syncing_tool(log: CallLog) -> Callable[[Process], str]:
    def sync(process: Process) -> str:
        log.add("sync", process.arguments)
        lock = (process.cwd / "uv.lock").read_text()
        version = "1" if 'version = "1"' in lock else "2"
        _installed_tool(
            Path(entry(process.environment, "UV_PROJECT_ENVIRONMENT")), version
        )
        return ""

    return sync


def test_keying_refreshes_only_the_tracked_environment_on_a_lock_change(
    tmp_path: Path,
) -> None:
    root = tmp_path / "shop"
    init(root)
    _locked_project(root, "1")
    log = CallLog()

    tree = _tree(root, starts=_syncing_tool(log))
    _installed_tool(root / ".venv", "1")
    _ = _run(tree)
    found = replace(librarian_at(root), tree=tree)
    _ = found.build_index()
    _ = found.refresh()
    assert isinstance(found.keys(), Snapshot)
    _locked_project(root, "2")
    assert isinstance(found.keys(), Unlocked)
    _installed_tool(root / ".venv", "2")
    assert isinstance(found.keys(), Snapshot)
    assert log.calls == FrozenList((
        call("sync", UV_SYNC),
        call("sync", UV_SYNC),
    ))


def test_failed_environment_refresh_is_retried_before_keying(
    tmp_path: Path,
) -> None:
    root = tmp_path / "shop"
    init(root)
    _locked_project(root, "1")
    tree = _tree(root)
    _installed_tool(tree.venv, "1")
    _ = _synced(tree)
    _locked_project(root, "2")
    failed = replace(tree, start=_failed_start)
    assert failed.synced() == EnvironmentFailed(command=UV_SYNC)
    assert failed.synced() == EnvironmentFailed(command=UV_SYNC)
    assert isinstance(_synced(tree), TreeSync)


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


def test_the_hermetic_profile_drops_the_database_and_derandomizes() -> None:
    found = hermetic(settings(max_examples=3))
    assert (found.database, found.derandomize, found.max_examples) == (
        None,
        True,
        3,
    )
