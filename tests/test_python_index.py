from dataclasses import replace
from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedDict
lazy from std.collections import OrderedSequence

from librarian.core.digests import content_digest
from librarian.core.incremental import (
    AnalysisEnvironment,
    CommandRefresh,
    PythonPatch,
    analysis_identity,
    index_products,
    narrowed,
    revision,
    script_project,
    updated_meta,
)
from librarian.core.indexers import (
    BuildSources,
    detected,
    indexer_pins,
)
from librarian.core.scip import index_meta
from librarian.shell.index_wire import EncodedMeta
from tests.index_builds import DISCOUNTED, PRICE
from tests.scip_fixtures import doc, field_bytes, index
from tests.support import repo_path, sample
lazy from librarian.core.incremental import AnalysisIdentity
lazy from librarian.core.indexers import IndexPlan
lazy from librarian.core.scip import IndexManifest

SOURCE: Final = BuildSources(
    commit="original",
    sources=FrozenOrderedDict[str, bytes]((
        ("item.py", PRICE.encode()),
        ("use.py", b"from item import price\n"),
        ("table.ts", sample("data/web/export-core.ts").encode()),
        ("view.tsx", sample("data/web/import-core.ts").encode()),
    )),
    settings=FrozenOrderedDict[str, bytes]((("uv.lock", b"lock"),)),
)
PLAN: Final = detected(
    FrozenList((*SOURCE.sources, *SOURCE.settings)), project="shop"
)
ENVIRONMENT: Final = AnalysisEnvironment(
    location="/tree",
    version="1",
    python=b"environment",
    mounted=b"mounted",
    projections=FrozenOrderedDict(
        (command, content_digest(command.encode())) for command in PLAN.commands
    ),
)
PYTHON: Final = index(doc("use.py"), doc("item.py")) + field_bytes(3, b"python")
SCRIPT: Final = index(doc("table.ts"), doc("view.tsx")) + field_bytes(
    3, b"typescript"
)
OUTPUTS: Final = FrozenList((PYTHON, SCRIPT))
PRICE_EDIT: Final = FrozenOrderedDict[str, bytes]((
    ("table.ts", sample("data/web/export-ui.ts").encode()),
))
EDIT: Final = replace(
    SOURCE, commit="edit", sources=SOURCE.sources | PRICE_EDIT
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
    outputs: OrderedSequence[bytes] = OUTPUTS,
    environment: AnalysisEnvironment = ENVIRONMENT,
) -> IndexManifest:
    meta = index_meta(
        taken.commit,
        commands=PLAN.commands,
        sources=taken.sources,
        data=b"".join(outputs),
    )
    identity = _identity(taken, environment=environment)
    products = index_products(outputs, plan=PLAN, identity=identity)
    assert products is not None
    approved = revision(
        taken=taken, plan=PLAN, identity=identity, products=products
    )
    recorded = replace(
        meta, revision=approved, indexers=indexer_pins(PLAN.commands)
    )
    return EncodedMeta.of(recorded).manifest


def _update(
    recorded: IndexManifest,
    *,
    taken: BuildSources = EDIT,
    data: bytes = PYTHON + SCRIPT,
    environment: AnalysisEnvironment = ENVIRONMENT,
) -> PythonPatch | CommandRefresh | None:
    return narrowed(
        PLAN,
        taken=taken,
        recorded=recorded,
        identity=_identity(taken, environment=environment),
        data=data,
    )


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
    parts = update.apply(fresh, taken=EDIT)
    assert parts == (PYTHON, fresh)
    assert parts is not None
    meta = updated_meta(
        previous, taken=EDIT, data=b"".join(parts), update=update, outputs=parts
    )
    encoded = EncodedMeta.of(meta)
    assert len(encoded.additions) == 1
    assert encoded.manifest == _manifest(EDIT, outputs=parts)


