from pathlib import Path
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.consumers import related
from std.record import amend, to
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core.capabilities import (
    BuildEvidence,
    ReuseScope,
    language_capability,
)
from librarian.core.cargo import (
    CargoBuild,
    CargoCrate,
    CargoPackage,
    CargoPackageId,
    CargoTools,
    TargetTriple,
)
from librarian.core.codemap import summary
from librarian.core.declarations import (
    NO_DECLARATIONS,
    ActionName,
    AlwaysRuns,
    BuildAction,
    Declarations,
    Limit,
    Product,
)
from librarian.core.dependency_graph import dependency_graph
from librarian.core.digests import content_digest
from librarian.core.edges import Edge, EdgeKind, Evidence, Site
from librarian.core.explanations import ChangedKey
from librarian.core.hermetic import FixedInput, InputEffect, RunnerProfile
from librarian.core.holds import Aspect, Read
from librarian.core.imports import imported_paths, resolved
from librarian.core.indexers import (
    RUST_ANALYZER,
    RUST_SCIP,
    SCIP_PYTHON,
    detected,
    indexer_pins,
)
from librarian.core.keys import (
    IndexBehind,
    Indexed,
    IndexerMissing,
    Invocation,
    NoIndex,
    Pins,
    Snapshot,
    Version,
    without_names,
)
from librarian.core.packages import NO_PACKAGES, PackageName
from librarian.core.reaches import ReadAnalysis
from librarian.core.scip import IndexerPin, index_meta
from librarian.core.selection import Graph, import_graph
from librarian.core.symbols import extract, signature_of
from librarian.core.tree import ROOT, file_tree
from librarian.core.units import (
    Check,
    Composed,
    EveryMutation,
    InFile,
    Interface,
    Local,
    Mutant,
    NamedTest,
    Recorded,
    RuleId,
    RuleTool,
    Tool,
    ToolName,
    Unit,
    Unstated,
)
from librarian.shell.interfaces.library import Keys, MapRun, verification_map
from tests.fakes import FakeApplication, FakeOpener
from tests.support import (
    PINS,
    entry,
    repo_path,
    source_of,
    symbol,
    tracked_file,
    unit_keys,
    written,
)
lazy from librarian.core.capabilities import LanguageCapability, SourceEvidence
lazy from librarian.core.imports import FileImport
lazy from librarian.core.scip import IndexMeta

APP: Final = "app.py"
LIB: Final = "lib.py"
TEST: Final = "tests/test_lib.py"
RUST: Final = "src/lib.rs"
ISOLATED: Final = "isolated.py"
CARGO_TEST: Final = Invocation(
    arguments=FrozenList(("cargo", "test", "--features", "discount"))
)
DISCOUNT_INDEX: Final = b"discounted SCIP index"
VALUE: Final = "def value() -> int:\n    return 1\n"
PROFILE: Final = RunnerProfile(
    recipe=repo_path("runner.toml"),
    inputs=FrozenOrderedDict((effect, FixedInput()) for effect in InputEffect),
)
SOURCE: Final = FrozenOrderedDict((
    ("runner.toml", "runner = 'isolated'\n"),
    (APP, "from lib import value\ndef use() -> int:\n    return value()\n"),
    (LIB, VALUE),
    (ISOLATED, VALUE),
    (
        TEST,
        "from lib import value\ndef test_value():\n    assert value() == 1\n",
    ),
    (RUST, "pub fn add() -> i32 { 1 }\n"),
    ("Cargo.toml", "[package]\nname = 'example'\n"),
))
PLAN: Final = detected(FrozenList(SOURCE), project="example")


def _imports(texts: OrderedMapping[str, str]) -> OrderedSequence[FileImport]:
    sources = (
        source_of(path, source=text.encode())
        for path, text in texts.items()
        if not path.endswith(".toml")
    )
    return FrozenList(
        resolved(
            (row for parsed in sources for row in imported_paths(parsed)),
            files=texts,
            packages=NO_PACKAGES,
        ).files
    )


def _source(report: LanguageCapability, path_text: str) -> SourceEvidence:
    found = report.sources.get(repo_path(path_text))
    assert found is not None
    return found


def _opened(snapshot: Snapshot) -> Keys:
    keys = Keys.at(
        Path("/example"),
        open_application=FakeOpener(
            application=FakeApplication(snapshot=snapshot, plan=PLAN)
        ),
    )
    assert isinstance(keys, Keys)
    return keys


