from pathlib import Path, PurePosixPath

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
from std.result import Err, raised

from librarian.core.indexers import BuildSources
from librarian.shell.infrastructure.index.runtime import (
    CommandProjection,
    Controls,
    NodeRuntime,
    Packages,
)
from librarian.shell.infrastructure.shared.processes import Process
from tests import projections


def _project(
    runtime: NodeRuntime,
    *,
    taken: BuildSources,
) -> CommandProjection | None:
    match projections.prepared(runtime, taken=taken):
        case None:
            return None
        case group:
            first, *_ = group.commands.values()
            return first


def _controls(
    *,
    config: bytes = b"config",
    packages: bytes = b"packages",
) -> Controls:
    return Controls(
        files=FrozenOrderedDict((
            (PurePosixPath("pyrightconfig.json"), config),
            (PurePosixPath("environment.json"), packages),
        )),
        link=PurePosixPath("checkout"),
    )


def test_the_projected_process_sees_only_supplied_files_and_configuration(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)
    view = _project(runtime, taken=projections.sources(runtime.root))
    assert view is not None
    staging = tmp_path / "staging"
    staging.mkdir()
    settings = _controls()
    [process] = view.processes(
        FrozenList(("index",)), staging=staging, configuration=settings
    )
    assert (staging / "project/pkg/app.py").read_bytes() == b"visible"
    assert (staging / "project/pkg/provider.json").read_bytes() == b"partial"
    assert (staging / "project/empty").is_dir()
    assert not (staging / "project/app.ts").exists()
    assert (staging / "controls/pyrightconfig.json").read_bytes() == b"config"
    assert (staging / "controls/environment.json").read_bytes() == b"packages"
    assert (staging / "controls/checkout").readlink() == runtime.root
    assert process.environment == runtime.environment
    mounted = process.arguments.index(str(runtime.root))
    assert process.arguments[mounted - 2 : mounted] == (
        "--ro-bind",
        str(staging / "project"),
    )
    assert process.arguments.count("--bind") == 1


def test_a_projected_command_refuses_an_existing_or_redirected_view(
    tmp_path: Path,
) -> None:
    group = projections.both(tmp_path)
    first, second = group.commands.values()
    args = FrozenList(("index",))
    staging = tmp_path / "staging"
    staging.mkdir()
    controls = _controls()
    _ = next(first.processes(args, staging=staging, configuration=controls))
    with pytest.raises(FileExistsError):
        _ = next(
            second.processes(args, staging=staging, configuration=controls)
        )
    original = staging / "project"
    assert not (original / "app.ts").exists()
    saved = original.rename(tmp_path / "saved")
    original.symlink_to(saved, target_is_directory=True)
    with pytest.raises(FileExistsError):
        _ = next(
            second.processes(args, staging=staging, configuration=controls)
        )
    assert not (saved / "app.ts").exists()


def test_a_runtime_probe_precedes_indexing_in_the_same_view(
    tmp_path: Path,
) -> None:
    base = projections.fixture_runtime(tmp_path)
    probe = FrozenList((str(base.node), "--version"))
    runtime = amend(base, to(NodeRuntime, probe=probe))
    assert raised(runtime.fingerprint()) != raised(base.fingerprint())
    view = _project(runtime, taken=projections.sources(runtime.root))
    assert view is not None
    staging = tmp_path / "staging"
    staging.mkdir()
    settings = _controls()
    check, index = view.processes(
        FrozenList(("index",)), staging=staging, configuration=settings
    )
    assert check.arguments[-2:] == FrozenList(probe)
    assert check.arguments[:-2] == index.arguments[:-3]
    assert amend(check, to(Process, arguments=index.arguments)) == index


def test_changing_the_interpreter_link_invalidates_the_runtime(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)
    entry = tmp_path / "venv/bin/tool"
    entry.parent.mkdir(parents=True)
    entry.symlink_to(runtime.node)
    link = PurePosixPath(entry)
    aliases = FrozenOrderedDict(((link, PurePosixPath(runtime.node)),))
    linked = amend(runtime, to(NodeRuntime, aliases=aliases))
    marker = raised(linked.fingerprint())
    assert marker != raised(runtime.fingerprint())
    entry.unlink()
    entry.symlink_to(runtime.program)
    assert isinstance(linked.fingerprint(), Err)


