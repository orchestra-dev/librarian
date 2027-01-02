from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedDict
from std.record import amend, to
lazy from std.collections import OrderedSequence

from librarian.core.digests import content_digest
from librarian.core.incremental import (
    AnalysisEnvironment,
    CommandRefresh,
    IndexChange,
    PythonPatch,
    SourceSnapshots,
    analysis_identity,
    index_products,
    project_scripts,
    proposed,
    revision,
)
from librarian.core.indexers import (
    BuildSources,
    detected,
    indexer_pins,
)
from librarian.core.scip import (
    IndexContext,
    IndexMeta,
    IndexOutput,
    IndexRevision,
    Snapshot,
    SnapshotRef,
    index_meta,
)
from librarian.shell.index_wire import EncodedMeta
from tests.indexer import DISCOUNTED, PRICE
from tests.scip_fixtures import (
    OccurrenceRole,
    Range,
    doc,
    field_bytes,
    field_int,
    index,
    occ,
)
from tests.support import repo_path, sample
lazy from librarian.core.incremental import AnalysisIdentity
lazy from librarian.core.indexers import IndexPlan
lazy from librarian.core.scip import IndexManifest

SOURCE: Final = BuildSources(
    commit="original",
    sources=FrozenOrderedDict[str, bytes](
        ("item.py", PRICE.encode()),
        ("use.py", b"from item import price\n"),
        ("table.ts", sample("data/web/export-core.ts").encode()),
        ("view.tsx", sample("data/web/import-core.ts").encode()),
    ),
    settings=FrozenOrderedDict[str, bytes](("uv.lock", b"lock")),
)
PLAN: Final = detected(
    FrozenList(*SOURCE.sources, *SOURCE.settings), project="shop"
)
ENVIRONMENT: Final = AnalysisEnvironment(
    location="/tree",
    parser=content_digest(b"parser"),
    version="1",
    python=b"environment",
    mounted=b"mounted",
    projections=FrozenOrderedDict.of_pairs(
        (command, content_digest(command.encode())) for command in PLAN.commands
    ),
)
PYTHON: Final = index(doc("use.py"), doc("item.py")) + field_bytes(3, b"python")
SCRIPT: Final = index(doc("table.ts"), doc("view.tsx")) + field_bytes(
    3, b"typescript"
)
OUTPUTS: Final = FrozenList(PYTHON, SCRIPT)
PRICE_EDIT: Final = FrozenOrderedDict[str, bytes]((
    "table.ts",
    sample("data/web/export-ui.ts").encode(),
))
EDIT: Final = amend(
    SOURCE, to(BuildSources, commit="edit", sources=SOURCE.sources | PRICE_EDIT)
)


def _identity(
    taken: BuildSources,
    *,
    plan: IndexPlan = PLAN,
    environment: AnalysisEnvironment = ENVIRONMENT,
) -> AnalysisIdentity:
    identity = analysis_identity(plan, taken=taken, environment=environment)
    assert identity is not None
    return identity


def _manifest(
    taken: BuildSources = SOURCE,
    *,
    plan: IndexPlan = PLAN,
    outputs: OrderedSequence[bytes] = OUTPUTS,
    environment: AnalysisEnvironment = ENVIRONMENT,
) -> IndexManifest:
    meta = index_meta(
        taken.commit,
        commands=plan.commands,
        sources=taken.sources,
        data=b"".join(outputs),
    )
    identity = _identity(taken, plan=plan, environment=environment)
    products = index_products(outputs, plan=plan, identity=identity)
    assert products is not None
    approved = revision(
        taken=taken, plan=plan, identity=identity, products=products
    )
    recorded = amend(
        meta,
        to(
            IndexMeta[Snapshot],
            revision=approved,
            indexers=indexer_pins(plan.commands),
        ),
    )
    return EncodedMeta.of(recorded).manifest


