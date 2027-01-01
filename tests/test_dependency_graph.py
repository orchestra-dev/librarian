from pathlib import Path
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core import units
from librarian.core.agents import AgentName
from librarian.core.capabilities import language_capability
from librarian.core.declarations import Declarations, Limit
from librarian.core.dependency_graph import (
    Annotations,
    AspectLink,
    DependencyGraph,
    DependencyKind,
    Direction,
    Execution,
    KeyInput,
    LookupLink,
    Resolution,
    Unresolved,
    dependency_graph,
)
from librarian.core.edges import Edge, EdgeKind, Evidence, Site
from librarian.core.explanations import (
    CheckExplanation,
    explained,
    explaining,
    support_changes,
)
from librarian.core.holds import (
    Agent,
    Aspect,
    Claim,
    Commit,
    Hold,
    HoldId,
    Read,
    Stated,
    fingerprint,
)
from librarian.core.indexers import detected, indexer_pins
from librarian.core.keys import Indexed, Pins, Snapshot, Version
from librarian.core.lockfiles import Configs
from librarian.core.outcomes import Observed, Passed
from librarian.core.probes import Beside, Listing, Probe
from librarian.core.recordings import CaseRecording, ModuleRecording, Recording
from librarian.core.selection import Exactly, Graph, Settings
from librarian.core.settings import KeyPath, Setting, config_settings, key_path
from librarian.core.symbols import TOPLEVEL, SymbolId, extract
from librarian.core.tree import File, Segment, file_tree
from librarian.core.units import (
    Check,
    Recorded,
    RuleId,
    RuleTool,
    Tool,
    ToolName,
    Unit,
)
from librarian.shell.manifests import read_config, read_declarations
from tests.support import PINS, entry, repo_path, symbol, written
lazy from librarian.core.explanations import ReferenceChanges

PROJECT: Final = "pyproject.toml"
LOCK: Final = "uv.lock"
CHECKS: Final = "checks.toml"
TESTS: Final = "tests/test_billing.py"
SOURCE: Final = "shop/billing.py"
RATES: Final = "shop/rates.json"
TEST: Final = symbol(f"{TESTS}::test_total")
FIXTURE: Final = symbol(f"{SOURCE}::fixture")
GUESSED: Final = symbol(f"{SOURCE}::other")
TEST_SOURCES: Final = FrozenOrderedDict[str, str]((
    (TESTS, "def test_total():\n    return fixture()\n"),
    (SOURCE, "def fixture():\n    return 5\n\ndef other():\n    return 1\n"),
    (PROJECT, "[tool.pytest]\naddopts = ['-q']\n"),
    (LOCK, "[[package]]\nname = 'pytest'\nversion = '9.0.0'\n"),
    (RATES, "{}"),
))
NO_EDGES: Final = FrozenList[Edge]()


def _snapshot(
    sources: OrderedMapping[str, str],
    *,
    edges: OrderedSequence[Edge] = NO_EDGES,
) -> Snapshot:
    tree = file_tree(FrozenList(repo_path(text) for text in sources))
    files = FrozenOrderedDict(
        (repo_path(path), written(text)) for path, text in sources.items()
    )
    settings = (
        (path, digest, entry(sources, str(path)))
        for path, digest in files.items()
        if str(path) in {PROJECT, CHECKS, LOCK}
    )
    values = (
        (path, digest, read_config(path, text=text))
        for path, digest, text in settings
    )
    configs = Configs.of(
        FrozenOrderedDict(
            (
                path,
                config_settings(
                    value,
                    content=digest.content,
                ),
            )
            for path, digest, value in values
        )
    )
    config = read_config(repo_path(PROJECT), text=entry(sources, PROJECT))
    declarations = read_declarations(config)
    assert isinstance(declarations, Declarations)
    return Snapshot(
        tree=tree,
        files=files,
        graph=Graph.of(
            symbols=FrozenList(
                found
                for path, text in sources.items()
                if path.endswith(".py")
                for found in extract(
                    repo_path(path), source=text.encode()
                ).values()
            ),
            edges=edges,
            configs=configs,
        ),
        pins=PINS,
        declarations=declarations,
    )


