from functools import partial
from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
lazy from std.collections import OrderedMapping

from librarian.core.digests import Digest, content_digest
from librarian.core.incremental import IndexPublication
from librarian.core.index_parts import CommandProofs
from librarian.core.indexers import BuildSources, IndexPlan, detected
from librarian.core.scip import IndexMeta
from librarian.shell.infrastructure.index.runtime import (
    Controls,
    ProjectedIndex,
    claim_inputs,
)
from tests import projections
from tests.calls import CallLog, call
from tests.index_products import GENERATION, PYTHON, SCRIPT, product_of
from tests.scip_fixtures import doc, index
from tests.support import repo_path
lazy from librarian.shell.infrastructure.index.runtime import NodeRuntime


def _section(data: bytes, start: int, stop: int) -> bytes:
    return data[start:stop]


def _project(root: Path) -> BuildSources:
    initial = projections.sources(root)
    manifest = FrozenOrderedDict[str, bytes](("Cargo.toml", b"workspace"))
    sources = (
        initial.sources
        | manifest
        | FrozenOrderedDict(("main.rs", b"fn main() {}"))
    )
    for name, data in sources.items():
        _ = (root / name).write_bytes(data)
    return amend(
        initial,
        to(
            BuildSources,
            sources=sources,
            settings=initial.settings | manifest,
            tracked=initial.tracked | FrozenOrderedSet.of(sources),
        ),
    )


def _view(runtime: NodeRuntime, taken: BuildSources) -> ProjectedIndex:
    plan = detected(FrozenList.of(taken.tracked), project="mixed")
    inputs = claim_inputs(runtime.root, taken=taken, plan=plan)
    assert inputs is not None
    available = ((command, runtime) for command in inputs.selection)
    view = ProjectedIndex.prepare(inputs, runtimes=available)
    assert view is not None
    return view


def _proofs(view: ProjectedIndex) -> OrderedMapping[str, Digest]:
    controls = Controls(files=FrozenOrderedDict())
    return FrozenOrderedDict.of_pairs(
        (command, projection.complete_digest(invocation))
        for command, projection in view.commands.items()
        for invocation in (
            projection.digest(FrozenList(command), configuration=controls),
        )
    )


def _product(
    view: ProjectedIndex,
    *,
    python: bytes = PYTHON,
) -> IndexPublication:
    commands = detected(
        FrozenList.of(view.inputs.captured.tracked), project="mixed"
    ).commands
    return product_of(commands, python=python)


def _published(view: ProjectedIndex) -> CommandProofs:
    proofs = CommandProofs.published(
        GENERATION,
        product=_product(view),
        selection=view.inputs.selection,
        inputs=_proofs(view),
    )
    assert proofs is not None
    return proofs


def test_rust_edits_keep_only_the_two_isolated_index_commands(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)
    taken = _project(runtime.root)
    first = _view(runtime, taken)
    product = _product(first)
    proofs = _published(first)
    rust = b"pub fn main() {}"
    _ = (runtime.root / "main.rs").write_bytes(rust)
    edited = amend(
        taken,
        to(
            BuildSources,
            sources=taken.sources | FrozenOrderedDict(("main.rs", rust)),
        ),
    )
    current = _proofs(_view(runtime, edited))
    assert current == _proofs(first)
    reads = CallLog()

    def read(start: int, stop: int) -> bytes:
        reads.add("read", start, stop)
        return product.data[start:stop]

    kept = FrozenOrderedDict.of_pairs(
        proofs.matching(GENERATION, read=read, inputs=current)
    )
    assert reads.calls == (
        call("read", 0, len(PYTHON)),
        call("read", len(PYTHON), len(PYTHON) + len(SCRIPT)),
    )
    assert FrozenList.of(kept.values()) == (PYTHON, SCRIPT)


def test_command_proofs_bind_the_generation_command_and_output(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)
    view = _view(runtime, _project(runtime.root))
    product = _product(view)
    current = _proofs(view)
    proofs = CommandProofs.published(
        GENERATION,
        product=product,
        selection=view.inputs.selection,
        inputs=current,
    )
    assert proofs is not None
    other = content_digest(b"other")
    reads = CallLog()
    replaced = b"x" + product.data[1:]

    def read(start: int, stop: int) -> bytes:
        reads.add("read", start, stop)
        return replaced[start:stop]

    assert not FrozenList.of(proofs.matching(other, read=read, inputs=current))
    (python, one), (typescript, two) = current.items()
    swapped = FrozenOrderedDict((python, two), (typescript, one))
    assert not FrozenList.of(
        proofs.matching(GENERATION, read=read, inputs=swapped)
    )
    assert not reads.calls
    found = proofs.matching(GENERATION, read=read, inputs=current)
    assert FrozenList.of(data for _, data in found) == (SCRIPT,)

    def unreadable(_start: int, _stop: int) -> None:
        return None

    assert not FrozenList.of(
        proofs.matching(GENERATION, read=unreadable, inputs=current)
    )


