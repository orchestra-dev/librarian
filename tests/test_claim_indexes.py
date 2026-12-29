from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
lazy from std.collections import OrderedMapping

from librarian.core.digests import Digest, content_digest
from librarian.core.incremental import IndexPublication
from librarian.core.index_parts import CommandProofs
from librarian.core.indexers import BuildSources, detected
from librarian.core.scip import (
    IndexContext,
    IndexMeta,
    IndexOutput,
    IndexRevision,
    Snapshot,
)
from librarian.shell.infrastructure.index.proofs import (
    PROOF_SUFFIX,
    CommandStore,
)
from librarian.shell.infrastructure.index.runtime import (
    Controls,
    ProjectedIndex,
    claim_inputs,
)
from tests import projections
from tests.calls import CallLog, call
from tests.scip_fixtures import doc, index
from tests.support import repo_path
lazy from librarian.shell.infrastructure.index.runtime import NodeRuntime

GENERATION: Final = content_digest(b"one analysis")
PYTHON: Final = index(doc("pkg/app.py"))
SCRIPT: Final = index(doc("app.ts"))
RUST: Final = index(doc("main.rs"))


def _section(data: bytes, start: int, stop: int) -> bytes:
    return data[start:stop]


def _project(root: Path) -> BuildSources:
    initial = projections.sources(root)
    manifest = FrozenOrderedDict[str, bytes]((("Cargo.toml", b"workspace"),))
    sources = (
        initial.sources
        | manifest
        | FrozenOrderedDict((("main.rs", b"fn main() {}"),))
    )
    for name, data in sources.items():
        _ = (root / name).write_bytes(data)
    return replace(
        initial,
        sources=sources,
        settings=initial.settings | manifest,
        tracked=initial.tracked | FrozenOrderedSet(sources),
    )


def _view(runtime: NodeRuntime, taken: BuildSources) -> ProjectedIndex:
    plan = detected(FrozenList(taken.tracked), project="mixed")
    inputs = claim_inputs(runtime.root, taken=taken, plan=plan)
    assert inputs is not None
    available = ((command, runtime) for command in inputs.selection)
    view = ProjectedIndex.prepare(inputs, runtimes=available)
    assert view is not None
    return view


def _proofs(view: ProjectedIndex) -> OrderedMapping[str, Digest]:
    controls = Controls(files=FrozenOrderedDict())
    return FrozenOrderedDict(
        (command, projection.complete_digest(invocation))
        for command, projection in view.commands.items()
        for invocation in (
            projection.digest(FrozenList((command,)), configuration=controls),
        )
    )


def _product(
    view: ProjectedIndex,
    *,
    python: bytes = PYTHON,
) -> IndexPublication:
    commands = detected(
        FrozenList(view.inputs.captured.tracked), project="mixed"
    ).commands
    parts = (python, SCRIPT, RUST)
    revision = IndexRevision(
        context=IndexContext(
            digest=GENERATION,
            parser=content_digest(b"parser"),
            scripts=FrozenList(),
            isolated=FrozenOrderedSet(),
        ),
        sources=FrozenOrderedDict(),
        settings=FrozenOrderedDict(),
        python=FrozenOrderedDict(),
        outputs=FrozenList(
            IndexOutput(size=len(data), complete=None) for data in parts
        ),
    )
    meta = IndexMeta[Snapshot](
        commit="first", files=FrozenList(), commands=commands, revision=revision
    )
    return IndexPublication(
        data=b"".join(parts),
        meta=meta,
        decoded=FrozenList(),
        working=FrozenOrderedDict(),
    )


def _store(directory: Path) -> CommandStore:
    store = CommandStore.at(directory)
    assert store is not None
    return store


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
    _store(tmp_path).save(_published(first))
    rust = b"pub fn main() {}"
    _ = (runtime.root / "main.rs").write_bytes(rust)
    edited = replace(
        taken, sources=taken.sources | FrozenOrderedDict((("main.rs", rust),))
    )
    current = _proofs(_view(runtime, edited))
    assert current == _proofs(first)
    reads = CallLog()

    def read(start: int, stop: int) -> bytes:
        reads.add("read", start, stop)
        return product.data[start:stop]

    reopened = _store(tmp_path).load(GENERATION)
    assert reopened is not None
    kept = FrozenOrderedDict(
        reopened.matching(GENERATION, read=read, inputs=current)
    )
    assert reads.calls == (
        call("read", 0, len(PYTHON)),
        call("read", len(PYTHON), len(PYTHON) + len(SCRIPT)),
    )
    assert FrozenList(kept.values()) == (PYTHON, SCRIPT)