def test_a_runtime_change_invalidates_a_projected_process(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)
    group = projections.prepared(
        runtime, taken=projections.sources(runtime.root)
    )
    assert group is not None
    assert group.intact()
    _ = runtime.node.write_bytes(b"changed")
    assert not group.intact()


def test_auxiliary_files_and_empty_import_roots_change_the_context(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)
    taken = projections.sources(runtime.root)
    initial = projections.prepared(runtime, taken=taken)
    assert initial is not None
    assert (
        initial.inputs.captured.settings.get("pkg/provider.json") == b"partial"
    )
    _ = (runtime.root / "pkg/provider.json").write_bytes(b"")
    assert not initial.intact()
    changed = projections.prepared(runtime, taken=taken)
    assert changed is not None
    assert changed.inputs.captured.settings != initial.inputs.captured.settings
    (runtime.root / "empty").rmdir()
    assert not changed.intact()
    removed = _project(runtime, taken=taken)
    assert removed is not None
    controls = _controls()
    args = FrozenList(("index",))
    before, *_ = changed.commands.values()
    assert removed.digest(args, configuration=controls) != before.digest(
        args, configuration=controls
    )


def test_the_index_cannot_claim_files_outside_the_tracked_project(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)
    taken = projections.sources(runtime.root)
    extra = runtime.root / "unexpected.json"
    extra.touch()
    assert _project(runtime, taken=taken) is None
    extra.unlink()
    assert _project(runtime, taken=taken) is not None
    (runtime.root / "pkg/provider.json").unlink()
    assert _project(runtime, taken=taken) is None


def test_the_invocation_covers_the_actual_arguments_and_generated_inputs(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)
    view = _project(runtime, taken=projections.sources(runtime.root))
    assert view is not None
    args = FrozenList(("index", "--target-only"))
    controls = _controls()
    original = view.digest(args, configuration=controls)
    edited = _controls(config=b"edited")
    upgraded = _controls(packages=b"upgraded")
    assert original != view.digest(
        FrozenList(("index",)), configuration=controls
    )
    assert original != view.digest(args, configuration=edited)
    assert original != view.digest(args, configuration=upgraded)


def test_unlisted_providers_and_script_links_prevent_a_projection(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)
    taken = projections.sources(runtime.root)
    initial = projections.prepared(runtime, taken=taken)
    assert initial is not None
    provider = runtime.root / "pkg/app.pyi"
    provider.touch()
    assert not initial.intact()
    assert _project(runtime, taken=taken) is None
    provider.unlink()
    assert initial.intact()
    script = runtime.root / "app.ts"
    script.unlink()
    script.symlink_to(runtime.root / "pkg/app.py")
    assert not initial.intact()
    assert _project(runtime, taken=taken) is None


def test_new_providers_empty_directories_and_links_cannot_escape_the_proof(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)
    marker = raised(runtime.fingerprint())
    package = runtime.program.parent
    earlier = package / "first"
    earlier.mkdir()
    assert raised(runtime.fingerprint()) != marker
    before = raised(runtime.fingerprint())
    _ = (earlier / "module.pyi").write_text("def read() -> str: ...")
    assert raised(runtime.fingerprint()) != before
    tool = raised(runtime.fingerprint())
    _ = runtime.program.write_bytes(b"modified")
    assert raised(runtime.fingerprint()) != tool
    (package / "outside").symlink_to(runtime.node)
    assert isinstance(runtime.fingerprint(), Err)


def test_the_second_command_sees_scripts_and_settings_but_no_python(
    tmp_path: Path,
) -> None:
    group = projections.both(tmp_path)
    first, second = group.commands.values()
    config = Controls(
        files=FrozenOrderedDict((
            (PurePosixPath("tsconfig.json"), b"settings"),
        ))
    )
    staging = tmp_path / "scripts"
    staging.mkdir()
    arguments = FrozenList(("index",))
    [process] = second.processes(
        arguments, staging=staging, configuration=config
    )
    assert (staging / "project/app.ts").read_bytes() == b"hidden"
    assert (staging / "project/uv.lock").read_bytes() == b"lock"
    assert (staging / "project/pkg/provider.json").read_bytes() == b"partial"
    assert not (staging / "project/pkg/app.py").exists()
    assert (staging / "project/empty").is_dir()
    assert (staging / "controls/tsconfig.json").read_bytes() == b"settings"
    assert not (staging / "controls/checkout").is_symlink()
    assert process.arguments.count("--bind") == 1
    assert first.digest(arguments, configuration=config) != second.digest(
        arguments, configuration=config
    )