def _update(
    recorded: IndexManifest,
    *,
    plan: IndexPlan = PLAN,
    taken: BuildSources = EDIT,
    data: bytes = PYTHON + SCRIPT,
    environment: AnalysisEnvironment = ENVIRONMENT,
) -> PythonPatch | CommandRefresh | IndexChange | None:
    change = proposed(plan, taken=taken, recorded=recorded, data=data)
    identity = _identity(taken, plan=plan, environment=environment)
    return change if identity.matches(recorded) else None


def _local_source(name: str) -> BuildSources:
    source = (
        "def cost(pair: tuple[int, int]) -> int:\n"
        f"    {name}, unit = pair\n"
        f"    if not {name}:\n"
        "        return 0\n"
        f"    return {name} * unit\n"
    )
    return amend(
        SOURCE,
        to(
            BuildSources,
            commit=name,
            sources=SOURCE.sources
            | FrozenOrderedDict(("item.py", source.encode())),
        ),
    )


def _local_output() -> bytes:
    definition = occ(
        "local 0",
        Range(line=1, start=4, end=9),
        role=OccurrenceRole.DEFINITION,
    )
    reads = FrozenList.of(
        occ("local 0", Range(line=line, start=11, end=16)) + field_int(3, 8)
        for line in (2, 4)
    )
    return index(doc("use.py"), doc("item.py", definition, *reads))


def test_a_proven_local_rename_refreshes_only_the_source_snapshot() -> None:
    original = _local_source("count")
    edited = _local_source("units")
    outputs = FrozenList(_local_output(), SCRIPT)
    previous = _manifest(original, outputs=outputs)
    data = b"".join(outputs)
    change = _update(previous, taken=edited, data=data)
    assert isinstance(change, IndexChange)
    assert change.data == data
    assert FrozenList.of(
        item.document.relative_path for item in change.decoded
    ) == ("item.py",)
    assert change.files == ("item.py",)
    result = change.prepare(previous, taken=edited).meta
    encoded = EncodedMeta.of(result)
    assert len(encoded.additions) == 1
    assert encoded.manifest == _manifest(edited, outputs=outputs)
    assert encoded.manifest.files != previous.files
    assert encoded.manifest.data == previous.data
    followup = amend(
        edited, to(BuildSources, sources=edited.sources | PRICE_EDIT)
    )
    refresh = _update(encoded.manifest, taken=followup, data=data)
    assert isinstance(refresh, CommandRefresh)
    assert refresh.plan.commands == PLAN.commands[1:]


def test_source_reuse_has_to_prove_the_parser_and_each_input() -> None:
    previous = _manifest()
    current = previous.revision
    assert current is not None
    unchanged = SourceSnapshots.of(
        SOURCE.sources, revision=current, previous=previous
    )
    assert FrozenList.of(unchanged.files.values()) == previous.files
    assert not unchanged.working
    for parser in (None, content_digest(b"other parser")):
        context = amend(current.context, to(IndexContext, parser=parser))
        changed = amend(current, to(IndexRevision, context=context))
        rebuilt = SourceSnapshots.of(
            SOURCE.sources, revision=changed, previous=previous
        )
        assert len(rebuilt.working) == len(SOURCE.sources)
    incomplete = amend(
        current,
        to(
            IndexRevision,
            sources=FrozenOrderedDict.of_pairs(
                (name, key)
                for name, key in current.sources.items()
                if name != "item.py"
            ),
        ),
    )
    repaired = SourceSnapshots.of(
        SOURCE.sources,
        revision=current,
        previous=amend(
            previous, to(IndexMeta[SnapshotRef], revision=incomplete)
        ),
    )
    [fresh] = repaired.working.values()
    assert all(str(symbol.id.path) == "item.py" for symbol in fresh.symbols)