def _snapshot(
    *,
    library: str = LIB,
    value: str = VALUE,
    rust_edge: Evidence = Evidence.NAME,
) -> Snapshot:
    texts = FrozenOrderedDict(
        (library if path == LIB else path, value if path == LIB else data)
        for path, data in SOURCE.items()
    )
    items = FrozenList(map(repo_path, texts))
    tree = file_tree(items)
    imports = import_graph(_imports(texts), tree=tree)
    return Snapshot(
        tree=tree,
        files=FrozenOrderedDict(
            (repo_path(path), written(data)) for path, data in texts.items()
        ),
        graph=Graph.of(
            imports,
            symbols=FrozenList(
                definition
                for path, data in texts.items()
                for definition in extract(
                    repo_path(path), source=data.encode()
                ).values()
            ),
            edges=FrozenList((
                Edge(
                    src=symbol("app.py::use"),
                    dst=symbol(f"{library}::value"),
                    kind=EdgeKind.CALL,
                    path=repo_path(APP),
                    site=Site.BODY,
                ),
                Edge(
                    src=symbol(f"{library}::value"),
                    dst=symbol("src/lib.rs::add"),
                    kind=EdgeKind.CALL,
                    path=repo_path(library),
                    site=Site.SIGNATURE,
                    evidence=rust_edge,
                ),
                Edge(
                    src=symbol(f"{TEST}::test_value"),
                    dst=symbol(f"{library}::value"),
                    kind=EdgeKind.CALL,
                    path=repo_path(TEST),
                    site=Site.BODY,
                ),
            )),
        ),
        pins=amend(
            PINS,
            to(
                Pins,
                index=Indexed.by(PLAN.commands),
                indexers=indexer_pins(PLAN.commands),
            ),
        ),
        indexed_sources=FrozenOrderedSet(
            map(repo_path, (APP, library, ISOLATED, RUST, TEST))
        ),
    )


def _interface(snapshot: Snapshot, path_text: str) -> Unit:
    return Unit(
        check=Check(
            tool=Tool(name=ToolName("checker"), version=Version("1")),
            rule=RuleTool(id=RuleId("checker")),
            config=FrozenList(),
            reach=Interface(),
            invocation=Invocation(arguments=FrozenList(("checker", path_text))),
        ),
        subject=InFile(file=tracked_file(snapshot.tree, path_text)),
    )


def test_python_interface_reports_the_analyzer_for_its_resolved_support() -> (
    None
):
    snapshot = without_names(_snapshot())
    keys = _opened(snapshot)
    unit = _interface(snapshot, APP)
    profiled = amend(
        unit, to(Unit, check=amend(unit.check, to(Check, execution=PROFILE)))
    )
    assert keys.analysis.language_capability(unit).reuse is ReuseScope.RUN
    assert (
        Limit.RUNNER_INPUTS
        in keys.analysis.language_capability(profiled).limits
    )
    report = keys.analysis.language_capability(profiled, enforced=(PROFILE,))
    assert report.reuse is ReuseScope.FILE
    assert FrozenOrderedSet(report.analyzers.values()) == FrozenOrderedSet((
        SCIP_PYTHON,
    ))
    assert FrozenOrderedSet(report.sources) == FrozenOrderedSet(
        map(repo_path, (APP, LIB))
    )
    assert FrozenOrderedSet(
        edge.evidence for edge in _source(report, LIB).navigation
    ) == FrozenOrderedSet((Evidence.NAME,))


def test_an_adapter_cannot_turn_a_name_match_into_an_input_on_open_or_refresh() -> (
    None
):
    raw = _snapshot()
    unit = _interface(raw, APP)
    profiled = amend(
        unit, to(Unit, check=amend(unit.check, to(Check, execution=PROFILE)))
    )
    checks = (profiled,)
    opened = Keys.opened(FakeApplication(snapshot=raw, plan=PLAN))
    assert isinstance(opened, Keys)
    refreshed = opened.refreshed()
    assert isinstance(refreshed, Keys)
    graph = dependency_graph(checks, snapshot=raw)
    assert graph.keys == unit_keys(checks, snapshot=without_names(raw))
    for session in (opened, refreshed):
        assert session.analysis.static_unit_keys(checks) == graph.keys
        assert session.unit_keys(checks, enforced=(PROFILE,)) == graph.keys
        [detail] = session.analysis.explain(
            checks, enforced=(PROFILE,)
        ).values()
        assert detail.key == graph.keys.get(profiled)
        assert detail.execution is None