def _case(snapshot: Snapshot) -> Unit:
    test = entry(snapshot.graph.by_id, TEST)
    file = snapshot.tree.file(repo_path(PROJECT))
    assert isinstance(file, File)
    setting = key_path("tool.pytest.addopts")
    assert isinstance(setting, KeyPath)
    return Unit(
        check=Check(
            tool=Tool(name=ToolName("pytest"), version=Version("9.0.0")),
            rule=RuleTool(id=RuleId("pytest")),
            config=FrozenList((
                Settings(of=Exactly(file=file), under=setting),
            )),
            reach=Recorded(),
        ),
        subject=units.TestCase(test=test, case=None),
    )


def test_a_check_names_its_selected_setting_and_lock_entry() -> None:
    snapshot = _snapshot(TEST_SOURCES)
    unit = _case(snapshot)
    graph = dependency_graph((unit,), snapshot=snapshot)
    entries = FrozenOrderedSet(
        (str(edge.input), edge.kind, edge.aspect)
        for edge in graph.inputs(unit)
        if isinstance(edge.input, Setting)
        and isinstance(edge.evidence, KeyInput)
    )
    assert entries == FrozenOrderedSet((
        (
            "pyproject.toml::tool.pytest.addopts",
            DependencyKind.READ,
            Aspect.BODY,
        ),
        ("uv.lock::package[pytest].name", DependencyKind.LOCK, Aspect.BODY),
        ("uv.lock::package[pytest].version", DependencyKind.LOCK, Aspect.BODY),
    ))


def test_python_analyzer_reads_only_the_resolution_settings_of_the_manifest() -> (
    None
):
    text = entry(TEST_SOURCES, PROJECT) + "[project]\nname = 'shop'\n"
    sources = TEST_SOURCES | FrozenOrderedDict(((PROJECT, text),))
    plan = detected(FrozenList(sources), project="shop")
    pins = amend(
        PINS,
        to(
            Pins,
            index=Indexed.by(plan.commands),
            indexers=indexer_pins(plan.commands),
        ),
    )
    indexed_sources = FrozenOrderedSet(map(repo_path, (TESTS, SOURCE)))
    snapshot = amend(
        _snapshot(sources),
        to(
            Snapshot,
            pins=pins,
            indexed_sources=indexed_sources,
        ),
    )
    unit = _case(snapshot)
    graph = dependency_graph((unit,), snapshot=snapshot)
    assert isinstance(graph.keys.get(unit), str)
    assert FrozenOrderedSet(
        str(edge.input)
        for edge in graph.inputs(unit)
        if edge.relationship
        == AspectLink(kind=DependencyKind.ANALYZER_SETTING, aspect=Aspect.BODY)
    ) == FrozenOrderedSet(("pyproject.toml::project.name",))


def test_discovery_paths_keep_both_reasons_for_the_same_lookup() -> None:
    snapshot = _snapshot(TEST_SOURCES)
    case = _case(snapshot)
    listing = Listing(directory=TEST.path.parent)
    beside = Beside(name=Segment("test_billing.py"))
    tool = amend(case.check.tool, to(Tool, scans=FrozenList((listing, beside))))
    unit = amend(case, to(Unit, check=amend(case.check, to(Check, tool=tool))))
    graph = dependency_graph((unit,), snapshot=snapshot)
    links = graph.inputs(unit) & graph.consumers(TEST.path)
    evidence = FrozenOrderedSet(
        edge.evidence
        for edge in links
        if isinstance(edge.relationship, LookupLink)
        and isinstance(edge.evidence, KeyInput)
    )
    assert FrozenOrderedSet(
        found.request for found in evidence
    ) == FrozenOrderedSet((
        listing,
        Probe(paths=FrozenOrderedSet((TEST.path,))),
    ))
    assert len(FrozenOrderedSet(found.digest for found in evidence)) == 1