def test_an_edit_replaces_all_typescript_documents_and_external_symbols() -> (
    None
):
    previous = _manifest()
    assert _identity(SOURCE).exact != _identity(EDIT).exact
    update = _update(previous)
    assert isinstance(update, CommandRefresh)
    assert update.plan.commands == PLAN.commands[1:]
    assert not update.plan.python_files
    assert update.coverage == ("table.ts", "view.tsx")
    assert update.files == ("table.ts",)
    binding = field_bytes(2, b"changed")
    fresh = index(doc("view.tsx", binding), doc("table.ts")) + field_bytes(
        3, b"updated"
    )
    result = update.apply(fresh, taken=EDIT)
    assert result is not None
    assert result.data == PYTHON + fresh
    assert FrozenList.of(
        item.document.relative_path for item in result.decoded
    ) == ("view.tsx", "table.ts")
    parts = FrozenList(PYTHON, fresh)
    meta = result.prepare(previous, taken=EDIT).meta
    encoded = EncodedMeta.of(meta)
    assert len(encoded.additions) == 1
    assert encoded.manifest == _manifest(EDIT, outputs=parts)


@pytest.mark.parametrize(
    "output",
    FrozenList(
        b"\x80",
        index(doc("table.ts")),
        index(doc("table.ts"), doc("table.ts")),
        index(doc("table.ts"), doc("item.py")),
        index(doc("table.ts"), doc("view.tsx"), doc("extra.ts")),
        index(doc("table.ts"), doc("view.tsx", b"\x80")),
    ),
)
def test_an_incomplete_or_malformed_output_cannot_replace_typescript(
    output: bytes,
) -> None:
    update = _update(_manifest())
    assert isinstance(update, CommandRefresh)
    assert update.apply(output, taken=EDIT) is None
    parts = FrozenList(PYTHON, output)
    products = index_products(parts, plan=PLAN, identity=_identity(SOURCE))
    assert products is None or not any(
        item.complete for item in products.outputs
    )


def test_only_whole_matching_outputs_can_be_combined() -> None:
    previous = _manifest()
    base = previous.revision
    assert base is not None
    assert (
        _update(
            amend(
                previous, to(IndexMeta[SnapshotRef], files=previous.files[:-1])
            )
        )
        is None
    )
    errors = FrozenList(repo_path("item.py"))
    assert (
        _update(
            amend(previous, to(IndexMeta[SnapshotRef], syntax_errors=errors))
        )
        is None
    )
    assert _update(previous, data=SCRIPT + PYTHON) is None
    assert _update(previous, data=PYTHON + SCRIPT[:-1]) is None
    assert (
        _update(previous, data=PYTHON.replace(b"python", b"broken") + SCRIPT)
        is None
    )
    swapped = FrozenList(SCRIPT, PYTHON)
    assert _update(_manifest(outputs=swapped), data=SCRIPT + PYTHON) is None
    for sizes in (
        (len(PYTHON) + 1, len(SCRIPT) - 1),
        (-1, len(SCRIPT) + len(PYTHON) + 1),
    ):
        python, typescript = base.outputs
        first, second = sizes
        bad = amend(
            base,
            to(
                IndexRevision,
                outputs=FrozenList(
                    amend(python, to(IndexOutput, size=first)),
                    amend(typescript, to(IndexOutput, size=second)),
                ),
            ),
        )
        assert (
            _update(amend(previous, to(IndexMeta[SnapshotRef], revision=bad)))
            is None
        )
    assert _update(previous, taken=SOURCE) is None


def test_a_python_patch_is_never_treated_as_whole_command_evidence() -> None:
    previous = _manifest()
    edit = FrozenOrderedDict[str, bytes](("item.py", DISCOUNTED.encode()))
    first = amend(SOURCE, to(BuildSources, sources=SOURCE.sources | edit))
    both = amend(EDIT, to(BuildSources, sources=EDIT.sources | edit))
    assert _update(previous, taken=both) is None
    patch = _update(previous, taken=first)
    assert isinstance(patch, PythonPatch)
    item = index(doc("item.py"))
    partial = patch.apply(item, taken=first)
    assert partial is not None
    result = partial.prepare(previous, taken=first).meta
    manifest = EncodedMeta.of(result).manifest
    assert _update(manifest, taken=both) is None
    fresh = _manifest(first)
    assert isinstance(_update(fresh, taken=both), CommandRefresh)


