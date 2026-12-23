from dataclasses import replace
from pathlib import Path
lazy from collections.abc import Callable

from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.hermetic import (
    EnvironmentFailed,
    InputEffect,
    Isolation,
    PreparationFailure,
    PytestProfile,
    PytestResult,
    TreeRun,
)
from librarian.core.indexers import Disabled
from librarian.core.keys import GraphChanged, Snapshot, Unlocked, interpreter_of
from librarian.shell.interfaces.library import Keys
from tests import tracked_trees
from tests.calls import CallLog, call
from tests.commands import Command, Invocation
from tests.program import librarian_at
from tests.support import entry, init, stage, write_file
from tests.tracked_trees import (
    UV_SYNC,
)


def _run(keys: Keys) -> TreeRun:
    with keys.tree_run() as found:
        assert isinstance(found, TreeRun)
        assert all(
            Path(entry(found.environment, name)).is_dir()
            for name in ("HOME", "TMPDIR", "PYTHONPYCACHEPREFIX")
        )
        return found


def _keyed(
    root: Path,
    *,
    starts: Callable[[Command], str] | None = None,
) -> Keys:
    revised_librarian_at = replace(
        librarian_at(root), tree=tracked_trees.tree(root, starts=starts)
    )
    found = Keys.opened(revised_librarian_at)
    assert isinstance(found, Keys)
    return found


def test_keying_refuses_a_file_deleted_after_the_graph_was_pinned(
    tmp_path: Path,
) -> None:
    root = tracked_trees.repo(tmp_path)
    app = replace(
        librarian_at(root), tree=tracked_trees.tree(root), indexers=Disabled()
    )
    _ = app.build_index()
    with app.verification() as view:
        (root / "pkg/b.py").unlink()
        assert view.snapshot(None) == GraphChanged()
    assert isinstance(Keys.opened(app), Keys)


def test_a_run_refuses_a_different_tree_than_the_snapshot_it_was_keyed_on(
    tmp_path: Path,
) -> None:
    root = tracked_trees.repo(tmp_path)
    keyed = _keyed(root)
    with keyed.tree_run() as baseline:
        assert isinstance(baseline, TreeRun)
    write_file(root, "a.py", "A = 2\n")
    with keyed.tree_run() as edited:
        assert edited == EnvironmentFailed(
            command=UV_SYNC, reason=PreparationFailure.FILES_CHANGED
        )
    write_file(root, "a.py", "A = 1\n")
    with keyed.tree_run() as restored:
        assert isinstance(restored, TreeRun)
    (root / "run.sh").chmod(0o644)
    with keyed.tree_run() as changed_mode:
        assert isinstance(changed_mode, EnvironmentFailed)


def test_a_keyed_run_requires_the_same_set_of_files(tmp_path: Path) -> None:
    root = tracked_trees.repo(tmp_path)
    keyed = _keyed(root)
    stage(root, "untracked.py")
    with keyed.tree_run() as added:
        assert isinstance(added, EnvironmentFailed)
    (root / "pkg/b.py").unlink()
    with keyed.tree_run() as replaced:
        assert isinstance(replaced, EnvironmentFailed)


def test_a_run_validates_the_actual_installation_before_handing_it_over(
    tmp_path: Path,
) -> None:
    def install(process: Command) -> str:
        write_file(process.cwd, "a.py", "A = 27\n")
        return ""

    root = tracked_trees.repo(tmp_path)
    with _keyed(root, starts=install).tree_run() as changed:
        assert changed == EnvironmentFailed(
            command=UV_SYNC, reason=PreparationFailure.FILES_CHANGED
        )
    assert (root / "a.py").read_text() == "A = 1\n"


def test_a_run_cannot_substitute_another_interpreter(tmp_path: Path) -> None:
    root = tracked_trees.repo(tmp_path)
    keyed = _keyed(root)
    pinned = interpreter_of(
        "cpython\n3.15.2\n3.15.2 (main) [Clang]\nx86_64\n0\n"
    )
    assert pinned is not None
    session = keyed.session
    expected = replace(session, pins=replace(session.pins, interpreter=pinned))
    with replace(keyed, session=expected).tree_run() as changed:
        assert changed == EnvironmentFailed(
            command=UV_SYNC, reason=PreparationFailure.INTERPRETER_CHANGED
        )


def test_run_writes_are_private_even_while_another_run_is_active(
    tmp_path: Path,
) -> None:
    root = tracked_trees.repo(tmp_path)
    keyed = _keyed(root)
    with keyed.tree_run() as first:
        assert isinstance(first, TreeRun)
        working = Path(first.root)
        tracked_trees.dirty(working)
        with keyed.tree_run() as second:
            assert isinstance(second, TreeRun)
            fresh = Path(second.root)
            assert (fresh / "a.py").read_text() == "A = 1\n"
            assert (fresh / "pkg/b.py").read_text() == "B = 2\n"
            assert not (fresh / "generated.py").exists()
            assert second.command != first.command
        assert (working / "a.py").read_text() == "A = 99\n"
        assert not fresh.exists()
    assert not working.exists()
    indexed = tracked_trees.synced(tracked_trees.tree(root))
    assert (indexed.root / "a.py").read_text() == "A = 1\n"
    assert (indexed.root / "pkg/b.py").read_text() == "B = 2\n"
    assert not (indexed.root / "generated.py").exists()


