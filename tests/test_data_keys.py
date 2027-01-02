from typing import Final

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.record import amend, to

from librarian.core import units
from librarian.core.declarations import (
    NO_DECLARATIONS,
    AlwaysRuns,
    Declarations,
    Misdeclared,
)
from librarian.core.declared_reads import Reach, misdeclared
from librarian.core.dependency_graph import (
    AspectLink,
    DependencyKind,
    LookupLink,
    dependency_graph,
)
from librarian.core.edges import Edge, EdgeKind
from librarian.core.holds import Aspect
from librarian.core.keys import Snapshot, Version
from librarian.core.names import name_facts
from librarian.core.probes import Presence, Probe
from librarian.core.reaches import ReadAnalysis, candidates, keying
from librarian.core.selection import Graph, import_graph
from librarian.core.symbols import extract
from librarian.core.tree import file_tree
from librarian.core.units import (
    Check,
    Composed,
    EveryMutation,
    Mutant,
    Tool,
    ToolName,
    Unit,
)
from librarian.shell.manifests import read_config, read_declarations
from tests.support import (
    PINS,
    PYTEST,
    entry,
    repo_path,
    source_of,
    symbol,
    unit_keys,
    written,
)
lazy from librarian.core.reaches import UnitKey

LOAD: Final = "pkg/load.py"
WORKER: Final = "pkg/worker.py"
TESTS: Final = "tests/test_load.py"
RATES: Final = "tests/fixtures/rates.json"
OTHER: Final = "tests/fixtures/other.json"
LOAD_TEXT: Final = """def rates():
    return "tests/fixtures/rates.json"


def listing():
    return "tests/fixtures"


def spawn():
    return "worker"
"""
TESTS_TEXT: Final = """def test_rates():
    assert rates()


def test_listing():
    assert listing()


def test_other():
    assert "fixtures/other.json"


def test_spawn():
    assert spawn()


def test_plain():
    assert 1 == 1
"""
TEXTS: Final[FrozenOrderedDict[str, str]] = FrozenOrderedDict(
    ("pkg/__init__.py", ""),
    (LOAD, LOAD_TEXT),
    (WORKER, "def work():\n    return 1\n"),
    (TESTS, TESTS_TEXT),
    (RATES, '{"vat": 1.25}'),
    (OTHER, "{}"),
)
TESTED: Final = (
    "test_rates",
    "test_listing",
    "test_other",
    "test_spawn",
    "test_plain",
)
DECLARED: Final = Declarations(
    data=FrozenOrderedSet(repo_path("tests/fixtures")),
    reads=FrozenOrderedDict((
        symbol(f"{LOAD}::spawn"),
        FrozenOrderedSet(repo_path(WORKER)),
    )),
    always=FrozenOrderedSet(),
)


def _edge(src: str, dst: str) -> Edge:
    source = symbol(f"{TESTS}::{src}")
    return Edge(
        src=source,
        dst=symbol(f"{LOAD}::{dst}"),
        kind=EdgeKind.CALL,
        path=source.path,
    )


EDGES: Final = (
    _edge("test_rates", "rates"),
    _edge("test_listing", "listing"),
    _edge("test_spawn", "spawn"),
)


def _snapshot(
    *edits: tuple[str, str],
    declarations: Declarations = DECLARED,
) -> Snapshot:
    texts = FrozenOrderedDict(*TEXTS.items(), *edits)
    items = FrozenList.of(map(repo_path, texts))
    tree = file_tree(items)
    code = FrozenOrderedDict.of_pairs(
        (path, text.encode())
        for path, text in texts.items()
        if path.endswith(".py")
    )
    found = FrozenList.of(
        each
        for path, text in code.items()
        for each in extract(repo_path(path), source=text).values()
    )
    imports = import_graph(FrozenList(), tree=tree)
    return Snapshot(
        tree=tree,
        graph=Graph.of(
            imports,
            symbols=found,
            edges=FrozenList.of(EDGES),
        ),
        files=FrozenOrderedDict.of_pairs(
            (repo_path(path), written(text)) for path, text in texts.items()
        ),
        pins=PINS,
        literals=FrozenOrderedDict.of_pairs(
            each
            for path, text in code.items()
            for each in name_facts(
                source_of(path, source=text)
            ).literals.items()
        ),
        declarations=declarations,
    )


MUTMUT: Final = amend(
    PYTEST,
    to(
        Check,
        tool=Tool(name=ToolName("mutmut"), version=Version("1.0.0")),
        reach=Composed(by=PYTEST),
    ),
)


def _test(snapshot: Snapshot, name: str) -> Unit:
    test = entry(snapshot.graph.by_id, symbol(f"{TESTS}::{name}"))
    return Unit(check=PYTEST, subject=units.TestCase(test=test, case=None))


def _keys(snapshot: Snapshot) -> OrderedMapping[str, UnitKey]:
    wanted = FrozenOrderedDict.of_pairs(
        (name, _test(snapshot, name)) for name in TESTED
    )
    items_values = FrozenList.of(wanted.values())
    found = unit_keys(items_values, snapshot=snapshot)
    return FrozenOrderedDict.of_pairs(
        (name, entry(found, unit)) for name, unit in wanted.items()
    )