@pytest.mark.parametrize(
    "environment",
    FrozenList(
        amend(
            ENVIRONMENT,
            to(AnalysisEnvironment, projections=FrozenOrderedDict()),
        ),
        amend(
            ENVIRONMENT,
            to(
                AnalysisEnvironment,
                projections=FrozenOrderedDict.of_pairs(
                    (command, content_digest(b"new node"))
                    for command in PLAN.commands
                ),
            ),
        ),
        amend(ENVIRONMENT, to(AnalysisEnvironment, location="/other")),
        amend(ENVIRONMENT, to(AnalysisEnvironment, version="2")),
        amend(ENVIRONMENT, to(AnalysisEnvironment, python=b"changed")),
        amend(ENVIRONMENT, to(AnalysisEnvironment, mounted=b"changed")),
    ),
)
def test_every_input_to_the_other_command_must_match(
    environment: AnalysisEnvironment,
) -> None:
    identity = _identity(EDIT, environment=environment)
    previous = _manifest()
    change = proposed(PLAN, taken=EDIT, recorded=previous, data=PYTHON + SCRIPT)
    assert isinstance(change, CommandRefresh)
    assert not identity.matches(previous)


def test_unknown_plans_settings_or_membership_require_a_new_index() -> None:
    setup = FrozenList("setup")
    assert (
        project_scripts(amend(PLAN, to(IndexPlan, setup=setup)), taken=EDIT)
        is None
    )
    assert (
        project_scripts(
            amend(PLAN, to(IndexPlan, commands=PLAN.commands[::-1])), taken=EDIT
        )
        is None
    )
    locations = FrozenList(repo_path("src"))
    roots = amend(PLAN, to(IndexPlan, python_roots=locations))
    assert _identity(EDIT, plan=roots).context != _identity(SOURCE).context
    settings = FrozenOrderedDict[str, bytes](("uv.lock", b"edited"))
    assert (
        _update(
            _manifest(), taken=amend(EDIT, to(BuildSources, settings=settings))
        )
        is None
    )
    for source in ("view.js", "app.ts", "extra.pyi"):
        sources = EDIT.sources | FrozenOrderedDict[str, bytes]((source, b""))
        assert (
            _update(
                _manifest(),
                taken=amend(EDIT, to(BuildSources, sources=sources)),
            )
            is None
        )
    missing = FrozenOrderedDict.of_pairs(
        (name, value)
        for name, value in EDIT.sources.items()
        if name != "view.tsx"
    )
    assert (
        _update(
            _manifest(), taken=amend(EDIT, to(BuildSources, sources=missing))
        )
        is None
    )


def test_a_manifest_that_starts_another_indexer_excludes_projection() -> None:
    more = SOURCE.settings | FrozenOrderedDict(("Cargo.toml", b""))
    taken = amend(SOURCE, to(BuildSources, settings=more))
    plan = detected(FrozenList(*taken.sources, *more), project="shop")
    assert project_scripts(plan, taken=taken) is None


def _python_change(taken: BuildSources) -> BuildSources:
    altered = PRICE.replace("-> int", "-> float")
    sources = taken.sources | FrozenOrderedDict[str, bytes]((
        "item.py",
        altered.encode(),
    ))
    return amend(taken, to(BuildSources, commit="python", sources=sources))


def test_python_changes_replace_whole_index_while_keeping_the_verified_scripts() -> (
    None
):
    previous = _manifest()
    change = _python_change(SOURCE)
    update = _update(previous, taken=change)
    assert isinstance(update, CommandRefresh)
    assert update.coverage == ("item.py", "use.py")
    assert update.files == ("item.py",)
    assert update.plan.python_files == PLAN.python_files
    assert update.plan.commands == PLAN.commands[:1]
    assert update.plan.tsconfig is None
    assert update.companion.commands == PLAN.commands[1:]
    assert update.companion.tsconfig == PLAN.tsconfig
    assert not update.companion.python_files


