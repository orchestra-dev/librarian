from dataclasses import replace
from pathlib import Path
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core.capabilities import Limit, ReuseScope, language_capability
from librarian.core.cargo import (
    CargoBuild,
    CargoCrate,
    CargoPackage,
    CargoPackageId,
    CargoTools,
    TargetTriple,
)
from librarian.core.digests import content_digest
from librarian.core.edges import Edge, EdgeKind, Evidence, Site
from librarian.core.holds import Aspect, Read
from librarian.core.imports import imported_paths, resolved
from librarian.core.indexers import (
    RUST_ANALYZER,
    RUST_SCIP,
    SCIP_PYTHON,
    detected,
    rust_source_version,
)
from librarian.core.keys import (
    IndexBehind,
    Indexed,
    IndexerMissing,
    Invocation,
    NoIndex,
    Snapshot,
    Version,
    without_names,
)
from librarian.core.packages import NO_PACKAGES, PackageName
from librarian.core.reaches import unit_keys
from librarian.core.scip import IndexRevision, index_meta
from librarian.core.selection import Graph, import_graph
from librarian.core.symbols import extract, signature_of
from librarian.core.tree import ROOT, file_tree
from librarian.core.units import (
    Check,
    InFile,
    Interface,
    Local,
    NamedTest,
    Recorded,
    RuleId,
    RuleTool,
    Tool,
    ToolName,
    Unit,
)
from librarian.shell.interfaces.library import Keys
from tests.fakes import FakeApplication, FakeOpener
from tests.support import (
    PINS,
    entry,
    repo_path,
    source_of,
    symbol,
    tracked_file,
    written,
)
lazy from librarian.core.capabilities import LanguageCapability, SourceEvidence
lazy from librarian.core.imports import FileImport
lazy from librarian.core.scip import IndexMeta

APP: Final = "app.py"
LIB: Final = "lib.py"
TEST: Final = "tests/test_lib.py"
RUST: Final = "src/lib.rs"
CARGO_TEST: Final = Invocation(
    arguments=FrozenList(("cargo", "test", "--features", "discount"))
)
DISCOUNT_INDEX: Final = content_digest(b"discounted SCIP index")
VALUE: Final = "def value() -> int:\n    return 1\n"
SOURCE: Final = FrozenOrderedDict((
    (APP, "from lib import value\ndef use() -> int:\n    return value()\n"),
    (LIB, VALUE),
    (
        TEST,
        "from lib import value\ndef test_value():\n    assert value() == 1\n",
    ),
    (RUST, "pub fn add() -> i32 { 1 }\n"),
    ("Cargo.toml", "[package]\nname = 'example'\n"),
))
PLAN: Final = detected(FrozenList(SOURCE), project="example")


def _imports(texts: OrderedMapping[str, str]) -> OrderedSequence[FileImport]:
    return FrozenList(
        resolved(
            (
                row
                for path, text in texts.items()
                if path != "Cargo.toml"
                for row in imported_paths(source_of(path, source=text.encode()))
            ),
            files=texts,
            packages=NO_PACKAGES,
        ).files
    )