def _rekeyed(
    *edits: tuple[str, str],
    declarations: Declarations = DECLARED,
) -> OrderedSequence[str]:
    before = _keys(_snapshot(declarations=declarations))
    after = _keys(_snapshot(*edits, declarations=declarations))
    return FrozenList.of(
        name for name in TESTED if entry(before, name) != entry(after, name)
    )


def test_literals_belong_to_their_innermost_symbol() -> None:
    source = b'A = "a/b.json"\n\n\ndef f():\n    return f"{A}.x", "c d", "e"\n'
    assert name_facts(
        source_of("m.py", source=source)
    ).literals == FrozenOrderedDict(
        (symbol("m.py::A"), FrozenOrderedSet("a/b.json")),
        (symbol("m.py::f"), FrozenOrderedSet("e")),
    )


def test_a_data_file_edit_rekeys_the_tests_that_name_it() -> None:
    assert _rekeyed((RATES, '{"vat": 2}')) == ("test_rates", "test_listing")


def test_data_support_can_be_followed_in_both_directions_after_removal() -> (
    None
):
    present = _snapshot()
    path = repo_path(RATES)
    removed = amend(
        present,
        to(
            Snapshot,
            files=FrozenOrderedDict.of_pairs(
                (file, digest)
                for file, digest in present.files.items()
                if file != path
            ),
        ),
    )
    unit = _test(present, "test_rates")
    unrelated = _test(present, "test_plain")
    before = dependency_graph((unit, unrelated), snapshot=present)
    after = dependency_graph((unit, unrelated), snapshot=removed)
    assert any(
        edge.input == path
        and edge.relationship
        == AspectLink(kind=DependencyKind.READ, aspect=Aspect.BODY)
        for edge in before.inputs(unit)
    )
    assert FrozenOrderedSet.of(
        edge.consumer
        for edge in before.consumers(path)
        if isinstance(edge.consumer, Unit)
    ) == FrozenOrderedSet(unit)
    assert any(
        edge.consumer == unit
        and edge.relationship == LookupLink(presence=Presence.ABSENT)
        for edge in after.consumers(path)
    )
    assert all(
        edge.relationship
        != AspectLink(kind=DependencyKind.READ, aspect=Aspect.BODY)
        for edge in after.consumers(path)
    )
    assert entry(before.keys, unit) != entry(after.keys, unit)
    assert entry(before.keys, unrelated) == entry(after.keys, unrelated)


def _spawn_reads_rates(setup: str) -> bool:
    module = (LOAD, setup + "\n\n" + LOAD_TEXT)
    before = _keys(_snapshot(module))
    after = _keys(_snapshot(module, (RATES, '{"vat": 2}')))
    return entry(before, "test_spawn") != entry(after, "test_spawn")


def test_constructing_a_path_on_import_does_not_read_its_contents() -> None:
    path = f'from pathlib import Path as P\nDATA = P("{RATES}")'
    assert not _spawn_reads_rates(path)
    assert _spawn_reads_rates(f"{path}.read_text()")
    assert _spawn_reads_rates(f"{path}\nDATA = DATA.read_text()")


def test_a_custom_constructor_can_read_a_data_file_on_import() -> None:
    custom = f'def Path(name):\n    return open(name).read()\n\nDATA = Path("{RATES}")'
    assert _spawn_reads_rates(custom)
    assert _spawn_reads_rates(f"from pathlib import Path\n{custom}")


def test_a_path_resolves_from_the_directory_of_its_file() -> None:
    assert _rekeyed((OTHER, '{"a": 1}')) == ("test_listing", "test_other")


def test_a_path_resolves_from_a_parent_of_its_file() -> None:
    nested = "tests/sub/test_nested.py"
    text = 'def test_parent():\n    assert HERE.parent / "fixtures" / "rates.json"\n'
    parent = symbol(f"{nested}::test_parent")

    def key(*edits: tuple[str, str]) -> UnitKey:
        snapshot = _snapshot((nested, text), *edits)
        test = entry(snapshot.graph.by_id, parent)
        unit = Unit(check=PYTEST, subject=units.TestCase(test=test, case=None))
        return entry(unit_keys((unit,), snapshot=snapshot), unit)

    assert key() != key((RATES, '{"vat": 2}'))


def test_an_added_data_path_rekeys_the_tests_whose_reads_probed_it() -> None:
    added = "tests/fixtures/new/novel.json"
    quoting = (TESTS, TESTS_TEXT.replace("1 == 1", f'"{added}"'))
    snapshot = _snapshot(quoting)
    before, after = _keys(snapshot), _keys(_snapshot(quoting, (added, "{}")))
    rekeyed = FrozenList.of(
        name for name in TESTED if entry(before, name) != entry(after, name)
    )
    assert rekeyed == ("test_listing", "test_plain")
    unit = _test(snapshot, "test_plain")
    analysis = ReadAnalysis(snapshot)
    plan = analysis.plan(FrozenOrderedSet(unit))
    reads = entry(plan.found, unit)
    assert isinstance(reads, FrozenList)
    assert any(
        isinstance(read, Probe) and repo_path(added) in read.paths
        for read in reads
    )