def test_rust_navigation_and_local_inputs_do_not_establish_cargo_resolution() -> (
    None
):
    snapshot = _snapshot()
    unit = _interface(snapshot, RUST)
    report = language_capability(unit, snapshot=snapshot, plan=PLAN)
    local = amend(
        unit,
        to(
            Unit,
            check=amend(
                unit.check, to(Check, reach=Local(), execution=PROFILE)
            ),
        ),
    )
    assert report.reuse is ReuseScope.RUN
    assert Limit.CARGO_CONFIGURATION in report.limits
    assert FrozenOrderedSet(report.analyzers.values()) == FrozenOrderedSet((
        RUST_ANALYZER,
    ))
    assert (
        language_capability(
            local, snapshot=snapshot, plan=PLAN, enforced=(PROFILE,)
        ).reuse
        is ReuseScope.FILE
    )


def test_missing_index_and_known_empty_links_have_distinct_coverage() -> None:
    snapshot = _snapshot()
    unit = _interface(snapshot, LIB)
    empty = language_capability(unit, snapshot=snapshot, plan=PLAN)
    new_snapshot = amend(
        snapshot,
        to(Snapshot, pins=amend(snapshot.pins, to(Pins, index=NoIndex()))),
    )
    missing = language_capability(
        unit,
        snapshot=new_snapshot,
        plan=PLAN,
    )
    assert _source(empty, LIB).resolved == FrozenOrderedSet()
    assert isinstance(missing.analysis, NoIndex)
    assert _source(missing, LIB).resolved is None
    assert missing.reuse is ReuseScope.RUN


def test_a_stale_index_leaves_only_navigation() -> None:
    snapshot = _snapshot(value=VALUE.replace("1", "2"))
    input_index_meta = index_meta(
        None,
        commands=PLAN.commands,
        sources=FrozenOrderedDict(
            (path, data.encode()) for path, data in SOURCE.items()
        ),
    )
    built = amend(
        input_index_meta,
        to(IndexMeta, indexers=indexer_pins(PLAN.commands)),
    )
    report = language_capability(
        _interface(snapshot, APP),
        snapshot=snapshot,
        plan=PLAN,
        evidence=BuildEvidence(index=built),
    )
    assert report.analysis == IndexBehind(paths=FrozenList((repo_path(LIB),)))
    assert _source(report, APP).resolved is None
    assert _source(report, LIB).navigation
    assert report.reuse is ReuseScope.RUN


def test_incompatible_index_commands_refuse_reuse() -> None:
    original = _snapshot()
    pins = amend(original.pins, to(Pins, index=Indexed.by(("other-indexer",))))
    snapshot = amend(
        original,
        to(
            Snapshot,
            pins=pins,
        ),
    )
    report = language_capability(
        _interface(snapshot, APP), snapshot=snapshot, plan=PLAN
    )
    assert report.analysis == IndexerMissing(commands=PLAN.commands)
    assert report.reuse is ReuseScope.RUN


def test_a_resolved_cross_language_edge_adds_the_other_analyzer() -> None:
    snapshot = _snapshot(rust_edge=Evidence.SCIP)
    report = language_capability(
        _interface(snapshot, APP), snapshot=snapshot, plan=PLAN
    )
    assert FrozenOrderedSet(report.analyzers.values()) == FrozenOrderedSet((
        SCIP_PYTHON,
        RUST_ANALYZER,
    ))
    assert Limit.CARGO_CONFIGURATION in report.limits
    assert report.reuse is ReuseScope.RUN


def _test_unit(snapshot: Snapshot) -> Unit:
    checked = _interface(snapshot, TEST).check
    return Unit(
        check=amend(
            checked,
            to(
                Check,
                reach=Recorded(),
                tool=amend(checked.tool, to(Tool, name=ToolName("pytest"))),
                invocation=Invocation(
                    arguments=FrozenList(("pytest", f"{TEST}::test_value"))
                ),
            ),
        ),
        subject=NamedTest(
            file=tracked_file(snapshot.tree, TEST), name="test_value"
        ),
    )


def _rust_repinned(snapshot: Snapshot) -> Snapshot:
    pins = amend(
        snapshot.pins,
        to(
            Pins,
            indexers=FrozenList(
                amend(pin, to(IndexerPin, version="other"))
                if pin == RUST_ANALYZER
                else pin
                for pin in snapshot.pins.indexers
            ),
        ),
    )
    return amend(
        snapshot,
        to(
            Snapshot,
            pins=pins,
        ),
    )


def test_rust_analyzer_rekeys_only_python_interfaces_with_transitive_rust_support() -> (
    None
):
    snapshot = without_names(_snapshot(rust_edge=Evidence.SCIP))
    wanted = FrozenList((
        _interface(snapshot, APP),
        _interface(snapshot, ISOLATED),
    ))
    before = unit_keys(wanted, snapshot=snapshot)
    after = unit_keys(wanted, snapshot=_rust_repinned(snapshot))
    app, test = wanted
    assert isinstance(before.get(app), str)
    assert before.get(app) != after.get(app)
    assert before.get(test) == after.get(test)