def test_refreshing_the_index_copy_leaves_an_active_run_unchanged(
    tmp_path: Path,
) -> None:
    root = tracked_trees.repo(tmp_path)
    tree = tracked_trees.tree(root)
    with _keyed(root).tree_run() as found:
        assert isinstance(found, TreeRun)
        write_file(root, "a.py", "A = 3\n")
        indexed = tracked_trees.synced(tree)
        assert indexed.copied == 1
        assert (Path(found.root) / "a.py").read_text() == "A = 1\n"
    assert (indexed.root / "a.py").read_text() == "A = 3\n"


def test_a_run_syncs_the_environment_from_the_lock_in_the_tree(
    tmp_path: Path,
) -> None:
    root = tracked_trees.repo(tmp_path)
    log = CallLog()
    tree = tracked_trees.tree(root)
    with _keyed(root, starts=tracked_trees.starting(log)).tree_run() as found:
        assert isinstance(found, TreeRun)
        projection = Path(found.root)
        venv = projection.with_name("venv")
        assert projection.parent.parent == tree.path
        assert tracked_trees.files(projection) == FrozenList((
            ".gitignore",
            "a.py",
            "link.py",
            "pkg/b.py",
            "run.sh",
        ))
    assert log.calls == FrozenList((
        call(
            "start",
            Invocation(
                arguments=UV_SYNC,
                cwd=projection,
                environment=FrozenOrderedDict((
                    ("UV_PROJECT_ENVIRONMENT", str(venv)),
                    ("UV_LINK_MODE", "copy"),
                )),
                output="CAPTURE",
                inherit="TOOLCHAIN",
            ),
        ),
    ))
    assert found.command == FrozenList((
        str(venv / "bin/python"),
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",
    ))
    assert "PYTHONPATH" not in found.environment
    assert not Path(entry(found.environment, "HOME")).exists()
    assert not projection.parent.exists()


def test_a_run_loads_the_hermetic_profile_where_hypothesis_is_locked(
    tmp_path: Path,
) -> None:
    def install(process: Command) -> str:
        venv = Path(entry(process.environment, "UV_PROJECT_ENVIRONMENT"))
        installed = "lib/python3.15/site-packages/hypothesis-6.0.dist-info"
        (venv / installed).mkdir(parents=True)
        return ""

    keyed = _keyed(tracked_trees.repo(tmp_path), starts=install)
    found = _run(keyed)
    assert found.command == FrozenList((
        str(found.root.parent / "venv/bin/python"),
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
    root = tracked_trees.repo(tmp_path)
    with _keyed(root, starts=tracked_trees.failed_start).tree_run() as found:
        assert found == EnvironmentFailed(command=UV_SYNC)


def test_unavailable_namespaces_leave_a_fixed_tree_run_without_reuse(
    tmp_path: Path,
) -> None:
    def start(process: Command) -> str:
        if process.arguments != UV_SYNC:
            raise FileNotFoundError
        return ""

    keys = _keyed(tracked_trees.repo(tmp_path), starts=start)
    profile = PytestProfile(isolation=Isolation.NAMESPACES)
    with keys.tree_run(profile=profile) as found:
        assert isinstance(found, TreeRun)
        python, *_ = found.command
        assert python == str(found.root.parent / "venv/bin/python")
        assert found.isolation is Isolation.TRACKED_TREE
        assert found.requested == profile
        assert InputEffect.NETWORK in found.limitation.inputs
        assert "namespace isolation is unavailable" in str(found.limitation)


def test_namespace_fallback_executes_pytest_with_an_exact_environment(
    tmp_path: Path,
) -> None:
    log = CallLog()

    def start(process: Command) -> str:
        executable, *_ = process.arguments
        if executable == "/usr/bin/bwrap":
            raise FileNotFoundError
        log.add("start", process.arguments[1:], process.inherit.name)
        return ""

    keys = _keyed(tracked_trees.repo(tmp_path), starts=start)
    profile = PytestProfile(isolation=Isolation.NAMESPACES)
    result = keys.pytest.run(("test_example.py",), profile=profile)
    assert isinstance(result, PytestResult)
    assert result.exit_code == 0
    assert result.limitation.unavailable is Isolation.NAMESPACES
    assert next(reversed(log.calls)) == call(
        "start",
        FrozenList((
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "test_example.py",
        )),
        "NONE",
    )


def _syncing_tool(log: CallLog) -> Callable[[Command], str]:
    def sync(process: Command) -> str:
        log.add("sync", process.arguments)
        lock = (process.cwd / "uv.lock").read_text()
        version = "1" if 'version = "1"' in lock else "2"
        path = Path(entry(process.environment, "UV_PROJECT_ENVIRONMENT"))
        tracked_trees.installed_tool(path, version)
        return ""

    return sync


def test_keying_refreshes_only_the_tracked_environment_on_a_lock_change(
    tmp_path: Path,
) -> None:
    root = tmp_path / "shop"
    init(root)
    tracked_trees.locked_project(root, "1")
    log = CallLog()

    tree = tracked_trees.tree(root, starts=_syncing_tool(log))
    tracked_trees.installed_tool(root / ".venv", "1")
    _ = tracked_trees.synced(tree)
    found = replace(librarian_at(root), tree=tree)
    _ = found.build_index()
    _ = found.refresh()
    assert isinstance(found.keys(), Snapshot)
    tracked_trees.locked_project(root, "2")
    assert isinstance(found.keys(), Unlocked)
    tracked_trees.installed_tool(root / ".venv", "2")
    assert isinstance(found.keys(), Snapshot)
    assert log.calls == FrozenList((
        call("sync", UV_SYNC),
        call("sync", UV_SYNC),
    ))
