from pathlib import Path, PurePosixPath

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.result import Err, raised

from librarian.core.indexers import BuildSources, detected
from librarian.shell.infrastructure.index.python import (
    PythonControls,
    PythonProjection,
    PythonRuntime,
    python_libraries,
)


def _runtime(folder: Path) -> PythonRuntime:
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
    return PythonRuntime(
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


def _project(
    runtime: PythonRuntime,
    *,
    taken: BuildSources,
) -> PythonProjection | None:
    plan = detected(
        FrozenList((*taken.sources, *taken.settings)), project="sample"
    )
    return PythonProjection.prepare(runtime, plan=plan, taken=taken)


def test_the_projected_process_sees_only_supplied_files_and_configuration(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    view = _project(runtime, taken=_checkout(runtime.root))
    assert view is not None
    staging = tmp_path / "staging"
    staging.mkdir()
    settings = PythonControls(config=b"config", packages=b"packages")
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
    view = _project(runtime, taken=_checkout(runtime.root))
    assert view is not None
    assert view.intact()
    _ = runtime.node.write_bytes(b"changed")
    assert not view.intact()


def test_auxiliary_files_and_empty_import_roots_change_the_context(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    taken = _checkout(runtime.root)
    initial = _project(runtime, taken=taken)
    assert initial is not None
    assert (
        initial.inputs.captured.settings.get("pkg/provider.json") == b"partial"
    )
    _ = (runtime.root / "pkg/provider.json").write_bytes(b"")
    assert not initial.intact()
    changed = _project(runtime, taken=taken)
    assert changed is not None
    assert changed.inputs.captured.settings != initial.inputs.captured.settings
    (runtime.root / "empty").rmdir()
    assert not changed.intact()
    removed = _project(runtime, taken=taken)
    assert removed is not None
    controls = PythonControls(config=b"config", packages=b"packages")
    args = FrozenList(("index",))
    assert removed.digest(args, configuration=controls) != changed.digest(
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
    controls = PythonControls(config=b"config", packages=b"packages")
    original = view.digest(args, configuration=controls)
    edited = PythonControls(config=b"edited", packages=b"packages")
    upgraded = PythonControls(config=b"config", packages=b"upgraded")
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
    initial = _project(runtime, taken=taken)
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


def test_a_missing_archive_and_checkout_local_search_roots_are_required(
    tmp_path: Path,
) -> None:
    venv = tmp_path / "venv"
    root = tmp_path / "project"
    python = tmp_path / "bin/python3.15"
    library = tmp_path / "lib/python3.15"
    archive = library.with_name("python315.zip")
    library.mkdir(parents=True)
    packages = venv / "lib/python3.15/site-packages"
    paths = FrozenList((
        archive,
        library,
        library / "lib-dynload",
        packages,
        root / "src",
    ))
    assert (
        python_libraries(paths, root=root, venv=venv, python=python) is not None
    )
    extra = FrozenList((*paths, tmp_path / "host"))
    assert python_libraries(extra, root=root, venv=venv, python=python) is None
    archive.touch()
    assert python_libraries(paths, root=root, venv=venv, python=python) is None
