from dataclasses import replace
from typing import Final

from pydantic import JsonValue, TypeAdapter
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.codemap import (
    CodeMap,
    MapChange,
    MapData,
    MapEdge,
    MapFile,
    MapGroup,
    MapGroupId,
    MapHop,
    MapLink,
    MapRole,
    MapSymbol,
    MapSymbolId,
    code_edges,
    code_symbols,
    drawn_edges,
    groups,
    map_data,
    summary,
)
from librarian.core.diff import SignatureChanged
from librarian.core.edges import Edge, EdgeKind, Evidence
from librarian.core.graph import Impact
from librarian.shell.interfaces.map.render import embedded, page
from tests.support import function_named, repo_path, sample, symbol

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
        reach=FrozenOrderedDict(((TEST.id, 1),)),
        candidates=FrozenList((TEST.id,)),
    ),
    candidates=FrozenOrderedSet((TEST.id,)),
)
PLAIN: Final = CodeMap(
    base=None,
    symbols=FrozenList((TOTAL,)),
    edges=FrozenList(),
    changes=FrozenList(),
    impact=Impact(reach=FrozenOrderedDict()),
)


def test_map_order_compares_full_file_names_before_qualified_names() -> None:
    before = function_named("a-file.py::z")
    after = function_named("a/b.py::z")
    ordered = code_symbols((after, before, TOTAL))
    assert ordered == (before, TOTAL, after)
    first = replace(NAMED, src=before.id)
    last = replace(NAMED, src=after.id)
    assert FrozenList(code_edges(ordered, edges=(last, NAMED, first))) == (
        first,
        NAMED,
        last,
    )


def test_files_are_grouped_under_each_of_their_directories() -> None:
    files = FrozenOrderedSet((repo_path("a/b/c.py"), repo_path("d.py")))
    assert groups(files) == FrozenList((
        MapGroup(id=MapGroupId("a"), name="a", parent=None),
        MapGroup(id=MapGroupId("a/b"), name="b", parent=MapGroupId("a")),
        MapGroup(
            id=MapGroupId("a/b/c.py"), name="c.py", parent=MapGroupId("a/b")
        ),
        MapGroup(id=MapGroupId("d.py"), name="d.py", parent=None),
    ))


def test_drawn_edges_join_two_mapped_symbols_once() -> None:
    assert drawn_edges(
        CHANGED.symbols, edges=CHANGED.edges
    ) == FrozenOrderedSet((
        CALL,
        NAMED,
    ))


def test_file_groups_keep_the_first_appearance_of_each_file() -> None:
    other = function_named("tests/t.py::test_quote")
    data = map_data(replace(CHANGED, symbols=FrozenList((TEST, TOTAL, other))))
    assert FrozenList(group.id for group in data.groups) == (
        "a",
        "tests",
        "tests/t.py",
        "a/b.py",
    )


def test_map_data_marks_tests_changes_and_impact() -> None:
    assert map_data(CHANGED) == MapData(
        base="main",
        groups=groups(FrozenOrderedSet((SOURCE, TEST.id.path))),
        symbols=FrozenList((
            MapSymbol(
                id=MapSymbolId("a/b.py::total"),
                name="total",
                file=MapFile("a/b.py"),
                kind="function",
                role=MapRole.CODE,
            ),
            MapSymbol(
                id=MapSymbolId("tests/t.py::test_total"),
                name="test_total",
                file=MapFile("tests/t.py"),
                kind="function",
                role=MapRole.TEST_CANDIDATE,
            ),
        )),
        edges=FrozenList((
            MapEdge(
                src=MapSymbolId("tests/t.py::test_total"),
                dst=MapSymbolId("a/b.py::total"),
                kind="call",
                link=MapLink.EXACT,
            ),
            MapEdge(
                src=MapSymbolId("a/b.py::total"),
                dst=MapSymbolId("tests/t.py::test_total"),
                kind="ref",
                link=MapLink.NAMED,
            ),
        )),
        changes=FrozenList((
            MapChange(symbol=MapSymbolId("a/b.py::total"), kind="signature"),
        )),
        dependents=FrozenList((
            MapHop(symbol=MapSymbolId("tests/t.py::test_total"), hops=1),
        )),
        tests=FrozenList(),
        candidates=FrozenList((MapSymbolId("tests/t.py::test_total"),)),
    )


def test_embedded_data_cannot_close_its_script() -> None:
    hostile = CodeMap(
        base=sample("data/web/hostile.html").rstrip("\n"),
        symbols=PLAIN.symbols,
        edges=PLAIN.edges,
        changes=PLAIN.changes,
        impact=PLAIN.impact,
    )
    found = embedded(map_data(hostile))
    expected = JSON.validate_json(embedded(map_data(PLAIN)))
    assert isinstance(expected, dict)
    assert "<" not in found
    assert JSON.validate_json(found) == FrozenOrderedDict((
        *expected.items(),
        ("base", hostile.base),
    ))


def test_the_page_pins_the_renderer_and_embeds_the_map() -> None:
    html = page(CHANGED)
    assert (
        "sha384-kp3V5E6ICGTVK17un/PMnK9szzrW0dQW+dEyUb3B7dKhimb1EVzqm1wZ/Ulo7BJf"
        in html,
        embedded(map_data(CHANGED)) in html,
    ) == (True, True)


def test_the_summary_lists_changes_dependents_and_tests() -> None:
    assert summary(CHANGED) == (
        "## Codebase map: changes since main\n\n2 symbols in 2 files, 2 edges.\n"
        "\nPytest collection missing.\n"
        "\n### Changed symbols\n\n- `a/b.py::total`: signature changed\n"
        "\n### Dependents\n\n- `tests/t.py::test_total` at distance 1\n"
        "\n### Confirmed tests linked to changed symbols\n\nNone.\n"
        "\n### Test candidates linked to changed symbols\n\n- `tests/t.py::test_total`\n"
    )


def test_changes_outside_the_graph_reach_the_viewer_and_summary() -> None:
    paths = FrozenList(("rates.json", "a\n### heading.md"))
    data = replace(PLAIN, base="main", unmapped=paths)
    assert map_data(data).unmapped == paths
    expected = (
        "\n### Changed files outside the symbol graph\n\n"
        "- `rates.json`\n- `a ### heading.md`\n"
        "\nThese files can change check keys even when no symbol changes.\n"
    )
    assert summary(data).endswith(expected)


def test_without_a_base_the_summary_counts_and_reports_collection() -> None:
    assert summary(PLAIN) == (
        "## Codebase map\n\n1 symbols in 1 files, 0 edges.\n\nPytest collection missing.\n"
    )