def test_publication_checks_both_source_sets(tmp_path: Path) -> None:
    both = projections.both(tmp_path)
    assert both.intact()
    _ = (both.root / "pkg/app.py").write_bytes(b"edited")
    assert not both.intact()


def test_runtime_bytes_are_read_again_even_when_paths_and_stamps_match(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)

    def first(_source: Path, _stamp: str) -> bytes:
        return b"first"

    def later(_source: Path, _stamp: str) -> bytes:
        return b"other"

    before = raised(runtime.fingerprint(read=first))
    assert raised(runtime.fingerprint(read=later)) != before


def _script_tool(tmp_path: Path) -> NodeRuntime:
    runtime = projections.fixture_runtime(tmp_path)
    modules = tmp_path / "node_modules"
    package = modules / "package"
    package.mkdir(parents=True)
    program = package / "main.js"
    _ = program.write_text("entry")
    entry = modules / ".bin" / "tool"
    entry.parent.mkdir()
    entry.symlink_to(program)
    source = package / "tool.js"
    _ = source.write_text("tool")
    installed = Packages.installed(entry)
    return amend(
        runtime,
        to(
            NodeRuntime,
            program=program,
            directories=installed.directories,
            modules=installed,
            marker=None,
        ),
    )


def test_script_packages_bind_their_members_and_sources(
    tmp_path: Path,
) -> None:
    script = _script_tool(tmp_path)
    installed = script.modules
    assert installed is not None
    entry = installed.entry
    modules = entry.parent.parent
    package = installed.program.parent
    source = package / "tool.js"
    first = raised(script.fingerprint())
    _ = source.write_text("other")
    assert raised(script.fingerprint()) != first
    earlier = modules / "added"
    earlier.mkdir()
    assert isinstance(script.fingerprint(), Err)
    earlier.rmdir()
    assert installed.intact()


def test_a_script_package_cannot_be_replaced_by_a_link_to_a_directory(
    tmp_path: Path,
) -> None:
    package = tmp_path / "node_modules" / "other"
    package.mkdir(parents=True)
    script = _script_tool(tmp_path)
    installed = script.modules
    assert installed is not None
    assert package in installed.directories
    moved = package.rename(tmp_path / "replacement")
    package.symlink_to(moved, target_is_directory=True)
    assert isinstance(script.fingerprint(), Err)
    package.unlink()
    _ = moved.rename(package)
    assert installed.intact()


def test_script_package_links_and_redirected_entry_points_prevent_reuse(
    tmp_path: Path,
) -> None:
    script = _script_tool(tmp_path)
    installed = script.modules
    assert installed is not None
    entry = installed.entry
    package = installed.program.parent
    source = package / "tool.js"
    link = package / "link"
    link.symlink_to(source)
    assert isinstance(script.fingerprint(), Err)
    link.unlink()
    link.hardlink_to(source)
    assert isinstance(script.fingerprint(), Err)
    link.unlink()
    entry.unlink()
    entry.symlink_to(source)
    assert isinstance(script.fingerprint(), Err)


def test_a_python_only_projection_keeps_all_other_inputs(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)
    mixed = projections.sources(runtime.root)
    (runtime.root / "app.ts").unlink()
    python = amend(
        mixed,
        to(
            BuildSources,
            tracked=FrozenOrderedSet(
                path for path in mixed.tracked if path != "app.ts"
            ),
            sources=FrozenOrderedDict((("pkg/app.py", b"visible"),)),
        ),
    )
    projection = projections.prepared(runtime, taken=python)
    assert projection is not None
    [command] = projection.commands.values()
    assert command.sources == FrozenOrderedSet(("pkg/app.py",))
    assert (
        projection.inputs.captured.settings.get("pkg/provider.json")
        == b"partial"
    )
    assert projection.intact()
    (runtime.root / "app.ts").touch()
    assert not projection.intact()
    assert projections.prepared(runtime, taken=python) is None