def _with_cargo_read(snapshot: Snapshot) -> Snapshot:
    manifest = repo_path("Cargo.toml")
    declarations = amend(
        NO_DECLARATIONS,
        to(
            Declarations,
            reads=FrozenOrderedDict((
                (symbol(f"{TEST}::test_value"), FrozenOrderedSet((manifest,))),
            )),
        ),
    )
    return amend(
        snapshot,
        to(
            Snapshot,
            declarations=declarations,
        ),
    )


def test_a_declared_cargo_build_input_rekeys_the_python_test_that_reads_it() -> (
    None
):
    anonymous = without_names(_snapshot())
    snapshot = _with_cargo_read(anonymous)
    test = _test_unit(snapshot)
    control = _interface(snapshot, APP)
    before = unit_keys((test, control), snapshot=snapshot)
    after = unit_keys((test, control), snapshot=_rust_repinned(snapshot))
    assert isinstance(before.get(test), str)
    assert before.get(test) != after.get(test)
    assert before.get(control) == after.get(control)


def _product(artifact: str, *, source: str, consumer: str) -> Product:
    return Product(
        producer=BuildAction(
            name=ActionName(artifact), command=FrozenList(("build", artifact))
        ),
        artifact=repo_path(artifact),
        inputs=FrozenList((repo_path(source),)),
        consumers=FrozenList((repo_path(consumer),)),
        verifies=FrozenList(),
    )


def test_a_python_check_includes_the_analyzer_behind_transitive_build_products() -> (
    None
):
    original = without_names(_snapshot())
    artifacts = FrozenOrderedDict((
        (repo_path("binding.js"), written("binding")),
        (repo_path("bridge.js"), written("bridge")),
    ))
    files = original.files | artifacts
    items = FrozenList(map(str, files))
    plan = detected(items, project=PLAN.project)
    products = FrozenList((
        _product("binding.js", source="bridge.js", consumer=APP),
        _product("bridge.js", source=RUST, consumer="binding.js"),
    ))
    tree = file_tree(FrozenList(files))
    pins = amend(
        original.pins,
        to(
            Pins,
            index=Indexed.by(plan.commands),
            indexers=indexer_pins(plan.commands),
        ),
    )
    snapshot = amend(
        original,
        to(
            Snapshot,
            files=files,
            tree=tree,
            pins=pins,
            declarations=amend(
                NO_DECLARATIONS, to(Declarations, products=products)
            ),
        ),
    )
    mixed, isolated = _interface(snapshot, APP), _interface(snapshot, ISOLATED)
    before = unit_keys((mixed, isolated), snapshot=snapshot)
    after = unit_keys((mixed, isolated), snapshot=_rust_repinned(snapshot))
    assert entry(before, mixed) != entry(after, mixed)
    assert entry(before, isolated) == entry(after, isolated)


def test_a_long_product_chain_with_a_cycle_keeps_its_source_analyzer() -> None:
    original = without_names(_snapshot())
    depth = 1103
    artifacts = FrozenOrderedDict(
        (repo_path(f"step-{step}.py"), written("VALUE = 1\n"))
        for step in range(depth)
    )
    last = _product(
        f"step-{depth - 1}.py", source=RUST, consumer=f"step-{depth - 2}.py"
    )
    products = FrozenList((
        *(
            _product(
                f"step-{step}.py",
                source=f"step-{step + 1}.py",
                consumer=APP if step == 0 else f"step-{step - 1}.py",
            )
            for step in range(depth - 1)
        ),
        amend(
            last,
            to(
                Product,
                inputs=FrozenList((*last.inputs, repo_path("step-0.py"))),
            ),
        ),
    ))
    declarations = amend(NO_DECLARATIONS, to(Declarations, products=products))
    files = original.files | artifacts
    tree = file_tree(FrozenList(files))
    snapshot = amend(
        original,
        to(
            Snapshot,
            files=files,
            tree=tree,
            declarations=declarations,
        ),
    )
    mixed, isolated = _interface(snapshot, APP), _interface(snapshot, ISOLATED)
    before = unit_keys((mixed, isolated), snapshot=snapshot)
    after = unit_keys((mixed, isolated), snapshot=_rust_repinned(snapshot))
    assert entry(before, mixed) != entry(after, mixed)
    assert entry(before, isolated) == entry(after, isolated)