@pytest.mark.parametrize(
    "output",
    FrozenList((
        b"\x80",
        index(doc("table.ts")),
        index(doc("table.ts"), doc("table.ts")),
        index(doc("table.ts"), doc("item.py")),
        index(doc("table.ts"), doc("view.tsx"), doc("extra.ts")),
        index(doc("table.ts"), doc("view.tsx", b"\x80")),
    )),
)
def test_an_incomplete_or_malformed_output_cannot_replace_typescript(
    output: bytes,
) -> None:
    update = _update(_manifest())
    assert isinstance(update, CommandRefresh)
    assert update.apply(output, taken=EDIT) is None
    parts = FrozenList((PYTHON, output))
    products = index_products(parts, plan=PLAN, identity=_identity(SOURCE))
    assert products is None or not any(
        item.complete for item in products.outputs
    )


def test_only_whole_matching_outputs_can_be_combined() -> None:
    previous = _manifest()
    base = previous.revision
    assert base is not None
    assert _update(replace(previous, files=previous.files[:-1])) is None
    errors = FrozenList((repo_path("item.py"),))
    assert _update(replace(previous, syntax_errors=errors)) is None
    assert _update(previous, data=SCRIPT + PYTHON) is None
    assert _update(previous, data=PYTHON + SCRIPT[:-1]) is None
    assert (
        _update(previous, data=PYTHON.replace(b"python", b"broken") + SCRIPT)
        is None
    )
    swapped = FrozenList((SCRIPT, PYTHON))
    assert _update(_manifest(outputs=swapped), data=SCRIPT + PYTHON) is None
    for sizes in (
        (len(PYTHON) + 1, len(SCRIPT) - 1),
        (-1, len(SCRIPT) + len(PYTHON) + 1),
    ):
        python, typescript = base.outputs
        first, second = sizes
        bad = replace(
            base,
            outputs=FrozenList((
                replace(python, size=first),
                replace(typescript, size=second),
            )),
        )
        assert _update(replace(previous, revision=bad)) is None
    assert _update(previous, taken=SOURCE) is None


def test_a_python_patch_is_never_treated_as_whole_command_evidence() -> None:
    previous = _manifest()
    edit = FrozenOrderedDict[str, bytes]((("item.py", DISCOUNTED.encode()),))
    first = replace(SOURCE, sources=SOURCE.sources | edit)
    both = replace(EDIT, sources=EDIT.sources | edit)
    assert _update(previous, taken=both) is None
    patch = _update(previous, taken=first)
    assert isinstance(patch, PythonPatch)
    item = index(doc("item.py"))
    parts = patch.apply(item, taken=first)
    assert parts is not None
    result = updated_meta(
        previous, taken=first, data=b"".join(parts), update=patch, outputs=parts
    )
    manifest = EncodedMeta.of(result).manifest
    assert _update(manifest, taken=both) is None
    fresh = _manifest(first)
    assert isinstance(_update(fresh, taken=both), CommandRefresh)


@pytest.mark.parametrize(
    "environment",
    FrozenList((
        replace(ENVIRONMENT, projections=FrozenOrderedDict()),
        replace(
            ENVIRONMENT,
            projections=FrozenOrderedDict(
                (command, content_digest(b"new node"))
                for command in PLAN.commands
            ),
        ),
        replace(ENVIRONMENT, location="/other"),
        replace(ENVIRONMENT, version="2"),
        replace(ENVIRONMENT, python=b"changed"),
        replace(ENVIRONMENT, mounted=b"changed"),
    )),
)
def test_every_input_to_the_other_command_must_match(
    environment: AnalysisEnvironment,
) -> None:
    identity = _identity(EDIT, environment=environment)
    assert (
        narrowed(
            PLAN,
            taken=EDIT,
            recorded=_manifest(),
            identity=identity,
            data=PYTHON + SCRIPT,
        )
        is None
    )