def test_complete_python_output_supports_the_next_script_edit() -> None:
    previous = _manifest()
    change = _python_change(SOURCE)
    update = _update(previous, taken=change)
    assert isinstance(update, CommandRefresh)
    binding = field_bytes(2, b"changed")
    fresh = index(doc("item.py"), doc("use.py", binding)) + field_bytes(
        3, b"updated"
    )
    result = update.apply(fresh, taken=change)
    assert result is not None
    assert result.data == fresh + SCRIPT
    encoded = EncodedMeta.of(result.prepare(previous, taken=change).meta)
    assert len(encoded.additions) == 1
    assert encoded.manifest == _manifest(
        change, outputs=FrozenList(fresh, SCRIPT)
    )
    next_edit = _python_change(EDIT)
    scripts = _update(encoded.manifest, taken=next_edit, data=result.data)
    assert isinstance(scripts, CommandRefresh)
    assert scripts.plan.commands == PLAN.commands[1:]
    applied = scripts.apply(SCRIPT, taken=next_edit)
    assert applied is not None
    assert applied.data == result.data
    assert _update(previous, taken=next_edit) is None


def test_each_indexer_needs_its_own_isolated_complete_output() -> None:
    python, scripts = PLAN.commands
    environment = amend(
        ENVIRONMENT,
        to(
            AnalysisEnvironment,
            projections=FrozenOrderedDict((
                python,
                content_digest(b"only python"),
            )),
        ),
    )
    previous = _manifest(environment=environment)
    assert isinstance(
        _update(previous, environment=environment), CommandRefresh
    )
    changed = _python_change(SOURCE)
    assert _update(previous, taken=changed, environment=environment) is None
    assert _update(previous, taken=changed) is None
    other = amend(
        ENVIRONMENT,
        to(
            AnalysisEnvironment,
            projections=ENVIRONMENT.projections
            | FrozenOrderedDict((scripts, content_digest(b"other package"))),
        ),
    )
    assert _update(_manifest(), taken=changed, environment=other) is None
    original = _manifest()
    basis = original.revision
    assert basis is not None
    first, second = basis.outputs
    for proof in (None, content_digest(b"wrong")):
        outputs = FrozenList(
            first, amend(second, to(IndexOutput, complete=proof))
        )
        damaged = amend(
            original,
            to(
                IndexMeta[SnapshotRef],
                revision=amend(basis, to(IndexRevision, outputs=outputs)),
            ),
        )
        assert _update(damaged, taken=changed) is None


def test_isolated_scripts_can_survive_an_unisolated_python_run() -> None:
    _, scripts = PLAN.commands
    environment = amend(
        ENVIRONMENT,
        to(
            AnalysisEnvironment,
            projections=FrozenOrderedDict((
                scripts,
                content_digest(b"scripts"),
            )),
        ),
    )
    previous = _manifest(environment=environment)
    change = _python_change(SOURCE)
    update = _update(previous, taken=change, environment=environment)
    assert isinstance(update, CommandRefresh)
    assert update.plan.commands == PLAN.commands[:1]
    assert _update(previous, environment=environment) is None
    result = update.apply(PYTHON, taken=change)
    assert result is not None
    meta = result.prepare(previous, taken=change).meta
    assert meta.revision is not None
    python, script = meta.revision.outputs
    assert python.complete is None
    assert script.complete == content_digest(SCRIPT)


def test_complete_replacement_requires_every_document_exactly_once() -> None:
    change = _python_change(SOURCE)
    update = _update(_manifest(), taken=change)
    assert isinstance(update, CommandRefresh)
    for incomplete in (
        index(doc("item.py")),
        index(doc("item.py"), doc("item.py")),
        index(doc("item.py"), doc("view.tsx")),
        index(doc("item.py"), doc("use.py"), doc("extra.py")),
        index(doc("item.py"), doc("use.py", b"\x80")),
    ):
        assert update.apply(incomplete, taken=change) is None
        assert update.assembled(incomplete, companion=b"new") == (
            incomplete,
            b"new",
        )


def _python_only(taken: BuildSources) -> BuildSources:
    return amend(
        taken,
        to(
            BuildSources,
            sources=FrozenOrderedDict.of_pairs(
                (path, data)
                for path, data in taken.sources.items()
                if path in PLAN.python_files
            ),
        ),
    )