def _local_proofs(tmp_path: Path) -> CommandProofs:
    runtime = projections.fixture_runtime(tmp_path)
    view = _view(runtime, _project(runtime.root))
    return _published(view)


def test_saved_commands_require_the_same_worktree_generation_and_implementation(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    assert store.load(GENERATION) is None
    proofs = _local_proofs(tmp_path)
    store.save(proofs)
    original = tmp_path / f"{GENERATION}{PROOF_SUFFIX}"
    data = original.read_bytes()
    other = content_digest(b"a different analysis")
    _ = (tmp_path / f"{other}{PROOF_SUFFIX}").write_bytes(data)
    assert store.load(other) is None
    checkout = tmp_path / "other"
    checkout.mkdir()
    _ = (checkout / original.name).write_bytes(data)
    assert _store(checkout).load(GENERATION) is None
    changed = replace(store, implementation=other)
    assert changed.load(GENERATION) is None
    changed.save(proofs)
    assert store.load(GENERATION) == proofs


def test_damaged_or_missing_command_evidence_requires_fresh_work(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    proofs = _local_proofs(tmp_path)
    path = tmp_path / f"{GENERATION}{PROOF_SUFFIX}"
    path.mkdir()
    store.save(proofs)
    assert store.load(GENERATION) is None
    path.rmdir()
    store.save(proofs)
    data = path.read_bytes()
    key = next(iter(proofs.regions))
    altered = data.replace(key.encode(), content_digest(b"edit").encode())
    assert altered != data
    _ = path.write_bytes(altered)
    assert store.load(GENERATION) is None
    _ = path.write_bytes(b"{")
    assert store.load(GENERATION) is None


def test_links_cannot_supply_command_proofs(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.save(_local_proofs(tmp_path))
    path = tmp_path / f"{GENERATION}{PROOF_SUFFIX}"
    copy = tmp_path / "copy"
    _ = path.rename(copy)
    path.symlink_to(copy)
    assert store.load(GENERATION) is None
    path.unlink()
    path.hardlink_to(copy)
    assert store.load(GENERATION) is None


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

    assert not FrozenList(proofs.matching(other, read=read, inputs=current))
    (python, one), (typescript, two) = current.items()
    swapped = FrozenOrderedDict(((python, two), (typescript, one)))
    assert not FrozenList(
        proofs.matching(GENERATION, read=read, inputs=swapped)
    )
    assert not reads.calls
    found = proofs.matching(GENERATION, read=read, inputs=current)
    assert FrozenList(data for _, data in found) == (SCRIPT,)

    def unreadable(_start: int, _stop: int) -> None:
        return None

    assert not FrozenList(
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
    edited = replace(
        taken,
        sources=taken.sources | FrozenOrderedDict((("app.ts", b"changed"),)),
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
        assert FrozenList(kept for _, kept in found) == (SCRIPT,)
    diagnosed = replace(
        product.meta, syntax_errors=FrozenList((repo_path("app.ts"),))
    )
    invalid = replace(product, meta=diagnosed)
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
    plan = detected(FrozenList(taken.tracked), project="mixed")
    view = _view(runtime, taken)
    assert view.inputs.captured.settings.get("Cargo.toml") == b"workspace"
    conflict = FrozenOrderedDict[str, bytes]((("Cargo.toml", b"conflict"),))
    for broken in (
        replace(taken, settings=taken.settings | conflict),
        replace(taken, sources=taken.sources | conflict),
    ):
        assert claim_inputs(root, plan=plan, taken=broken) is None
    reversed_commands = FrozenList(reversed(plan.commands))
    given = replace(plan, commands=reversed_commands)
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