def test_script_edit_invalidates_its_analyzer_and_common_inputs_invalidate_both(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)
    taken = _project(runtime.root)
    view = _view(runtime, taken)
    original = _proofs(view)
    python, typescript = original
    _ = (runtime.root / "app.ts").write_bytes(b"changed")
    edited = amend(
        taken,
        to(
            BuildSources,
            sources=taken.sources | FrozenOrderedDict(("app.ts", b"changed")),
        ),
    )
    current = _proofs(_view(runtime, edited))
    assert original.get(python) == current.get(python)
    assert original.get(typescript) != current.get(typescript)
    _ = (runtime.root / "pkg/provider.json").write_bytes(b"provider")
    shared = _proofs(_view(runtime, edited))
    assert all(current.get(key) != digest for key, digest in shared.items())
    _ = runtime.program.write_bytes(b"new runtime")
    changed = _proofs(_view(runtime, edited))
    assert all(shared.get(key) != digest for key, digest in changed.items())


def test_missing_duplicate_and_unexpected_documents_cannot_supply_a_command(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)
    view = _view(runtime, _project(runtime.root))
    inputs = _proofs(view)
    for data in (b"\xff", index(), PYTHON + PYTHON, index(doc("other.py"))):
        product = _product(view, python=data)
        proofs = CommandProofs.published(
            GENERATION,
            product=product,
            selection=view.inputs.selection,
            inputs=inputs,
        )
        assert proofs is not None
        found = proofs.matching(
            GENERATION, read=partial(_section, product.data), inputs=inputs
        )
        assert FrozenList.of(kept for _, kept in found) == (SCRIPT,)
    diagnosed = amend(
        product.meta,
        to(IndexMeta, syntax_errors=FrozenList(repo_path("app.ts"))),
    )
    invalid = amend(product, to(IndexPublication, meta=diagnosed))
    assert (
        CommandProofs.published(
            GENERATION,
            product=invalid,
            selection=view.inputs.selection,
            inputs=inputs,
        )
        is None
    )


def test_mixed_projection_requires_consistent_manifests_and_a_known_plan(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)
    root = runtime.root
    taken = _project(root)
    plan = detected(FrozenList.of(taken.tracked), project="mixed")
    view = _view(runtime, taken)
    assert view.inputs.captured.settings.get("Cargo.toml") == b"workspace"
    conflict = FrozenOrderedDict[str, bytes](("Cargo.toml", b"conflict"))
    for broken in (
        amend(taken, to(BuildSources, settings=taken.settings | conflict)),
        amend(taken, to(BuildSources, sources=taken.sources | conflict)),
    ):
        assert claim_inputs(root, plan=plan, taken=broken) is None
    reversed_commands = FrozenList.of(reversed(plan.commands))
    given = amend(plan, to(IndexPlan, commands=reversed_commands))
    assert claim_inputs(root, plan=given, taken=taken) is None
    (root / "unknown.py").touch()
    assert claim_inputs(root, plan=plan, taken=taken) is None


def test_compilation_can_only_add_an_untracked_cargo_output_directory(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)
    root = runtime.root
    inputs = _view(runtime, _project(root)).inputs
    target = root / "target"
    target.mkdir()
    generated = target / "build.rs"
    generated.touch()
    assert inputs.after_cargo(root)
    assert not inputs.intact(root)
    (root / "extra.rs").touch()
    assert not inputs.after_cargo(root)


def test_compilation_cannot_substitute_a_link_for_output_or_input(
    tmp_path: Path,
) -> None:
    runtime = projections.fixture_runtime(tmp_path)
    root = runtime.root
    inputs = _view(runtime, _project(root)).inputs
    target = root / "target"
    target.symlink_to(root / "pkg", target_is_directory=True)
    assert not inputs.after_cargo(root)
    target.unlink()
    source = root / "main.rs"
    _ = source.rename(target)
    source.symlink_to(target)
    assert not inputs.after_cargo(root)
