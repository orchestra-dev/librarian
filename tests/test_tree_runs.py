from hashlib import sha256
from os import scandir, utime
from pathlib import Path, PurePosixPath
from sys import implementation
from typing import Final
lazy from collections.abc import Callable

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to

from librarian.core.hermetic import (
    EnvironmentFailed,
    InputEffect,
    InstallationScope,
    Isolation,
    PreparationFailure,
    ProcessProfile,
    PytestResult,
    Scratch,
    TreeRun,
)
from librarian.core.indexers import Disabled
from librarian.core.keys import (
    GraphChanged,
    Pins,
    Snapshot,
    Unlocked,
    interpreter_of,
)
from librarian.shell.application import Librarian
from librarian.shell.infrastructure.shared.installation import entry_evidence
from librarian.shell.interfaces.library import Keys
from librarian.shell.isolation import LAUNCHER, Namespace, SystemFiles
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
    revised_librarian_at = amend(
        librarian_at(root),
        to(Librarian, tree=tracked_trees.tree(root, starts=starts)),
    )
    found = Keys.opened(revised_librarian_at)
    assert isinstance(found, Keys)
    return found


def test_keying_refuses_a_file_deleted_after_the_graph_was_pinned(
    tmp_path: Path,
) -> None:
    root = tracked_trees.repo(tmp_path)
    app = amend(
        librarian_at(root),
        to(Librarian, tree=tracked_trees.tree(root), indexers=Disabled()),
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
    expected = amend(
        session,
        to(Snapshot, pins=amend(session.pins, to(Pins, interpreter=pinned))),
    )
    with amend(keyed, to(Keys, session=expected)).tree_run() as changed:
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


def test_namespace_probe_and_execution_share_mounts_and_keep_unknown_effects(
    tmp_path: Path,
) -> None:
    log = CallLog()
    starts = tracked_trees.starting(log)
    keys = _keyed(tracked_trees.repo(tmp_path), starts=starts)
    profile = ProcessProfile(isolation=Isolation.NAMESPACES)
    with keys.tree_run(profile=profile) as found:
        assert isinstance(found, TreeRun)
        assert found.isolation is Isolation.NAMESPACES
        assert found.limitation.unavailable is None
        assert found.limitation.inputs == FrozenOrderedSet((
            InputEffect.CLOCK,
            InputEffect.RANDOMNESS,
            InputEffect.SUBPROCESSES,
            InputEffect.GENERATED_FILES,
            InputEffect.NATIVE_INPUTS,
        ))
        assert next(reversed(log.calls)) == call(
            "start",
            Invocation(
                arguments=FrozenList((
                    *found.command[:-4],
                    "-I",
                    "-S",
                    "-c",
                    "pass",
                )),
                cwd=Path(found.root),
                environment=found.environment,
                output="SILENT",
                inherit="NONE",
            ),
        )
        launcher, *_ = found.command
        assert launcher == str(LAUNCHER)
        assert "--unshare-all" in found.command
        assert "--disable-userns" in found.command
        assert "--remount-ro" in found.command
        assert "--proc" in found.command
        assert found.command.count("--bind") == 1


def test_namespaces_reject_ambiguous_paths_and_writable_overlays() -> None:
    directory = PurePosixPath("/work")
    source = PurePosixPath("/source")
    layout = Namespace(
        directory=directory, readonly=FrozenOrderedDict(((directory, source),))
    )
    prefix = layout.prefix()
    assert prefix is not None
    assert "--bind" not in prefix
    assert "--proc" not in prefix
    for name in (
        "relative",
        "/",
        "//work",
        "/work/../outside",
        "/proc/self",
        "/dev",
        "/scratch/home",
    ):
        path = PurePosixPath(name)
        mounts = FrozenOrderedDict(((path, source),))
        assert amend(layout, to(Namespace, readonly=mounts)).prefix() is None
        assert amend(layout, to(Namespace, directory=path)).prefix() is None
    for origin in ("/", "../outside", "/source/../outside"):
        sources = FrozenOrderedDict(((directory, PurePosixPath(origin)),))
        assert amend(layout, to(Namespace, readonly=sources)).prefix() is None
    scratch = Scratch.within(directory / "writable")
    assert amend(layout, to(Namespace, scratch=scratch)).prefix() is None
    linked = amend(layout, to(Namespace, executable=directory / "program"))
    assert (
        amend(linked, to(Namespace, system=SystemFiles.PROCESS)).prefix()
        is None
    )
    assert amend(linked, to(Namespace, executable=source)).prefix() is None


def test_writable_output_is_independent_of_the_read_only_tree() -> None:
    directory = PurePosixPath("/work")
    source = PurePosixPath("/source")
    layout = Namespace(
        directory=directory, readonly=FrozenOrderedDict(((directory, source),))
    )
    assert amend(layout, to(Namespace, scratch_source=source)).prefix() is None
    output = Scratch.within(PurePosixPath("/output"))
    outside = PurePosixPath("../outside")
    assert (
        amend(
            layout, to(Namespace, scratch=output, scratch_source=outside)
        ).prefix()
        is None
    )
    scratch = PurePosixPath("/private")
    placed = amend(
        layout, to(Namespace, scratch=output, scratch_source=scratch)
    )
    prefix = placed.prefix()
    assert prefix is not None
    assert "--bind /private /output" in " ".join(prefix)


def test_unavailable_namespaces_leave_a_fixed_tree_run_without_reuse(
    tmp_path: Path,
) -> None:
    def start(process: Command) -> str:
        if process.arguments != UV_SYNC:
            raise FileNotFoundError
        return ""

    keys = _keyed(tracked_trees.repo(tmp_path), starts=start)
    profile = ProcessProfile(isolation=Isolation.NAMESPACES)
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
    profile = ProcessProfile(isolation=Isolation.NAMESPACES)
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


def test_a_broken_private_installation_cannot_confirm_the_local_one(
    tmp_path: Path,
) -> None:
    root = tmp_path / "shop"
    init(root)
    tracked_trees.locked_project(root, "1")
    sync = _syncing_tool(CallLog())
    tree = tracked_trees.tree(root, starts=sync)
    tracked_trees.installed_tool(root / ".venv", "1")
    app = amend(librarian_at(root), to(Librarian, tree=tree))
    before = Keys.opened(app)
    assert isinstance(before, Keys)
    info = tree.venv / "lib/python3.15/site-packages/tool.dist-info"
    _ = (info / "METADATA").write_text("Version: 1\n")
    assert isinstance(before.refreshed(), EnvironmentFailed)
    tracked_trees.installed_tool(tree.venv, "1")
    restored = before.refreshed()
    assert isinstance(restored, Keys)
    assert restored.session == before.session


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
    found = amend(librarian_at(root), to(Librarian, tree=tree))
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


_INTERPRETER: Final = "cpython\n3.15.2\n3.15.2 (main) [Clang]\nx86_64\n0\n"
_PROVIDER: Final = "lib/python3.15/site-packages/tool.py"


def _local_project(
    root: Path,
    log: CallLog,
    *,
    compile_sources: Callable[[Command], str] = tracked_trees.failed_start,
) -> Keys:
    def install(process: Command) -> str:
        if "compileall" in process.arguments:
            return compile_sources(process)
        if "UV_PROJECT_ENVIRONMENT" not in process.environment:
            return _INTERPRETER
        venv = Path(entry(process.environment, "UV_PROJECT_ENVIRONMENT"))
        log.add("sync", process.arguments)
        if (venv / _PROVIDER).exists():
            log.add("checked", venv)
        else:
            log.add("installed", venv)
            write_file(venv, "bin/python", "python")
            write_file(venv, _PROVIDER, "original")
            tracked_trees.installed_tool(venv, "1")
        return ""

    init(root)
    tracked_trees.locked_project(root, "1")
    write_file(root, "main.py", "value = 1\n")
    stage(root, "main.py")
    tracked_trees.installed_tool(root / ".venv", "1")
    return _keyed(root, starts=install)


def _venv(tree: TreeRun) -> Path:
    python, *_ = tree.command
    return Path(python).parent.parent


def _bytecode(source: Path) -> Path:
    relative = source.relative_to(source.anchor)
    return relative.with_suffix(f".{implementation.cache_tag}.pyc")


def _compiler(process: Command) -> str:
    python, *_ = process.arguments
    package = Path(python).parent.parent / _PROVIDER
    options = process.arguments
    assert options[-4:] == FrozenList((
        "--invalidation-mode",
        "checked-hash",
        "--",
        str(package),
    ))
    [prefix] = (
        option for option in options if option.startswith("pycache_prefix=")
    )
    cache = Path(prefix.removeprefix("pycache_prefix="))
    output = str(_bytecode(package))
    write_file(cache, output, "compiled")
    return ""


def _scratch_cache(tree: TreeRun) -> Path:
    return Path(entry(tree.environment, "PYTHONPYCACHEPREFIX"))


def test_only_compiler_output_can_seed_the_next_private_cache(
    tmp_path: Path,
) -> None:
    keys = _local_project(
        tmp_path / "project", CallLog(), compile_sources=_compiler
    )
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as first:
        assert isinstance(first, TreeRun)
        cache = _scratch_cache(first)
        module = _bytecode(_venv(first) / _PROVIDER)
        project = _bytecode(Path(first.root) / "main.py")
        write_file(cache, str(module), "untrusted")
        write_file(cache, str(project), "project")
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as second:
        assert isinstance(second, TreeRun)
        fresh = _scratch_cache(second)
        assert fresh != cache
        assert (fresh / module).read_text() == "compiled"
        assert not (fresh / project).exists()
        write_file(fresh, str(module), "changed")
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as third:
        assert isinstance(third, TreeRun)
        assert (_scratch_cache(third) / module).read_text() == "compiled"


def test_damaged_compiled_code_invalidates_the_installation(
    tmp_path: Path,
) -> None:
    log = CallLog()
    keys = _local_project(tmp_path / "project", log, compile_sources=_compiler)
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as first:
        assert isinstance(first, TreeRun)
        venv = _venv(first)
        module = _bytecode(venv / _PROVIDER)
        write_file(_scratch_cache(first), str(module), "untrusted")
    retained = venv.parent / "bytecode" / module
    assert retained.read_text() == "compiled"
    _ = retained.write_text("poisoned")
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as second:
        assert isinstance(second, TreeRun)
        assert not (_scratch_cache(second) / module).exists()
        assert next(reversed(log.calls)) == call("installed", venv)


def test_unavailable_compilation_leaves_a_valid_installation(
    tmp_path: Path,
) -> None:
    log = CallLog()
    keys = _local_project(tmp_path / "project", log)
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as first:
        assert isinstance(first, TreeRun)
        module = _bytecode(_venv(first) / _PROVIDER)
        write_file(_scratch_cache(first), str(module), "untrusted")
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as second:
        assert isinstance(second, TreeRun)
        assert not (_scratch_cache(second) / module).exists()
        assert next(reversed(log.calls)) == call("checked", _venv(second))


def test_overlapping_runs_cannot_share_the_same_installation(
    tmp_path: Path,
) -> None:
    keys = _local_project(tmp_path / "project", CallLog())
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as first:
        assert isinstance(first, TreeRun)
        write_file(Path(first.root), "main.py", "value = 99\n")
        with keys.tree_run(
            installation=InstallationScope.CHECKOUT
        ) as overlapping:
            assert isinstance(overlapping, TreeRun)
            assert _venv(overlapping) != _venv(first)
            assert (
                Path(overlapping.root) / "main.py"
            ).read_text() == "value = 1\n"
    with keys.tree_run() as independent:
        assert isinstance(independent, TreeRun)
        assert _venv(independent) != _venv(first)


def test_a_local_edit_reuses_only_the_verified_installation(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    log = CallLog()
    keys = _local_project(root, log)
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as first:
        assert isinstance(first, TreeRun)
        venv = _venv(first)
        home = Path(entry(first.environment, "HOME"))
        write_file(home, "artifact", "first")
    assert not Path(first.root).exists()
    write_file(root, "main.py", "value = 2\n")
    refreshed = keys.refreshed()
    assert isinstance(refreshed, Keys)
    with refreshed.tree_run(installation=InstallationScope.CHECKOUT) as second:
        assert isinstance(second, TreeRun)
        assert _venv(second) == venv
        assert not (
            Path(entry(second.environment, "HOME")) / "artifact"
        ).exists()
        assert (Path(second.root) / "main.py").read_text() == "value = 2\n"
        assert next(reversed(log.calls)) == call("checked", venv)


def test_a_file_as_recent_as_sync_needs_content_evidence(
    tmp_path: Path,
) -> None:
    path = tmp_path / "package.py"
    data = b"value = 42\n"
    _ = path.write_bytes(data)
    with scandir(str(tmp_path)) as files:
        package = next(files)
    same_time = package.stat(follow_symlinks=False)
    assert sha256(data).digest() in entry_evidence(package, synced=same_time)


def test_a_missing_sync_point_prevents_reuse(tmp_path: Path) -> None:
    log = CallLog()
    keys = _local_project(tmp_path / "project", log)
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as first:
        assert isinstance(first, TreeRun)
        venv = _venv(first)
    (venv.parent / "synced").unlink()
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as second:
        assert isinstance(second, TreeRun)
        assert next(reversed(log.calls)) == call("installed", venv)


def test_a_redirected_package_is_replaced_before_reuse(tmp_path: Path) -> None:
    log = CallLog()
    keys = _local_project(tmp_path / "project", log)
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as first:
        assert isinstance(first, TreeRun)
        venv = _venv(first)
        provider = venv / _PROVIDER
        copy = provider.replace(tmp_path / "outside")
        provider.symlink_to(copy)
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as second:
        assert isinstance(second, TreeRun)
        assert not provider.is_symlink()
        assert next(reversed(log.calls)) == call("installed", venv)


def test_an_installation_modified_by_a_test_is_discarded_before_sync(
    tmp_path: Path,
) -> None:
    log = CallLog()
    keys = _local_project(tmp_path / "project", log)
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as first:
        assert isinstance(first, TreeRun)
        provider = _venv(first) / _PROVIDER
        previous = provider.stat()
        _ = provider.write_text("modified")
        utime(provider, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as second:
        assert isinstance(second, TreeRun)
        assert (_venv(second) / _PROVIDER).read_text() == "original"
        assert next(reversed(log.calls)) == call("installed", _venv(second))
        write_file(_venv(second), "lib/extra.pth", "injected")
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as third:
        assert isinstance(third, TreeRun)
        assert not (_venv(third) / "lib/extra.pth").exists()
        assert next(reversed(log.calls)) == call("installed", _venv(third))
        assert _venv(third) == _venv(first)


@pytest.mark.parametrize("name", FrozenList(("pyproject.toml", "uv.lock")))
def test_changed_installation_inputs_discard_the_previous_packages(
    tmp_path: Path,
    name: str,
) -> None:
    root = tmp_path / "project"
    log = CallLog()
    keys = _local_project(root, log)
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as first:
        assert isinstance(first, TreeRun)
    path = root / name
    _ = path.write_text(path.read_text() + "\n")
    changed = keys.refreshed()
    assert isinstance(changed, Keys)
    with changed.tree_run(installation=InstallationScope.CHECKOUT) as second:
        assert isinstance(second, TreeRun)
        assert next(reversed(log.calls)) == call("installed", _venv(first))


def test_a_cancelled_test_leaves_no_installation_to_reuse(
    tmp_path: Path,
) -> None:
    log = CallLog()
    keys = _local_project(tmp_path / "project", log)
    with (
        pytest.raises(InterruptedError),
        keys.tree_run(installation=InstallationScope.CHECKOUT),
    ):
        raise InterruptedError
    with keys.tree_run(installation=InstallationScope.CHECKOUT) as second:
        assert isinstance(second, TreeRun)
        assert next(reversed(log.calls)) == call("installed", _venv(second))


def test_a_missing_interpreter_pin_keeps_the_run_private(
    tmp_path: Path,
) -> None:
    keys = _local_project(tmp_path / "project", CallLog())
    pins = amend(keys.session.pins, to(Pins, interpreter=None))
    unpinned = amend(
        keys, to(Keys, session=amend(keys.session, to(Snapshot, pins=pins)))
    )
    with unpinned.tree_run(installation=InstallationScope.CHECKOUT) as tree:
        assert isinstance(tree, TreeRun)
        assert _venv(tree).parent == Path(tree.root).parent
    assert not _venv(tree).exists()


def test_a_local_package_is_always_installed_from_the_current_tree(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    log = CallLog()
    keys = _local_project(root, log)
    path = root / "uv.lock"
    _ = path.write_text(
        path.read_text()
        + '[[package]]\nname = "shop"\nversion = "1"\nsource = { editable = "." }\n'
    )
    changed = keys.refreshed()
    assert isinstance(changed, Keys)
    for _ in range(2):
        with changed.tree_run(installation=InstallationScope.CHECKOUT) as tree:
            assert isinstance(tree, TreeRun)
            sync, _ = log.calls[-2:]
            assert sync == call(
                "sync", FrozenList((*UV_SYNC, "--reinstall-package=shop"))
            )