def test_the_key_inputs_use_the_effective_pins_and_resolution_context() -> None:
    anonymous = without_names(_snapshot(rust_edge=Evidence.SCIP))
    snapshot = _rust_repinned(anonymous)
    unit = _interface(snapshot, APP)
    analysis = ReadAnalysis(snapshot)
    before = analysis.key((unit,))
    inputs = entry(before.plan.scopes, unit).inputs
    assert inputs.index == Indexed.by(PLAN.commands)
    assert FrozenOrderedSet(inputs.indexers) == FrozenOrderedSet((
        amend(RUST_ANALYZER, to(IndexerPin, version="other")),
        SCIP_PYTHON,
    ))
    manifest = repo_path("Cargo.toml")
    edited = amend(
        snapshot,
        to(
            Snapshot,
            files=snapshot.files
            | FrozenOrderedDict(((manifest, written("[workspace]\n")),)),
        ),
    )
    assert entry(unit_keys((unit,), snapshot=edited), unit) != entry(
        before.keys, unit
    )


def test_a_changed_analyzer_input_explains_the_affected_key_in_both_directions() -> (
    None
):
    snapshot = without_names(_snapshot(rust_edge=Evidence.SCIP))
    mixed = _interface(snapshot, APP)
    isolated = _interface(snapshot, ISOLATED)
    manifest = repo_path("Cargo.toml")
    edit = written("[workspace]\n")
    after = amend(
        snapshot,
        to(
            Snapshot,
            files=snapshot.files | FrozenOrderedDict(((manifest, edit),)),
        ),
    )
    graph = dependency_graph((mixed, isolated), snapshot=snapshot)
    [change] = _opened(snapshot).analysis.compare(
        _opened(after), units=(mixed,)
    )
    assert isinstance(change.key_change, ChangedKey)
    assert any(edge.input == manifest for edge in graph.inputs(mixed))
    assert any(edge.consumer == mixed for edge in graph.consumers(manifest))
    assert all(edge.consumer != isolated for edge in graph.consumers(manifest))
    assert change.changes is not None
    setting = entry(change.changes.analyzer_settings, manifest)
    assert setting.before == entry(snapshot.files, manifest).content
    assert setting.after == edit.content


def test_explanations_show_the_pins_used_for_each_check() -> None:
    anonymous = without_names(_snapshot(rust_edge=Evidence.SCIP))
    snapshot = _rust_repinned(anonymous)
    keys = _opened(snapshot)
    mixed = _interface(snapshot, APP)
    isolated = _interface(snapshot, ISOLATED)
    explained = keys.analysis.explain((mixed, isolated))
    assert entry(explained, isolated).pins.indexers == (SCIP_PYTHON,)
    assert FrozenOrderedSet(
        entry(explained, mixed).pins.indexers
    ) == FrozenOrderedSet((
        amend(RUST_ANALYZER, to(IndexerPin, version="other")),
        SCIP_PYTHON,
    ))


def _covered_mutant(snapshot: Snapshot) -> Unit:
    test = _test_unit(snapshot)
    return Unit(
        check=amend(test.check, to(Check, reach=Composed(by=test.check))),
        subject=Mutant(
            symbol=entry(snapshot.graph.by_id, symbol(f"{LIB}::value")),
            mutation=EveryMutation(),
        ),
    )


def test_mutation_explanations_include_build_analyzers_from_covering_tests() -> (
    None
):
    anonymous = without_names(_snapshot())
    snapshot = _with_cargo_read(anonymous)
    mutant = _covered_mutant(snapshot)
    explanation = entry(_opened(snapshot).analysis.explain((mutant,)), mutant)
    assert explanation.pins.indexers == (SCIP_PYTHON,)
    assert explanation.mutation is not None
    [candidate] = explanation.mutation.candidates.values()
    assert candidate.analyzers is not None
    report = language_capability(mutant, snapshot=snapshot, plan=PLAN)
    assert FrozenOrderedSet(report.analyzers.values()) == FrozenOrderedSet(
        candidate.analyzers.indexers
    )
    assert FrozenOrderedSet(candidate.analyzers.indexers) == FrozenOrderedSet((
        RUST_ANALYZER,
        SCIP_PYTHON,
    ))


def test_review_reports_a_changed_pin_used_only_by_a_mutation_candidate() -> (
    None
):
    anonymous = without_names(_snapshot())
    snapshot = _with_cargo_read(anonymous)
    mutant = _covered_mutant(snapshot)
    session = _opened(_rust_repinned(snapshot))
    report = verification_map(
        _opened(snapshot),
        session,
        run=MapRun(base="original", units=FrozenList((mutant,))),
    )
    [check] = report.checks
    assert check.key != check.previous_key
    assert check.changed_inputs == (
        f"Analyzer {RUST_ANALYZER} → rust-analyzer@other",
    )