def test_a_check_can_read_the_source_position_of_its_test() -> None:
    snapshot = amend(
        _snapshot(TEST_SOURCES),
        to(Snapshot, position_readers=FrozenOrderedSet((TEST,))),
    )
    unit = _case(snapshot)
    graph = dependency_graph((unit,), snapshot=snapshot)
    assert any(
        edge.consumer == unit
        and edge.relationship
        == AspectLink(kind=DependencyKind.POSITION, aspect=Aspect.BODY)
        and isinstance(edge.evidence, KeyInput)
        for edge in graph.consumers(TEST)
    )


def test_a_guessed_call_is_navigable_without_entering_the_check_support() -> (
    None
):
    fixture = Edge(
        src=TEST,
        dst=FIXTURE,
        kind=EdgeKind.CALL,
        path=TEST.path,
        evidence=Evidence.FIXTURE,
        site=Site.BODY,
    )
    guess = Edge(
        src=TEST,
        dst=GUESSED,
        kind=EdgeKind.CALL,
        path=TEST.path,
        evidence=Evidence.NAME,
        site=Site.BODY,
    )
    snapshot = _snapshot(TEST_SOURCES, edges=FrozenList((fixture, guess)))
    unit = _case(snapshot)
    graph = dependency_graph((unit,), snapshot=snapshot)
    assert FrozenOrderedSet(
        (edge.evidence, edge.resolution, edge.aspect)
        for edge in graph.inputs(TEST)
        if isinstance(edge.evidence, Edge)
    ) == FrozenOrderedSet((
        (fixture, Resolution.RESOLVED, Aspect.BODY),
        (guess, Resolution.UNRESOLVED, Aspect.BODY),
    ))
    assert FrozenOrderedSet(
        edge.input
        for edge in graph.inputs(unit)
        if isinstance(edge.input, SymbolId) and edge.input.qualname != TOPLEVEL
    ) == FrozenOrderedSet((TEST, FIXTURE))


def test_an_unreusable_check_names_its_refusal() -> None:
    sources = TEST_SOURCES | FrozenOrderedDict((
        (
            PROJECT,
            '[tool.librarian]\nalways = ["tests/test_billing.py::test_total"]\n',
        ),
    ))
    snapshot = _snapshot(sources)
    unit = _case(snapshot)
    graph = dependency_graph((unit,), snapshot=snapshot)
    reason = entry(graph.keys, unit)
    assert not isinstance(reason, str)
    unresolved = Unresolved(reason=reason)
    assert any(
        edge.input == unresolved and edge.resolution is Resolution.UNRESOLVED
        for edge in graph.inputs(unit)
    )
    assert any(edge.consumer == unit for edge in graph.consumers(unresolved))


def test_a_malformed_product_declaration_leaves_unit_support_available() -> (
    None
):
    snapshot = _snapshot(TEST_SOURCES)
    unit = _case(snapshot)
    before = dependency_graph((unit,), snapshot=snapshot)
    setting = entry(TEST_SOURCES, PROJECT)
    broken = f"{setting}\n[tool.librarian-products]\nbundle = true\n"
    sources = TEST_SOURCES | FrozenOrderedDict(((PROJECT, broken),))
    after = dependency_graph((unit,), snapshot=_snapshot(sources))
    assert after.keys == before.keys
    assert after.declaration_error is not None
    assert after.declaration_error.section == "tool.librarian-products"


def _annotations(
    unit: Unit,
    *,
    graph: DependencyGraph,
    snapshot: Snapshot,
) -> Annotations:
    key = entry(graph.keys, unit)
    digest = snapshot.content(TEST.path)
    file = snapshot.tree.file(repo_path(RATES))
    assert isinstance(key, str)
    assert digest is not None
    assert isinstance(file, File)
    commit = Commit("baseline")
    claim = Claim(
        holder=Agent(name=AgentName("jim")),
        writes=FrozenList(),
        reads=FrozenList((
            Read(selection=Exactly(file=file), aspect=Aspect.BODY),
        )),
        intent=Stated(text="hold rates"),
    )
    return Annotations(
        outcomes=FrozenOrderedDict((
            (key, Observed(outcome=Passed(), commit=commit)),
        )),
        holds=FrozenList((
            Hold(
                id=HoldId(1),
                claim=claim,
                fingerprint=fingerprint(claim, snapshot=snapshot),
                base=commit,
            ),
        )),
        recordings=FrozenList((
            Recording(
                test=TEST.path,
                content=digest,
                commit=commit,
                module=ModuleRecording(
                    path=TEST.path,
                    body=digest,
                    opened=FrozenOrderedSet(),
                    symbols=FrozenOrderedSet(),
                ),
                cases=FrozenList((
                    CaseRecording(
                        test=TEST,
                        case=None,
                        body=digest,
                        opened=FrozenOrderedSet((file.path,)),
                        symbols=FrozenOrderedSet(),
                    ),
                )),
            ),
        )),
    )


