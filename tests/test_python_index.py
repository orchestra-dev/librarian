from dataclasses import replace
from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedDict
lazy from std.collections import OrderedSequence

from librarian.core.digests import content_digest
from librarian.core.incremental import (
    AnalysisEnvironment,
    PythonPatch,
    ScriptRefresh,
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
    projection=content_digest(b"installation"),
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
) -> IndexManifest:
    meta = index_meta(
        taken.commit,
        commands=PLAN.commands,
        sources=taken.sources,
        data=b"".join(outputs),
    )
    identity = _identity(taken)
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
) -> PythonPatch | ScriptRefresh | None:
    return narrowed(
        PLAN,
        taken=taken,
        recorded=recorded,
        identity=_identity(taken),
        data=data,
    )


def test_an_edit_replaces_all_typescript_documents_and_external_symbols() -> (
    None
):
    previous = _manifest()
    assert _identity(SOURCE).exact != _identity(EDIT).exact
    update = _update(previous)
    assert isinstance(update, ScriptRefresh)
    assert update.plan.commands == PLAN.commands[1:]
    assert not update.plan.python_files
    assert update.files == ("table.ts", "view.tsx")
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
    assert EncodedMeta.of(meta).manifest == _manifest(EDIT, outputs=parts)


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
    assert isinstance(update, ScriptRefresh)
    assert update.apply(output, taken=EDIT) is None
    parts = FrozenList((PYTHON, output))
    products = index_products(parts, plan=PLAN, identity=_identity(SOURCE))
    assert products is None or products.python is None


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
        bad = replace(base, output_sizes=FrozenList(sizes))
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
    assert isinstance(_update(fresh, taken=both), ScriptRefresh)


@pytest.mark.parametrize(
    "environment",
    FrozenList((
        replace(ENVIRONMENT, projection=None),
        replace(ENVIRONMENT, projection=content_digest(b"new node")),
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