def test_review_names_a_changed_analyzer_only_for_units_that_use_it() -> None:
    snapshot = without_names(_snapshot(rust_edge=Evidence.SCIP))
    mixed = _interface(snapshot, APP)
    isolated = _interface(snapshot, ISOLATED)
    session = _opened(_rust_repinned(snapshot))
    report = verification_map(
        _opened(snapshot),
        session,
        run=MapRun(base="original", units=FrozenList((mixed, isolated))),
    )
    affected, unrelated = report.checks
    assert affected.key != affected.previous_key
    change = f"Analyzer {RUST_ANALYZER} → rust-analyzer@other"
    assert affected.changed_inputs == (change,)
    assert change in summary(report)
    assert unrelated.key == unrelated.previous_key
    assert unrelated.changed_inputs == ()


def test_an_unknown_invocation_retains_analyzer_pins_for_graph_reads() -> None:
    original = without_names(_snapshot())
    commands = FrozenList(
        command.replace(RUST_SCIP, f"{RUST_SCIP} --flag")
        for command in PLAN.commands
    )
    pins = amend(original.pins, to(Pins, index=Indexed.by(commands)))
    snapshot = amend(original, to(Snapshot, pins=pins))
    unit = _interface(snapshot, APP)
    analysis = ReadAnalysis(snapshot)
    keyed = analysis.key((unit,))
    assert entry(keyed.plan.scopes, unit).inputs.index == Indexed.by(commands)
    actual = entry(keyed.keys, unit)
    assert actual != entry(unit_keys((unit,), snapshot=original), unit)
    input_unit_keys = unit_keys((unit,), snapshot=_rust_repinned(snapshot))
    assert actual != entry(input_unit_keys, unit)


def test_an_implementation_edit_preserves_only_the_interface_key() -> None:
    before = _snapshot()
    after = _snapshot(value=VALUE.replace("return 1", "return 2"))
    interface = _interface(before, APP)
    behavior = _test_unit(before)
    first = unit_keys((interface, behavior), snapshot=without_names(before))
    second = unit_keys((interface, behavior), snapshot=without_names(after))
    assert all(
        isinstance(key, str) for key in (*first.values(), *second.values())
    )
    assert second.get(interface) == first.get(interface)
    assert second.get(behavior) != first.get(behavior)
    report = language_capability(behavior, snapshot=before, plan=PLAN)
    assert report.discovery == before.collection
    assert isinstance(report.reads, FrozenList)
    assert FrozenOrderedSet(
        read.aspect for read in report.reads if isinstance(read, Read)
    ) == FrozenOrderedSet((Aspect.BODY,))
    assert Limit.RUNNER_INPUTS in report.limits
    bounded = amend(
        behavior,
        to(Unit, check=amend(behavior.check, to(Check, execution=PROFILE))),
    )
    allowed = language_capability(
        bounded, snapshot=before, plan=PLAN, enforced=(PROFILE,)
    )
    assert Limit.RUNNER_INPUTS not in allowed.limits
    assert allowed.reuse is ReuseScope.TEST


def test_import_redirection_changes_the_key_with_identical_local_signature() -> (
    None
):
    before = _snapshot()
    relocated = "lib/__init__.py"
    after = _snapshot(library=relocated)
    unit = _interface(before, APP)
    old = language_capability(unit, snapshot=before, plan=PLAN)
    new = language_capability(unit, snapshot=after, plan=PLAN)
    definition = before.graph.by_id.get(symbol("lib.py::value"))
    moved = after.graph.by_id.get(symbol("lib/__init__.py::value"))
    assert definition is not None
    assert moved is not None
    assert signature_of(definition) == signature_of(moved)
    assert FrozenOrderedSet(old.sources) == FrozenOrderedSet(
        map(repo_path, (APP, LIB))
    )
    assert FrozenOrderedSet(new.sources) == FrozenOrderedSet(
        map(repo_path, (APP, relocated))
    )
    assert _source(old, APP).imports == FrozenOrderedSet((repo_path(LIB),))
    assert _source(new, APP).imports == FrozenOrderedSet((
        repo_path(relocated),
    ))
    assert unit_keys((unit,), snapshot=before).get(unit) != unit_keys(
        (unit,), snapshot=after
    ).get(unit)