def test_scope_with_scripts_cannot_propose_a_single_command_patch() -> None:
    before = _python_only(_local_source("count"))
    after = _python_only(_local_source("units"))
    plan = detected(
        FrozenList(*before.sources, *before.settings), project="shop"
    )
    data = _local_output()
    previous = _manifest(before, plan=plan, outputs=FrozenList(data))
    basis = previous.revision
    assert basis is not None
    context = amend(
        basis.context, to(IndexContext, scripts=FrozenList("use.py"))
    )
    recorded = amend(
        previous,
        to(
            IndexMeta[SnapshotRef],
            revision=amend(basis, to(IndexRevision, context=context)),
        ),
    )
    assert proposed(plan, taken=after, data=data, recorded=recorded) is None


def test_a_python_only_project_requires_a_complete_isolated_index() -> None:
    original = _python_only(_local_source("count"))
    edited = _python_only(_local_source("units"))
    names = FrozenList(*original.sources, *original.settings)
    plan = detected(names, project="shop")
    outputs = FrozenList(_local_output())
    data = b"".join(outputs)
    previous = _manifest(original, plan=plan, outputs=outputs)
    assert previous.revision is not None
    assert FrozenList.of(previous.revision.context.isolated) == FrozenList.of(
        plan.commands
    )
    change = _update(previous, plan=plan, taken=edited, data=data)
    assert isinstance(change, IndexChange)
    assert change.data == data
    assert EncodedMeta.of(
        change.prepare(previous, taken=edited).meta
    ).manifest == _manifest(edited, plan=plan, outputs=outputs)
    plain = amend(
        ENVIRONMENT, to(AnalysisEnvironment, projections=FrozenOrderedDict())
    )
    unisolated = _manifest(
        original, plan=plan, outputs=outputs, environment=plain
    )
    patch = _update(
        unisolated, plan=plan, taken=edited, data=data, environment=plain
    )
    assert isinstance(patch, PythonPatch)
    assert patch.plan.python_files == ("item.py",)


def test_the_compiler_must_have_proved_the_binding_for_every_edited_source() -> (
    None
):
    original = _local_source("count")
    edited = _local_source("units")
    outputs = FrozenList(_local_output(), SCRIPT)
    data = b"".join(outputs)
    previous = _manifest(original, outputs=outputs)
    basis = previous.revision
    assert basis is not None
    python, scripts = basis.outputs
    missing = _manifest(original)
    assert isinstance(_update(missing, taken=edited), PythonPatch)
    for proof in (None, content_digest(b"other")):
        entries = FrozenList(
            amend(python, to(IndexOutput, complete=proof)), scripts
        )
        invalid = amend(
            previous,
            to(
                IndexMeta[SnapshotRef],
                revision=amend(basis, to(IndexRevision, outputs=entries)),
            ),
        )
        assert isinstance(
            _update(invalid, taken=edited, data=data), PythonPatch
        )
    another = edited.sources | FrozenOrderedDict((
        "use.py",
        b"from item import cost\n",
    ))
    more = amend(edited, to(BuildSources, sources=another))
    assert isinstance(_update(previous, taken=more, data=data), CommandRefresh)


def test_an_unchanged_caller_follows_its_new_compiler_bindings() -> None:
    original = _local_source("count")
    previous = _manifest(original)
    edit = FrozenOrderedDict(("use.py", b"from item import cost\n"))
    provider = amend(
        original, to(BuildSources, sources=original.sources | edit)
    )
    update = _update(previous, taken=provider)
    assert isinstance(update, CommandRefresh)
    fresh = _local_output()
    changed = update.apply(fresh, taken=provider)
    assert changed is not None
    encoded = EncodedMeta.of(changed.prepare(previous, taken=provider).meta)
    assert len(encoded.additions) == 1
    outputs = FrozenList(fresh, SCRIPT)
    assert encoded.manifest == _manifest(provider, outputs=outputs)
    renamed = _local_source("units")
    edited = amend(renamed, to(BuildSources, sources=renamed.sources | edit))
    next_change = _update(encoded.manifest, taken=edited, data=changed.data)
    assert isinstance(next_change, IndexChange)
    assert next_change.data == changed.data