def test_outcomes_holds_and_opened_paths_leave_static_keys_and_hold_fingerprints_alone() -> (
    None
):
    snapshot = _snapshot(TEST_SOURCES)
    unit = _case(snapshot)
    bare = dependency_graph((unit,), snapshot=snapshot)
    annotations = _annotations(unit, graph=bare, snapshot=snapshot)
    graph = dependency_graph(
        (unit,), snapshot=snapshot, annotations=annotations
    )
    assert graph.keyed == bare.keyed
    assert graph.annotations == annotations
    assert all(
        hold.fingerprint == fingerprint(hold.claim, snapshot=snapshot)
        for hold in graph.annotations.holds
    )
    assert FrozenOrderedSet(
        (edge.consumer, edge.kind) for edge in graph.consumers(repo_path(RATES))
    ) == FrozenOrderedSet((
        (TEST, DependencyKind.OBSERVED_READ),
        (HoldId(1), DependencyKind.HOLD_READ),
    ))
    assert any(
        edge.evidence == Execution(commit=Commit("baseline"), case=None)
        for edge in graph.inputs(TEST)
    )


def _viewer_sources() -> FrozenOrderedDict[str, str]:
    root = Path(__file__).parent.parent
    return FrozenOrderedDict[str, str](
        (path, (root / path).read_text())
        for path in (
            PROJECT,
            CHECKS,
            LOCK,
            ".python-version",
            "viewer/src/main.ts",
            "viewer/package.json",
            "viewer/package-lock.json",
            "tools/build_viewer/program.py",
            "src/librarian/shell/runtime.py",
            "src/librarian/shell/interfaces/map/render.py",
        )
    ) | FrozenOrderedDict((
        ("src/librarian/shell/interfaces/map/viewer.js.gz", "generated"),
    ))


def test_the_viewer_bundle_connects_its_typescript_source_renderer_and_freshness_check() -> (
    None
):
    snapshot = _snapshot(_viewer_sources())
    graph = dependency_graph((), snapshot=snapshot)
    source = repo_path("viewer/src/main.ts")
    asset = repo_path("src/librarian/shell/interfaces/map/viewer.js.gz")
    renderer = symbol("src/librarian/shell/interfaces/map/render.py::page")
    incoming = FrozenList(graph.walk(source, direction=Direction.CONSUMERS))
    assert any(
        edge.consumer == renderer
        and edge.relationship
        == AspectLink(kind=DependencyKind.CONSUMES, aspect=Aspect.BODY)
        for edge in incoming
    )
    assert any(
        str(edge.consumer) == "checks.toml::check[map-viewer].command"
        and edge.relationship
        == AspectLink(kind=DependencyKind.VERIFIES, aspect=Aspect.BODY)
        and edge.resolution is Resolution.RESOLVED
        for edge in incoming
    )
    assert any(
        edge.consumer == asset
        and edge.relationship
        == AspectLink(kind=DependencyKind.PRODUCED_BY, aspect=Aspect.BODY)
        for edge in incoming
    )
    assert any(
        edge.input == source
        and edge.relationship
        == AspectLink(kind=DependencyKind.BUILD_INPUT, aspect=Aspect.BODY)
        for edge in graph.walk(renderer, direction=Direction.INPUTS)
    )


