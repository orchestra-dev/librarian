from dataclasses import replace
from pathlib import Path
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core.capabilities import ReuseScope, language_capability
from librarian.core.declarations import AlwaysRuns, Limit
from librarian.core.dependency_graph import dependency_graph
from librarian.core.edges import Edge, EdgeKind, Evidence, Site
from librarian.core.hermetic import FixedInput, InputEffect, RunnerProfile
from librarian.core.holds import Aspect, Read
from librarian.core.imports import imported_paths, resolved
from librarian.core.indexers import (
    RUST_ANALYZER,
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
from librarian.core.packages import NO_PACKAGES
from librarian.core.reaches import unit_keys
from librarian.core.scip import index_meta
from librarian.core.selection import Graph, import_graph
from librarian.core.symbols import extract, signature_of
from librarian.core.tree import file_tree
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
    Unstated,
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

APP: Final = "app.py"
LIB: Final = "lib.py"
TEST: Final = "tests/test_lib.py"
RUST: Final = "src/lib.rs"
VALUE: Final = "def value() -> int:\n    return 1\n"
PROFILE: Final = RunnerProfile(
    recipe=repo_path("runner.toml"),
    inputs=FrozenOrderedDict((effect, FixedInput()) for effect in InputEffect),
)
SOURCE: Final = FrozenOrderedDict((
    ("runner.toml", "runner = 'isolated'\n"),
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
                if not path.endswith(".toml")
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
    snapshot = without_names(_snapshot())
    keys = Keys.at(
        Path("/example"),
        open_application=FakeOpener(
            application=FakeApplication(snapshot=snapshot, plan=PLAN)
        ),
    )
    assert isinstance(keys, Keys)
    unit = _interface(snapshot, APP)
    profiled = replace(unit, check=replace(unit.check, execution=PROFILE))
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
        edge.evidence for edge in _source(report, APP).navigation
    ) == FrozenOrderedSet((Evidence.NAME,))


def test_an_adapter_cannot_turn_a_name_match_into_an_input_on_open_or_refresh() -> (
    None
):
    raw = _snapshot()
    unit = _interface(raw, APP)
    profiled = replace(unit, check=replace(unit.check, execution=PROFILE))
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
        (detail,) = session.analysis.explain(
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
    local = replace(
        unit, check=replace(unit.check, reach=Local(), execution=PROFILE)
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
    bounded = replace(
        behavior, check=replace(behavior.check, execution=PROFILE)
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
    unit = replace(base, check=replace(base.check, execution=PROFILE))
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
    unit = replace(base, check=replace(base.check, execution=PROFILE))
    wanted = (unit,)
    assert keys.unit_keys(
        wanted, enforced=(PROFILE,)
    ) == keys.analysis.static_unit_keys(wanted)
    stale = replace(
        keys,
        session=replace(
            snapshot, indexed_sources=FrozenOrderedSet((repo_path(APP),))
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
    unit = replace(
        base,
        check=replace(base.check, execution=PROFILE, invocation=Unstated()),
    )
    blocked = entry(keys.unit_keys((unit,), enforced=(PROFILE,)), unit)
    assert isinstance(blocked, AlwaysRuns)
    assert blocked.limits == FrozenOrderedSet((Limit.CHECK_INVOCATION,))
