from pathlib import Path, PurePosixPath

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.indexers import BuildSources, detected
from librarian.shell.infrastructure.index.runtime import (
    NodeRuntime,
    ProjectedIndex,
    project_inputs,
)


def fixture_runtime(folder: Path) -> NodeRuntime:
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


def sources(root: Path) -> BuildSources:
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


def prepared(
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


def both(tmp_path: Path) -> ProjectedIndex:
    runtime = fixture_runtime(tmp_path)
    group = prepared(runtime, taken=sources(runtime.root))
    assert group is not None
    return group