def test_a_test_probes_an_unseen_name_from_a_parent_directory() -> None:
    added = "tests/fixtures/unseen.csv"
    quoting = (TESTS, TESTS_TEXT.replace("1 == 1", '"fixtures/unseen.csv"'))
    snapshot = _snapshot(quoting)
    unit = _test(snapshot, "test_plain")
    analysis = ReadAnalysis(snapshot)
    plan = analysis.plan(FrozenOrderedSet(unit))
    reads = entry(plan.found, unit)
    assert isinstance(reads, FrozenList)
    assert repo_path(added) in FrozenOrderedSet.of(
        path for read in reads if isinstance(read, Probe) for path in read.paths
    )
    unrelated = _snapshot(quoting, ("tests/fixtures/sub/unseen.csv", ""))
    assert entry(_keys(snapshot), "test_plain") == entry(
        _keys(unrelated), "test_plain"
    )


def test_a_file_outside_the_data_roots_is_no_test_data() -> None:
    undeclared = amend(DECLARED, to(Declarations, data=FrozenOrderedSet()))
    assert _rekeyed((RATES, '{"vat": 2}'), declarations=undeclared) == ()


def test_a_declared_read_rekeys_the_tests_reaching_its_reader() -> None:
    edited = (WORKER, "def work():\n    return 2\n")
    assert _rekeyed(edited) == ("test_spawn",)
    assert _rekeyed(edited, declarations=NO_DECLARATIONS) == ()
    snapshot = _snapshot()
    unit = _test(snapshot, "test_spawn")
    graph = dependency_graph((unit,), snapshot=snapshot)
    assert any(
        edge.consumer == symbol(f"{LOAD}::spawn")
        and edge.relationship
        == AspectLink(kind=DependencyKind.DECLARED_READ, aspect=Aspect.BODY)
        for edge in graph.consumers(repo_path(WORKER))
    )
    assert any(
        edge.input == symbol(f"{WORKER}::work") for edge in graph.inputs(unit)
    )


def test_a_declared_read_makes_its_readers_tests_mutant_candidates() -> None:
    snapshot = _snapshot()
    work = entry(snapshot.graph.by_id, symbol(f"{WORKER}::work"))
    new_keying = keying(Reach(snapshot))
    found = candidates(work, keying=new_keying)
    assert found == (_test(snapshot, "test_spawn").subject,)


def test_a_test_declared_to_always_run_has_no_key() -> None:
    plain = symbol(f"{TESTS}::test_plain")
    declarations = amend(
        DECLARED, to(Declarations, always=FrozenOrderedSet(plain))
    )
    snapshot = _snapshot(declarations=declarations)
    assert entry(_keys(snapshot), "test_plain") == AlwaysRuns(test=plain)
    item_keys = entry(_keys(snapshot), "test_rates")
    assert isinstance(item_keys, str)


def test_a_mutant_whose_candidate_always_runs_has_no_key() -> None:
    spawn = symbol(f"{TESTS}::test_spawn")
    declarations = amend(
        DECLARED, to(Declarations, always=FrozenOrderedSet(spawn))
    )
    snapshot = _snapshot(declarations=declarations)
    work = entry(snapshot.graph.by_id, symbol(f"{WORKER}::work"))
    unit = Unit(
        check=MUTMUT, subject=Mutant(symbol=work, mutation=EveryMutation())
    )
    found = unit_keys((unit,), snapshot=snapshot)
    assert entry(found, unit) == AlwaysRuns(test=spawn)


def test_a_declaration_naming_nothing_in_the_checkout_is_misdeclared() -> None:
    gone = symbol(f"{LOAD}::gone")
    declared = amend(DECLARED, to(Declarations, always=FrozenOrderedSet(gone)))
    assert misdeclared(_snapshot(declarations=declared)) == Misdeclared(
        entry=str(gone), reason="not in the checkout"
    )
    assert misdeclared(_snapshot()) is None


def _declarations(text: str) -> Declarations | Misdeclared:
    path = repo_path("pyproject.toml")
    return read_declarations(read_config(path, text=text))


def test_the_project_declares_its_data_reads_and_tests_in_its_config() -> None:
    text = (
        '[tool.librarian]\ndata = ["tests/fixtures"]\n'
        'always = ["tests/test_load.py::test_plain"]\n\n'
        "[tool.librarian.reads]\n"
        '"pkg/load.py::spawn" = ["pkg/worker.py"]\n'
    )
    assert _declarations(text) == amend(
        DECLARED,
        to(
            Declarations,
            always=FrozenOrderedSet(symbol(f"{TESTS}::test_plain")),
        ),
    )
    assert _declarations("[project]\nname = 'x'\n") == NO_DECLARATIONS


def test_a_malformed_declaration_names_its_entry() -> None:
    found = _declarations('[tool.librarian]\nalways = ["tests/test_load.py"]\n')
    assert found == Misdeclared(
        entry="tests/test_load.py", reason="not a symbol id"
    )
    assert isinstance(
        _declarations("[tool.librarian]\ndata = 1\n"), Misdeclared
    )