def test_an_enforced_profile_still_requires_the_resolved_language_context() -> (
    None
):
    snapshot = without_names(_snapshot(rust_edge=Evidence.SCIP))
    keys = Keys.opened(FakeApplication(snapshot=snapshot, plan=PLAN))
    assert isinstance(keys, Keys)
    base = _interface(snapshot, APP)
    unit = amend(
        base, to(Unit, check=amend(base.check, to(Check, execution=PROFILE)))
    )
    report = keys.analysis.language_capability(unit, enforced=(PROFILE,))
    assert report.reuse is ReuseScope.RUN
    assert Limit.CARGO_CONFIGURATION in report.limits
    limited = entry(keys.unit_keys((unit,), enforced=(PROFILE,)), unit)
    assert isinstance(limited, AlwaysRuns)
    assert limited.limits == report.limits
    explanation = entry(
        keys.analysis.explain((unit,), enforced=(PROFILE,)), unit
    )
    assert isinstance(explanation.key, str)
    assert explanation.execution == limited


def test_only_the_fully_resolved_check_can_use_its_static_key() -> None:
    snapshot = without_names(_snapshot())
    keys = Keys.opened(FakeApplication(snapshot=snapshot, plan=PLAN))
    assert isinstance(keys, Keys)
    base = _interface(snapshot, APP)
    unit = amend(
        base, to(Unit, check=amend(base.check, to(Check, execution=PROFILE)))
    )
    wanted = (unit,)
    assert keys.unit_keys(
        wanted, enforced=(PROFILE,)
    ) == keys.analysis.static_unit_keys(wanted)
    session = amend(
        snapshot,
        to(Snapshot, indexed_sources=FrozenOrderedSet((repo_path(APP),))),
    )
    stale = amend(
        keys,
        to(
            Keys,
            session=session,
        ),
    )
    report = stale.analysis.language_capability(unit, enforced=(PROFILE,))
    assert report.unresolved_sources == FrozenOrderedSet((repo_path(LIB),))
    blocked = entry(stale.unit_keys(wanted, enforced=(PROFILE,)), unit)
    assert isinstance(blocked, AlwaysRuns)
    assert blocked.limits == FrozenOrderedSet((Limit.SOURCE_COVERAGE,))
    assert (
        entry(
            stale.analysis.explain(wanted, enforced=(PROFILE,)), unit
        ).execution
        == blocked
    )


def test_an_unstated_invocation_cannot_authorize_reuse() -> None:
    snapshot = without_names(_snapshot())
    keys = Keys.opened(FakeApplication(snapshot=snapshot, plan=PLAN))
    assert isinstance(keys, Keys)
    base = _interface(snapshot, LIB)
    unit = amend(
        base,
        to(
            Unit,
            check=amend(
                base.check, to(Check, execution=PROFILE, invocation=Unstated())
            ),
        ),
    )
    blocked = entry(keys.unit_keys((unit,), enforced=(PROFILE,)), unit)
    assert isinstance(blocked, AlwaysRuns)
    assert blocked.limits == FrozenOrderedSet((Limit.CHECK_INVOCATION,))


def _cargo(snapshot: Snapshot) -> Unit:
    unit = _interface(snapshot, RUST)
    check = amend(
        unit.check,
        to(
            Check,
            tool=amend(unit.check.tool, to(Tool, name=ToolName("cargo"))),
            invocation=CARGO_TEST,
            reach=Local(),
        ),
    )
    return amend(
        unit,
        to(
            Unit,
            check=check,
        ),
    )


def test_a_cargo_check_cannot_reuse_local_source_inputs_alone() -> None:
    snapshot = _snapshot()
    report = language_capability(_cargo(snapshot), snapshot=snapshot, plan=PLAN)
    assert report.reuse is ReuseScope.RUN
    assert Limit.CARGO_CONFIGURATION in report.limits
    assert Limit.RUST_TOOLCHAIN_VERSION in report.limits


def test_rust_scip_links_are_available_as_navigation_without_cargo_evidence() -> (
    None
):
    snapshot = _snapshot(rust_edge=Evidence.SCIP)
    rust = symbol("src/lib.rs::add")
    edge = Edge(
        src=rust,
        dst=symbol("lib.py::value"),
        kind=EdgeKind.CALL,
        path=rust.path,
    )
    graph = amend(
        snapshot.graph,
        to(
            Graph,
            uses=((rust, edge),) ^ related(),
        ),
    )
    report = language_capability(
        _interface(snapshot, RUST),
        snapshot=amend(snapshot, to(Snapshot, graph=graph)),
        plan=PLAN,
    )
    source = _source(report, RUST)
    assert source.navigation == FrozenOrderedSet((edge,))
    assert source.resolved is None


def _discount_index() -> IndexMeta:
    input_index_meta = index_meta(
        None,
        commands=PLAN.commands,
        sources=FrozenOrderedDict(
            (path, source.encode()) for path, source in SOURCE.items()
        ),
        data=DISCOUNT_INDEX,
    )
    return amend(
        input_index_meta,
        to(IndexMeta, indexers=indexer_pins(PLAN.commands)),
    )