def test_a_missing_verification_setting_keeps_its_declared_relationship() -> (
    None
):
    sources = FrozenOrderedDict(
        (path, text)
        for path, text in _viewer_sources().items()
        if path != CHECKS
    )
    graph = dependency_graph((), snapshot=_snapshot(sources))
    asset = repo_path("src/librarian/shell/interfaces/map/viewer.js.gz")
    assert FrozenOrderedSet(
        (str(edge.consumer), edge.resolution)
        for edge in graph.consumers(asset)
        if edge.relationship
        == AspectLink(kind=DependencyKind.VERIFIES, aspect=Aspect.BODY)
    ) == FrozenOrderedSet((
        ("checks.toml::check[map-viewer].command", Resolution.UNRESOLVED),
    ))


def _recursive_call(target: SymbolId) -> Snapshot:
    return _snapshot(
        TEST_SOURCES,
        edges=FrozenList(
            Edge(src=owner, dst=callee, path=owner.path, kind=EdgeKind.CALL)
            for owner, callee in (
                (TEST, target),
                (FIXTURE, GUESSED),
                (GUESSED, FIXTURE),
            )
        ),
    )


def _redirect(
    unit: Unit,
    *,
    before: Snapshot,
    after: Snapshot,
) -> ReferenceChanges:
    def explanation(snapshot: Snapshot) -> CheckExplanation:
        plan = explaining((unit,), snapshot=snapshot)
        results = explained(
            plan,
            noted=FrozenOrderedDict(),
            rejected=FrozenOrderedSet(),
            blocked=FrozenOrderedDict(),
        )
        return entry(results, unit)

    changes = support_changes(explanation(before), explanation(after))
    assert changes is not None
    assert not changes.reads
    [redirect] = changes.references.values()
    return redirect


def test_redirecting_a_call_inside_one_recursive_group_rekeys_the_caller() -> (
    None
):
    before = _recursive_call(FIXTURE)
    after = _recursive_call(GUESSED)
    unit = _case(before)
    first = dependency_graph((unit,), snapshot=before)
    last = dependency_graph((unit,), snapshot=after)
    assert entry(first.keys, unit) != entry(last.keys, unit)
    assert first.consumers(FIXTURE) != last.consumers(FIXTURE)
    redirect = _redirect(unit, before=before, after=after)
    assert redirect.starts.before == redirect.starts.after
    calls = entry(redirect.targets, TEST)
    assert calls.before is not None
    assert calls.after is not None
    assert calls.before - calls.after == FrozenOrderedSet((FIXTURE,))
    assert calls.after - calls.before == FrozenOrderedSet((GUESSED,))


def test_a_rule_reports_a_new_entry_to_the_same_recursive_group() -> None:
    before = _recursive_call(FIXTURE)
    after = _recursive_call(GUESSED)
    check = amend(
        _case(before).check,
        to(
            Check,
            rule=units.RuleCode(symbol=entry(before.graph.by_id, TEST)),
            reach=units.Local(),
        ),
    )
    unit = Unit(check=check, subject=units.Whole())
    redirect = _redirect(unit, before=before, after=after)
    assert not redirect.targets
    assert redirect.starts.before == FrozenOrderedSet((FIXTURE,))
    assert redirect.starts.after == FrozenOrderedSet((GUESSED,))


def _inspecting(snapshot: Snapshot, path_text: str) -> Unit:
    file = snapshot.tree.file(repo_path(path_text))
    assert isinstance(file, File)
    return Unit(
        check=Check(
            tool=Tool(name=ToolName("checker"), version=Version("1")),
            rule=RuleTool(id=RuleId("checker")),
            config=FrozenList(),
            reach=units.Interface(),
        ),
        subject=units.InFile(file=file),
    )


def test_a_parsed_lock_file_is_resolved_without_a_language_index() -> None:
    snapshot = _snapshot(TEST_SOURCES)
    locked = language_capability(_inspecting(snapshot, LOCK), snapshot=snapshot)
    data = language_capability(_inspecting(snapshot, RATES), snapshot=snapshot)
    assert Limit.LANGUAGE_RESOLUTION not in locked.limits
    assert not locked.unresolved_sources
    assert Limit.LANGUAGE_RESOLUTION in data.limits
    assert data.unresolved_sources == FrozenOrderedSet((repo_path(RATES),))
