from functools import partial
from hashlib import sha256
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
lazy from std.collections import OrderedSequence

from librarian.core.affects import RecordedTest, granted_writes, hold_tests
from librarian.core.agents import AgentName, Named
from librarian.core.claims import Edit, Held, Terms
from librarian.core.collection import (
    DEFAULT_COLLECTION,
    CollectionSettings,
    PytestDiscovery,
)
from librarian.core.digests import Digest
from librarian.core.edges import Edge, EdgeKind
from librarian.core.holds import Aspect, HoldId, Stated, WorktreeRoot
from librarian.core.keys import Key, Snapshot
from librarian.core.selection import Graph, import_graph
from librarian.core.symbols import extract
from librarian.core.tree import file_tree
from librarian.shell.manifests import read_collection, read_config
from tests.support import PINS, entry, regular, repo_path, symbol
lazy from librarian.core.symbols import SymbolId

CALC: Final = """def double(value):
    return value * 2


def triple(value):
    return value * 3


def unused(value):
    return value
"""
DOUBLE: Final = """from calc import double, triple


def test_double():
    assert double(1) == 2


def never_run():
    return triple(1)
"""
TRIPLE: Final = """from calc import triple


def test_triple():
    assert triple(1) == 3
"""
STATIC: Final = """from calc import triple


def test_static():
    assert triple(2) == 6
"""
SOURCES: Final = FrozenOrderedDict[str, str](
    ("calc.py", CALC),
    ("test_double.py", DOUBLE),
    ("test_triple.py", TRIPLE),
    ("test_static.py", STATIC),
    ("tests/data/test_static.py", STATIC),
    ("check_static.py", STATIC.replace("test_static", "check_static")),
)
CALLS: Final = FrozenList(
    ("test_double.py::test_double", "calc.py::double"),
    ("test_double.py::never_run", "calc.py::triple"),
    ("test_triple.py::test_triple", "calc.py::triple"),
    ("test_static.py::test_static", "calc.py::triple"),
    ("tests/data/test_static.py::test_static", "calc.py::triple"),
    ("check_static.py::check_static", "calc.py::triple"),
)


def _digest(text: str) -> Digest:
    return Digest(sha256(text.encode()).hexdigest())


def _snapshot(*extra: tuple[str, str]) -> Snapshot:
    parsed = FrozenOrderedDict.of_pairs(
        (repo_path(text), source) for text, source in SOURCES.items()
    )
    tree = file_tree(FrozenList.of(parsed))
    found = FrozenList.of(
        each
        for path, source in parsed.items()
        for each in extract(path, source=source.encode()).values()
    )
    edges = FrozenList.of(
        Edge(
            src=symbol(src),
            dst=symbol(dst),
            kind=EdgeKind.CALL,
            path=symbol(src).path,
        )
        for src, dst in (*CALLS, *extra)
    )
    imports = import_graph(FrozenList(), tree=tree)
    return Snapshot(
        tree=tree,
        graph=Graph.of(imports, symbols=found, edges=edges),
        files=FrozenOrderedDict.of_pairs(
            (path, regular(_digest(source))) for path, source in parsed.items()
        ),
        pins=PINS,
    )


def _recorded(test: str, *ran: SymbolId) -> RecordedTest:
    return RecordedTest(
        test=repo_path(test),
        content=_digest(entry(SOURCES, test)),
        ran=FrozenOrderedSet.of(ran),
    )


def _callers(
    targets: OrderedSequence[SymbolId],
    *,
    graph: Graph,
) -> OrderedSequence[SymbolId]:
    return FrozenList.of(
        edge.src
        for target in targets
        for edge in graph.users.get(target, ())
        if edge.src in graph.by_id
    )