def _discount_build(snapshot: Snapshot) -> CargoBuild:
    [analyzer] = Indexed.by((RUST_SCIP,)).commands
    return CargoBuild(
        crate=CargoCrate(
            id=CargoPackageId("example@0.1.0"),
            name=PackageName("example"),
            version=Version("0.1.0"),
            manifest=repo_path("Cargo.toml"),
            root=repo_path(RUST),
            target_name="example",
            target_kind="lib",
        ),
        target=TargetTriple("x86_64-unknown-linux-gnu"),
        cfg=FrozenOrderedSet(('feature="discount"', "test")),
        tools=CargoTools(
            cargo="cargo 1.100.0",
            rustc="rustc 1.100.0",
            analyzer="rust-analyzer 1.100.0",
        ),
        resolution=FrozenOrderedDict((
            (
                CargoPackageId("example@0.1.0"),
                CargoPackage(
                    features=FrozenOrderedSet(("default", "discount")),
                    dependencies=FrozenOrderedSet(),
                ),
            ),
        )),
        invocation=CARGO_TEST,
        analyzer=analyzer,
        index_digest=content_digest(DISCOUNT_INDEX),
        package_tree=entry(snapshot.trees, ROOT),
    )


def test_matching_cargo_build_evidence_keeps_build_inputs_unbounded() -> None:
    snapshot = _snapshot()
    unit = _cargo(snapshot)
    built = _discount_index()
    cargo = _discount_build(snapshot)
    profiled = amend(
        unit, to(Unit, check=amend(unit.check, to(Check, execution=PROFILE)))
    )
    keys = _opened(snapshot)
    report = keys.analysis.language_capability(
        profiled, built=built, cargo=cargo, enforced=(PROFILE,)
    )
    assert report.build.cargo == cargo
    assert report.reuse is ReuseScope.RUN
    assert report.limits == FrozenOrderedSet((Limit.CARGO_BUILD_INPUTS,))


def test_cargo_build_evidence_is_specific_to_the_check_and_graph() -> None:
    snapshot = _snapshot()
    unit = _cargo(snapshot)
    built = _discount_index()
    cargo = _discount_build(snapshot)
    check = amend(
        unit.check,
        to(
            Check,
            invocation=Invocation(
                arguments=FrozenList(("cargo", "test", "--no-default-features"))
            ),
        ),
    )
    default = amend(
        unit,
        to(
            Unit,
            check=check,
        ),
    )
    wrong_invocation = language_capability(
        default,
        snapshot=snapshot,
        plan=PLAN,
        evidence=BuildEvidence(index=built, cargo=cargo),
    )
    assert wrong_invocation.build.cargo is None
    assert Limit.CARGO_CONFIGURATION in wrong_invocation.limits

    edited = amend(
        snapshot,
        to(
            Snapshot,
            files=snapshot.files
            | FrozenOrderedDict((
                (repo_path("src/macro-data.txt"), written("2")),
            )),
        ),
    )
    stale = language_capability(
        unit,
        snapshot=edited,
        plan=PLAN,
        evidence=BuildEvidence(index=built, cargo=cargo),
    )
    assert stale.build.cargo is None
    assert Limit.CARGO_CONFIGURATION in stale.limits


def test_cargo_build_evidence_matches_the_analyzer_and_index() -> None:
    snapshot = _snapshot()
    unit = _cargo(snapshot)
    built = _discount_index()
    cargo = _discount_build(snapshot)
    alternate = amend(
        cargo,
        to(
            CargoBuild,
            analyzer=Invocation(arguments=FrozenList(("other-indexer",))),
        ),
    )
    wrong_analyzer = language_capability(
        unit,
        snapshot=snapshot,
        plan=PLAN,
        evidence=BuildEvidence(index=built, cargo=alternate),
    )
    assert wrong_analyzer.build.cargo is None
    assert Limit.RUST_TOOLCHAIN_VERSION in wrong_analyzer.limits

    new_cargo = amend(
        cargo,
        to(
            CargoBuild,
            index_digest=content_digest(b"SCIP index without discount"),
        ),
    )
    changed_index = language_capability(
        unit,
        snapshot=snapshot,
        plan=PLAN,
        evidence=BuildEvidence(
            index=built,
            cargo=new_cargo,
        ),
    )
    assert changed_index.build.cargo is None
    absent_index = language_capability(
        unit,
        snapshot=snapshot,
        plan=PLAN,
        evidence=BuildEvidence(
            index=amend(built, to(IndexMeta, data=None)),
            cargo=amend(cargo, to(CargoBuild, index_digest=None)),
        ),
    )
    assert absent_index.build.cargo is None
