from dataclasses import replace
from pathlib import Path, PurePosixPath

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.result import Err, raised

from librarian.core.indexers import (
    NO_ENVIRONMENT,
    BuildSources,
    detected,
)
from librarian.core.resync import IndexPolicy
from librarian.shell.infrastructure.index.commands import ProcessIndexer
from librarian.shell.infrastructure.index.runtime import (
    CommandProjection,
    Controls,
    NodeRuntime,
    Packages,
    ProjectedIndex,
    project_inputs,
)


def _runtime(folder: Path) -> NodeRuntime:
    node = folder / "node"
    _ = node.write_bytes(b"program")
    package = folder / "tool"
    package.mkdir()
    program = package / "index.js"
    _ = program.write_bytes(b"original")
    marker = folder / "sync"
    marker.touch()
    checkout = folder / "project"
    checkout.mkdir()
    return NodeRuntime(
        node=node,
        program=program,
        root=checkout,
        workdir=folder / "settings",
        files=FrozenOrderedDict(((PurePosixPath(node), node),)),
        directories=FrozenList((package,)),
        marker=marker,
        environment=FrozenOrderedDict[str, str]((("HOME", "/scratch/home"),)),
    )


def _checkout(root: Path) -> BuildSources:
    (root / "pkg").mkdir()
    (root / "empty").mkdir()
    _ = (root / "pkg/provider.json").write_bytes(b"partial")
    sources = FrozenOrderedDict[str, bytes]((
        ("pkg/app.py", b"visible"),
        ("app.ts", b"hidden"),
    ))
    settings = FrozenOrderedDict[str, bytes]((("uv.lock", b"lock"),))
    for name, data in (sources | settings).items():
        _ = (root / name).write_bytes(data)
    return BuildSources(
        commit="project",
        sources=sources,
        settings=settings,
        tracked=FrozenOrderedSet((*sources, *settings, "pkg/provider.json")),
    )


def _projections(
    runtime: NodeRuntime,
    *,
    taken: BuildSources,
) -> ProjectedIndex | None:
    plan = detected(
        FrozenList((*taken.sources, *taken.settings)), project="sample"
    )
    inputs = project_inputs(runtime.root, plan=plan, taken=taken)
    runtimes = ((command, runtime) for command in plan.commands)
    return (
        ProjectedIndex.prepare(inputs, runtimes=runtimes)
        if inputs is not None
        else None
    )


def _project(
    runtime: NodeRuntime,
    *,
    taken: BuildSources,
) -> CommandProjection | None:
    match _projections(runtime, taken=taken):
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
    runtime = _runtime(tmp_path)
    view = _project(runtime, taken=_checkout(runtime.root))
    assert view is not None
    staging = tmp_path / "staging"
    staging.mkdir()
    settings = _controls()
    process = view.process(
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


def test_a_runtime_change_invalidates_a_projected_process(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    group = _projections(runtime, taken=_checkout(runtime.root))
    assert group is not None
    assert group.intact()
    _ = runtime.node.write_bytes(b"changed")
    assert not group.intact()


def test_auxiliary_files_and_empty_import_roots_change_the_context(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    taken = _checkout(runtime.root)
    initial = _projections(runtime, taken=taken)
    assert initial is not None
    assert (
        initial.inputs.captured.settings.get("pkg/provider.json") == b"partial"
    )
    _ = (runtime.root / "pkg/provider.json").write_bytes(b"")
    assert not initial.intact()
    changed = _projections(runtime, taken=taken)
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
    runtime = _runtime(tmp_path)
    taken = _checkout(runtime.root)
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
    runtime = _runtime(tmp_path)
    view = _project(runtime, taken=_checkout(runtime.root))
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
    runtime = _runtime(tmp_path)
    taken = _checkout(runtime.root)
    initial = _projections(runtime, taken=taken)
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
    runtime = _runtime(tmp_path)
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


def _both(tmp_path: Path) -> ProjectedIndex:
    runtime = _runtime(tmp_path)
    group = _projections(runtime, taken=_checkout(runtime.root))
    assert group is not None
    return group


def test_the_second_command_sees_scripts_and_settings_but_no_python(
    tmp_path: Path,
) -> None:
    group = _both(tmp_path)
    first, second = group.commands.values()
    config = Controls(
        files=FrozenOrderedDict((
            (PurePosixPath("tsconfig.json"), b"settings"),
        ))
    )
    staging = tmp_path / "scripts"
    staging.mkdir()
    arguments = FrozenList(("index",))
    process = second.process(arguments, staging=staging, configuration=config)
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
    both = _both(tmp_path)
    assert both.intact()
    _ = (both.root / "pkg/app.py").write_bytes(b"edited")
    assert not both.intact()


def test_an_incomplete_project_cannot_inherit_a_previous_runtime_proof(
    tmp_path: Path,
) -> None:
    previously = _both(tmp_path)
    taken = previously.inputs.captured
    names = FrozenList((*taken.sources, *taken.settings))
    plan = detected(names, project="sample")
    indexer = ProcessIndexer.beside(
        tmp_path / "graph.db",
        installs=tmp_path / "tools",
        venv=tmp_path / "venv",
    )
    reused = replace(indexer, policy=IndexPolicy.LOCAL, projection=previously)
    (previously.root / "extra.json").touch()
    current = reused.scoped(
        previously.root, plan=plan, taken=taken, environment=NO_ENVIRONMENT
    )
    assert current.projection is None
    assert not FrozenList(
        current.projected_inputs(plan, environment=NO_ENVIRONMENT)
    )


def test_runtime_bytes_are_read_again_even_when_paths_and_stamps_match(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)

    def first(_source: Path, _stamp: str) -> bytes:
        return b"first"

    def later(_source: Path, _stamp: str) -> bytes:
        return b"other"

    before = raised(runtime.fingerprint(read=first))
    assert raised(runtime.fingerprint(read=later)) != before


def _script_tool(tmp_path: Path) -> NodeRuntime:
    runtime = _runtime(tmp_path)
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
    return replace(
        runtime,
        program=program,
        directories=installed.directories,
        modules=installed,
        marker=None,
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
    runtime = _runtime(tmp_path)
    mixed = _checkout(runtime.root)
    (runtime.root / "app.ts").unlink()
    python = replace(
        mixed,
        tracked=FrozenOrderedSet(
            path for path in mixed.tracked if path != "app.ts"
        ),
        sources=FrozenOrderedDict((("pkg/app.py", b"visible"),)),
    )
    projection = _projections(runtime, taken=python)
    assert projection is not None
    (command,) = projection.commands.values()
    assert command.sources == FrozenOrderedSet(("pkg/app.py",))
    assert (
        projection.inputs.captured.settings.get("pkg/provider.json")
        == b"partial"
    )
    assert projection.intact()
    (runtime.root / "app.ts").touch()
    assert not projection.intact()
    assert _projections(runtime, taken=python) is None
