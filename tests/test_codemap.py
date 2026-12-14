from dataclasses import asdict
from json import dumps
from typing import Final

from pydantic import JsonValue, TypeAdapter
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.codemap import (
    CYTOSCAPE_INTEGRITY,
    CodeMap,
    MapChange,
    MapData,
    MapEdge,
    MapGroup,
    MapHop,
    MapSymbol,
    drawn_edges,
    embedded,
    groups,
    map_data,
    page,
    summary,
)
from librarian.core.diff import SignatureChanged
from librarian.core.edges import Edge, EdgeKind, Evidence
from librarian.core.graph import Impact
from tests.support import function_named, repo_path, symbol

JSON: Final = TypeAdapter(JsonValue)
SOURCE: Final = repo_path("a/b.py")
TOTAL: Final = function_named("a/b.py::total")
TEST: Final = function_named("tests/t.py::test_total")
CALL: Final = Edge(
    src=TEST.id, dst=TOTAL.id, kind=EdgeKind.CALL, path=repo_path("tests/t.py")
)
NAMED: Final = Edge(
    src=TOTAL.id,
    dst=TEST.id,
    kind=EdgeKind.REF,
    path=SOURCE,
    evidence=Evidence.NAME,
)
STRAY: Final = Edge(
    src=TOTAL.id, dst=symbol("c.py::gone"), kind=EdgeKind.CALL, path=SOURCE
)
SELF: Final = Edge(src=TOTAL.id, dst=TOTAL.id, kind=EdgeKind.CALL, path=SOURCE)
CHANGED: Final = CodeMap(
    base="main",
    symbols=FrozenList((TOTAL, TEST)),
    edges=FrozenList((CALL, CALL, NAMED, STRAY, SELF)),
    changes=FrozenList((
        SignatureChanged(symbol_id=TOTAL.id, parent=symbol("a/b.py::")),
    )),
    impact=Impact(
        reach=FrozenOrderedDict(((TEST.id, 1),)), tests=FrozenList((TEST.id,))
    ),
)
PLAIN: Final = CodeMap(
    base=None,
    symbols=FrozenList((TOTAL,)),
    edges=FrozenList(),
    changes=FrozenList(),
    impact=Impact(reach=FrozenOrderedDict(), tests=FrozenList()),
)


def test_files_are_grouped_under_each_of_their_directories() -> None:
    assert groups(("a/b/c.py", "d.py")) == FrozenList((
        MapGroup(id="a", name="a", parent=None),
        MapGroup(id="a/b", name="b", parent="a"),
        MapGroup(id="a/b/c.py", name="c.py", parent="a/b"),
        MapGroup(id="d.py", name="d.py", parent=None),
    ))


def test_drawn_edges_join_two_mapped_symbols_once() -> None:
    assert drawn_edges(CHANGED.symbols, edges=CHANGED.edges) == FrozenList((
        CALL,
        NAMED,
    ))


def test_map_data_marks_tests_changes_and_impact() -> None:
    assert map_data(CHANGED) == MapData(
        base="main",
        groups=groups(("a/b.py", "tests/t.py")),
        symbols=FrozenList((
            MapSymbol(
                id="a/b.py::total",
                name="total",
                file="a/b.py",
                kind="function",
                test=False,
            ),
            MapSymbol(
                id="tests/t.py::test_total",
                name="test_total",
                file="tests/t.py",
                kind="function",
                test=True,
            ),
        )),
        edges=FrozenList((
            MapEdge(
                src="tests/t.py::test_total",
                dst="a/b.py::total",
                kind="call",
                exact=True,
            ),
            MapEdge(
                src="a/b.py::total",
                dst="tests/t.py::test_total",
                kind="ref",
                exact=False,
            ),
        )),
        changes=FrozenList((
            MapChange(symbol="a/b.py::total", kind="signature"),
        )),
        dependents=FrozenList((
            MapHop(symbol="tests/t.py::test_total", hops=1),
        )),
        tests=FrozenList(("tests/t.py::test_total",)),
    )


def test_embedded_data_cannot_close_its_script() -> None:
    hostile = CodeMap(
        base="</script><script>alert(1)</script>",
        symbols=PLAIN.symbols,
        edges=PLAIN.edges,
        changes=PLAIN.changes,
        impact=PLAIN.impact,
    )
    found = embedded(map_data(hostile))
    assert ("<" in found, JSON.validate_json(found)) == (
        False,
        JSON.validate_json(dumps(asdict(map_data(hostile)))),
    )


def test_the_page_pins_the_renderer_and_embeds_the_map() -> None:
    html = page(CHANGED)
    assert (
        CYTOSCAPE_INTEGRITY in html,
        embedded(map_data(CHANGED)) in html,
    ) == (True, True)


def test_the_summary_lists_changes_dependents_and_tests() -> None:
    assert summary(CHANGED) == (
        "## Codebase map: changes since main\n\n2 symbols in 2 files, 2 edges.\n"
        "\n### Changed symbols\n\n- `a/b.py::total`: signature changed\n"
        "\n### Dependents\n\n- `tests/t.py::test_total` at distance 1\n"
        "\n### Affected tests\n\n- `tests/t.py::test_total`\n"
    )


def test_without_a_base_the_summary_only_counts() -> None:
    assert summary(PLAIN) == (
        "## Codebase map\n\n1 symbols in 1 files, 0 edges.\n"
    )