def _named(
    written: SymbolId,
    *recorded: RecordedTest,
    collection: CollectionSettings = DEFAULT_COLLECTION,
) -> FrozenList[str]:
    snapshot = amend(
        _snapshot(),
        to(Snapshot, collection=PytestDiscovery.at_root(collection)),
    )
    found = hold_tests(
        FrozenOrderedSet(written),
        recorded=FrozenList.of(recorded),
        snapshot=snapshot,
        callers=partial(_callers, graph=snapshot.graph),
        collection=snapshot.collection,
    )
    return FrozenList.of(map(str, found))


def test_a_hold_names_the_static_tests_the_collection_settings_collect() -> (
    None
):
    config = read_config(
        repo_path("pyproject.toml"),
        text='[tool.pytest]\npython_files = ["check_*.py"]\n',
    )
    collection = read_collection(config)
    assert isinstance(collection, CollectionSettings)
    assert _named(
        symbol("calc.py::triple"), collection=collection
    ) == FrozenList("check_static.py")


def test_a_body_hold_writes_its_symbol() -> None:
    snapshot = _snapshot()
    triple = entry(snapshot.graph.by_id, symbol("calc.py::triple"))
    terms = Terms(
        edits=FrozenOrderedSet(Edit(target=triple, aspect=Aspect.BODY)),
        reads=FrozenList(),
        intent=Stated(text=""),
    )
    held = Held(
        id=HoldId(1),
        holder=Named(name=AgentName("a")),
        terms=terms,
        fingerprint=Key("key"),
        base=None,
        worktree=WorktreeRoot("repo"),
        expires_at=0.0,
    )
    assert granted_writes(
        FrozenList(held), snapshot=snapshot
    ) == FrozenOrderedSet(triple.id)


def test_a_hold_names_the_tests_that_ran_it_and_static_ones_that_reach_it() -> (
    None
):
    triple = symbol("calc.py::triple")
    assert _named(
        triple, _recorded("test_double.py"), _recorded("test_triple.py", triple)
    ) == FrozenList("test_static.py", "test_triple.py")


def test_a_hold_on_a_symbol_no_test_runs_names_no_recorded_test() -> None:
    assert not _named(
        symbol("calc.py::unused"),
        _recorded("test_double.py"),
        _recorded("test_triple.py"),
    )


def test_a_hold_names_no_test_under_test_data() -> None:
    assert "tests/data/test_static.py" not in _named(symbol("calc.py::triple"))


def test_a_hold_follows_callers_through_cycles_and_skips_missing_links() -> (
    None
):
    snapshot = _snapshot(
        ("calc.py::double", "calc.py::triple"),
        ("calc.py::triple", "calc.py::double"),
        ("test_static.py::test_static", "missing.py::removed"),
        ("missing.py::removed", "calc.py::unused"),
    )
    double = symbol("calc.py::double")
    unused = symbol("calc.py::unused")
    assert hold_tests(
        FrozenOrderedSet(double, unused),
        recorded=FrozenList(_recorded("test_double.py")),
        snapshot=snapshot,
        callers=partial(_callers, graph=snapshot.graph),
        collection=snapshot.collection,
    ) == FrozenList(repo_path("test_static.py"), repo_path("test_triple.py"))
    assert not hold_tests(
        FrozenOrderedSet(unused, symbol("missing.py::removed")),
        recorded=FrozenList(),
        snapshot=snapshot,
        callers=partial(_callers, graph=snapshot.graph),
        collection=snapshot.collection,
    )


def test_a_write_to_a_test_needs_a_real_path_back_to_that_test() -> None:
    test = symbol("test_static.py::test_static")
    assert not _named(test)
    cycle = _snapshot(("calc.py::triple", str(test)))
    assert hold_tests(
        FrozenOrderedSet(test),
        recorded=FrozenList(),
        snapshot=cycle,
        callers=partial(_callers, graph=cycle.graph),
        collection=cycle.collection,
    ) == FrozenList(
        repo_path("test_double.py"),
        repo_path("test_static.py"),
        repo_path("test_triple.py"),
    )
