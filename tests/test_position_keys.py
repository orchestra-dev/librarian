from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core import units
from librarian.core.edges import Edge, EdgeKind
from librarian.core.keys import Snapshot, Version
from librarian.core.names import name_facts
from librarian.core.selection import Graph, import_graph
from librarian.core.symbols import extract
from librarian.core.tree import file_tree
from librarian.core.units import (
    Check,
    Recorded,
    RuleId,
    RuleTool,
    Tool,
    ToolName,
    Unit,
)
from tests.support import (
    PINS,
    entry,
    repo_path,
    source_of,
    symbol,
    unit_keys,
    written,
)
lazy from librarian.core.reaches import UnitKey

WHERE: Final = "pkg/where.py"
TESTS: Final = "tests/test_where.py"
WHERE_TEXT: Final = """import inspect
import logging

LOG = logging.getLogger(__name__)


def here():
    return inspect.currentframe().f_lineno


def caller():
    return here()


def plain():
    return 1
"""
TESTS_TEXT: Final = """def test_here():
    assert here()


def test_caller():
    assert caller()


def test_plain():
    assert plain()
"""
TEXTS: Final[FrozenOrderedDict[str, str]] = FrozenOrderedDict(
    ("pkg/__init__.py", ""), (WHERE, WHERE_TEXT), (TESTS, TESTS_TEXT)
)
TESTED: Final = ("test_here", "test_caller", "test_plain")
PYTEST: Final = Check(
    tool=Tool(name=ToolName("pytest"), version=Version("1.0.0")),
    rule=RuleTool(id=RuleId("pytest")),
    config=FrozenList(),
    reach=Recorded(),
)


def _edge(src: str, dst: str) -> Edge:
    source = symbol(src)
    return Edge(
        src=source, dst=symbol(dst), kind=EdgeKind.CALL, path=source.path
    )


EDGES: Final = (
    _edge(f"{TESTS}::test_here", f"{WHERE}::here"),
    _edge(f"{TESTS}::test_caller", f"{WHERE}::caller"),
    _edge(f"{TESTS}::test_plain", f"{WHERE}::plain"),
    _edge(f"{WHERE}::caller", f"{WHERE}::here"),
)


def _snapshot(where: str) -> Snapshot:
    texts = FrozenOrderedDict(*TEXTS.items(), (WHERE, where))
    items = FrozenList.of(map(repo_path, texts))
    tree = file_tree(items)
    code = FrozenOrderedDict.of_pairs(
        (path, text.encode())
        for path, text in texts.items()
        if path.endswith(".py")
    )
    imports = import_graph(FrozenList(), tree=tree)
    return Snapshot(
        tree=tree,
        graph=Graph.of(
            imports,
            symbols=FrozenList.of(
                each
                for path, text in code.items()
                for each in extract(repo_path(path), source=text).values()
            ),
            edges=FrozenList.of(EDGES),
        ),
        files=FrozenOrderedDict.of_pairs(
            (repo_path(path), written(text)) for path, text in texts.items()
        ),
        pins=PINS,
        position_readers=FrozenOrderedSet.of(
            reader
            for path, text in code.items()
            for reader in name_facts(
                source_of(path, source=text)
            ).position_readers
        ),
    )


def _keys(snapshot: Snapshot) -> OrderedMapping[str, UnitKey]:
    wanted = FrozenOrderedDict.of_pairs(
        (
            name,
            Unit(
                check=PYTEST,
                subject=units.TestCase(
                    test=entry(
                        snapshot.graph.by_id, symbol(f"{TESTS}::{name}")
                    ),
                    case=None,
                ),
            ),
        )
        for name in TESTED
    )
    items_values = FrozenList.of(wanted.values())
    found = unit_keys(items_values, snapshot=snapshot)
    return FrozenOrderedDict.of_pairs(
        (name, entry(found, unit)) for name, unit in wanted.items()
    )


def _rekeyed_by_blank_line_before(declared: str) -> OrderedSequence[str]:
    assert declared in WHERE_TEXT
    before = _keys(_snapshot(WHERE_TEXT))
    snapshot = _snapshot(WHERE_TEXT.replace(declared, f"\n{declared}"))
    after = _keys(snapshot)
    return FrozenList.of(
        name for name in TESTED if entry(before, name) != entry(after, name)
    )


def test_symbols_that_name_a_position_source_read_positions() -> None:
    source = source_of(WHERE, source=WHERE_TEXT.encode())
    found = name_facts(source).position_readers
    assert found == FrozenOrderedSet(
        symbol(f"{WHERE}::LOG"), symbol(f"{WHERE}::here")
    )


def test_a_blank_line_above_a_line_reader_rekeys_the_tests_reaching_it() -> (
    None
):
    assert _rekeyed_by_blank_line_before("def here():") == (
        "test_here",
        "test_caller",
    )


def test_a_blank_line_above_a_line_readers_caller_rekeys_its_tests() -> None:
    assert _rekeyed_by_blank_line_before("def caller():") == ("test_caller",)


def test_a_blank_line_above_code_that_reaches_no_reader_keeps_keys() -> None:
    assert _rekeyed_by_blank_line_before("def plain():") == ()


def test_a_line_inserted_inside_a_position_reader_rekeys_its_callers() -> None:
    assert _rekeyed_by_blank_line_before("    return inspect") == (
        "test_here",
        "test_caller",
    )


def test_a_line_inserted_inside_the_callers_body_rekeys_only_its_tests() -> (
    None
):
    assert _rekeyed_by_blank_line_before("    return here") == ("test_caller",)


def test_a_line_inside_an_ordinary_function_rekeys_nothing() -> None:
    assert _rekeyed_by_blank_line_before("    return 1") == ()