def test_unknown_plans_settings_or_membership_require_a_new_index() -> None:
    setup = FrozenList(("setup",))
    assert not script_project(replace(PLAN, setup=setup), taken=EDIT)
    assert not script_project(
        replace(PLAN, commands=PLAN.commands[::-1]), taken=EDIT
    )
    locations = FrozenList((repo_path("src"),))
    roots = replace(PLAN, python_roots=locations)
    assert _identity(EDIT, plan=roots).context != _identity(SOURCE).context
    settings = FrozenOrderedDict[str, bytes]((("uv.lock", b"edited"),))
    assert _update(_manifest(), taken=replace(EDIT, settings=settings)) is None
    for source in ("view.js", "app.ts", "extra.pyi"):
        sources = EDIT.sources | FrozenOrderedDict[str, bytes](((source, b""),))
        assert (
            _update(_manifest(), taken=replace(EDIT, sources=sources)) is None
        )
    missing = FrozenOrderedDict(
        (name, value)
        for name, value in EDIT.sources.items()
        if name != "view.tsx"
    )
    assert _update(_manifest(), taken=replace(EDIT, sources=missing)) is None


def _python_change(taken: BuildSources) -> BuildSources:
    altered = PRICE.replace("-> int", "-> float")
    sources = taken.sources | FrozenOrderedDict[str, bytes]((
        ("item.py", altered.encode()),
    ))
    return replace(taken, commit="python", sources=sources)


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
    parts = update.apply(fresh, taken=change)
    assert parts == (fresh, SCRIPT)
    assert parts is not None
    data = b"".join(parts)
    meta = updated_meta(
        previous, taken=change, data=data, update=update, outputs=parts
    )
    encoded = EncodedMeta.of(meta)
    assert len(encoded.additions) == 1
    assert encoded.manifest == _manifest(change, outputs=parts)
    next_edit = _python_change(EDIT)
    scripts = _update(encoded.manifest, taken=next_edit, data=data)
    assert isinstance(scripts, CommandRefresh)
    assert scripts.plan.commands == PLAN.commands[1:]
    assert scripts.apply(SCRIPT, taken=next_edit) == (fresh, SCRIPT)
    assert _update(previous, taken=next_edit) is None


def test_each_indexer_needs_its_own_isolated_complete_output() -> None:
    python, scripts = PLAN.commands
    environment = replace(
        ENVIRONMENT,
        projections=FrozenOrderedDict((
            (python, content_digest(b"only python")),
        )),
    )
    previous = _manifest(environment=environment)
    assert isinstance(
        _update(previous, environment=environment), CommandRefresh
    )
    changed = _python_change(SOURCE)
    assert _update(previous, taken=changed, environment=environment) is None
    assert _update(previous, taken=changed) is None
    other = replace(
        ENVIRONMENT,
        projections=ENVIRONMENT.projections
        | FrozenOrderedDict(((scripts, content_digest(b"other package")),)),
    )
    assert _update(_manifest(), taken=changed, environment=other) is None
    original = _manifest()
    basis = original.revision
    assert basis is not None
    first, second = basis.outputs
    for proof in (None, content_digest(b"wrong")):
        outputs = FrozenList((first, replace(second, complete=proof)))
        damaged = replace(original, revision=replace(basis, outputs=outputs))
        assert _update(damaged, taken=changed) is None


def test_isolated_scripts_can_survive_an_unisolated_python_run() -> None:
    _, scripts = PLAN.commands
    environment = replace(
        ENVIRONMENT,
        projections=FrozenOrderedDict(((scripts, content_digest(b"scripts")),)),
    )
    previous = _manifest(environment=environment)
    change = _python_change(SOURCE)
    update = _update(previous, taken=change, environment=environment)
    assert isinstance(update, CommandRefresh)
    assert update.plan.commands == PLAN.commands[:1]
    assert _update(previous, environment=environment) is None
    meta = updated_meta(
        previous,
        taken=change,
        data=PYTHON + SCRIPT,
        update=update,
        outputs=OUTPUTS,
    )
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