def _source(report: LanguageCapability, path: str) -> SourceEvidence:
    found = report.sources.get(repo_path(path))
    assert found is not None
    return found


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
    tree = file_tree(FrozenList(map(repo_path, texts)))
    return Snapshot(
        tree=tree,
        files=FrozenOrderedDict(
            (repo_path(path), written(data)) for path, data in texts.items()
        ),
        graph=Graph.of(
            import_graph(_imports(texts), tree=tree),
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
                    src=symbol("app.py::use"),
                    dst=symbol("src/lib.rs::add"),
                    kind=EdgeKind.CALL,
                    path=repo_path(APP),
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
        pins=replace(PINS, index=Indexed.by(PLAN.commands)),
        indexed_sources=FrozenOrderedSet(
            map(repo_path, (APP, library, RUST, TEST))
        ),
    )


def _interface(snapshot: Snapshot, path: str) -> Unit:
    return Unit(
        check=Check(
            tool=Tool(name=ToolName("checker"), version=Version("1")),
            rule=RuleTool(id=RuleId("checker")),
            config=FrozenList(),
            reach=Interface(),
            invocation=Invocation(arguments=FrozenList(("checker", path))),
        ),
        subject=InFile(file=tracked_file(snapshot.tree, path)),
    )


def test_python_interface_reports_the_analyzer_for_its_resolved_support() -> (
    None
):
    snapshot = _snapshot()
    keys = Keys.at(
        Path("/example"),
        open_application=FakeOpener(
            application=FakeApplication(snapshot=snapshot, plan=PLAN)
        ),
    )
    assert isinstance(keys, Keys)
    report = keys.language_capability(_interface(snapshot, APP))
    assert report.reuse is ReuseScope.FILE
    assert FrozenOrderedSet(report.analyzers.values()) == FrozenOrderedSet((
        SCIP_PYTHON,
    ))
    assert FrozenOrderedSet(report.sources) == FrozenOrderedSet(
        map(repo_path, (APP, LIB))
    )
    assert FrozenOrderedSet(
        edge.evidence for edge in _source(report, APP).navigation
    ) == FrozenOrderedSet((Evidence.NAME,))


def test_rust_navigation_and_local_inputs_do_not_establish_cargo_resolution() -> (
    None
):
    snapshot = _snapshot()
    unit = _interface(snapshot, RUST)
    report = language_capability(unit, snapshot=snapshot, plan=PLAN)
    local = replace(unit, check=replace(unit.check, reach=Local()))
    assert report.reuse is ReuseScope.RUN
    assert Limit.CARGO_CONFIGURATION in report.limits
    assert FrozenOrderedSet(report.analyzers.values()) == FrozenOrderedSet((
        RUST_ANALYZER,
    ))
    assert (
        language_capability(local, snapshot=snapshot, plan=PLAN).reuse
        is ReuseScope.FILE
    )


def test_missing_index_and_known_empty_links_have_distinct_coverage() -> None:
    snapshot = _snapshot()
    unit = _interface(snapshot, LIB)
    empty = language_capability(unit, snapshot=snapshot, plan=PLAN)
    missing = language_capability(
        unit,
        snapshot=replace(
            snapshot, pins=replace(snapshot.pins, index=NoIndex())
        ),
        plan=PLAN,
    )
    assert _source(empty, LIB).resolved == FrozenOrderedSet()
    assert isinstance(missing.analysis, NoIndex)
    assert _source(missing, LIB).resolved is None
    assert missing.reuse is ReuseScope.RUN


def test_a_stale_index_leaves_only_navigation() -> None:
    snapshot = _snapshot(value=VALUE.replace("1", "2"))
    built = index_meta(
        None,
        commands=PLAN.commands,
        sources=FrozenOrderedDict(
            (path, data.encode()) for path, data in SOURCE.items()
        ),
        rust_source_version=rust_source_version(PLAN.commands),
    )
    report = language_capability(
        _interface(snapshot, APP), snapshot=snapshot, plan=PLAN, built=built
    )
    assert report.analysis == IndexBehind(paths=FrozenList((repo_path(LIB),)))
    assert _source(report, APP).resolved is None
    assert _source(report, APP).navigation
    assert report.reuse is ReuseScope.RUN


def test_incompatible_index_commands_refuse_reuse() -> None:
    original = _snapshot()
    snapshot = replace(
        original,
        pins=replace(original.pins, index=Indexed.by(("other-indexer",))),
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
        check=replace(
            checked,
            reach=Recorded(),
            tool=replace(checked.tool, name=ToolName("pytest")),
            invocation=Invocation(
                arguments=FrozenList(("pytest", f"{TEST}::test_value"))
            ),
        ),
        subject=NamedTest(
            file=tracked_file(snapshot.tree, TEST), name="test_value"
        ),
    )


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


def _cargo(snapshot: Snapshot) -> Unit:
    unit = _interface(snapshot, RUST)
    return replace(
        unit,
        check=replace(
            unit.check,
            tool=replace(unit.check.tool, name=ToolName("cargo")),
            invocation=CARGO_TEST,
            reach=Local(),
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
    graph = replace(
        snapshot.graph,
        uses=FrozenOrderedDict(((rust, FrozenOrderedSet((edge,))),)),
    )
    report = language_capability(
        _interface(snapshot, RUST),
        snapshot=replace(snapshot, graph=graph),
        plan=PLAN,
    )
    source = _source(report, RUST)
    assert source.navigation == FrozenOrderedSet((edge,))
    assert source.resolved is None


def _discount_index() -> IndexMeta:
    return replace(
        index_meta(
            None,
            commands=PLAN.commands,
            sources=FrozenOrderedDict(
                (path, source.encode()) for path, source in SOURCE.items()
            ),
            rust_source_version=rust_source_version(PLAN.commands),
        ),
        revision=IndexRevision(
            context=content_digest(b"discount"),
            interfaces=FrozenOrderedDict(),
            settings=FrozenOrderedDict(),
            data=DISCOUNT_INDEX,
        ),
    )


def _discount_build(snapshot: Snapshot) -> CargoBuild:
    (analyzer,) = Indexed.by((RUST_SCIP,)).commands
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
        index_digest=DISCOUNT_INDEX,
        package_tree=entry(snapshot.trees, ROOT),
    )


def test_matching_cargo_build_evidence_keeps_build_inputs_unbounded() -> None:
    snapshot = _snapshot()
    unit = _cargo(snapshot)
    built = _discount_index()
    cargo = _discount_build(snapshot)
    report = language_capability(
        unit, snapshot=snapshot, plan=PLAN, built=built, cargo=cargo
    )
    assert report.build.cargo == cargo
    assert report.reuse is ReuseScope.RUN
    assert report.limits == FrozenOrderedSet((Limit.CARGO_BUILD_INPUTS,))


def test_cargo_build_evidence_is_specific_to_the_check_and_graph() -> None:
    snapshot = _snapshot()
    unit = _cargo(snapshot)
    built = _discount_index()
    cargo = _discount_build(snapshot)
    default = replace(
        unit,
        check=replace(
            unit.check,
            invocation=Invocation(
                arguments=FrozenList(("cargo", "test", "--no-default-features"))
            ),
        ),
    )
    wrong_invocation = language_capability(
        default, snapshot=snapshot, plan=PLAN, built=built, cargo=cargo
    )
    assert wrong_invocation.build.cargo is None
    assert Limit.CARGO_CONFIGURATION in wrong_invocation.limits

    edited = replace(
        snapshot,
        files=snapshot.files
        | FrozenOrderedDict(((repo_path("src/macro-data.txt"), written("2")),)),
    )
    stale = language_capability(
        unit, snapshot=edited, plan=PLAN, built=built, cargo=cargo
    )
    assert stale.build.cargo is None
    assert Limit.CARGO_CONFIGURATION in stale.limits

    alternate = replace(
        cargo, analyzer=Invocation(arguments=FrozenList(("other-indexer",)))
    )
    wrong_analyzer = language_capability(
        unit, snapshot=snapshot, plan=PLAN, built=built, cargo=alternate
    )
    assert wrong_analyzer.build.cargo is None
    assert Limit.RUST_TOOLCHAIN_VERSION in wrong_analyzer.limits

    changed_index = language_capability(
        unit,
        snapshot=snapshot,
        plan=PLAN,
        built=built,
        cargo=replace(
            cargo, index_digest=content_digest(b"SCIP index without discount")
        ),
    )
    assert changed_index.build.cargo is None
