from typing import Final

from std.codec import Json
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
from std.result import raised

from librarian.core.codemap import (
    COLLECT_AGAIN,
    RUNNER_UNAVAILABLE,
    CodeMap,
    MapChange,
    MapData,
    MapFile,
    MapGroup,
    MapGroupId,
    MapRelationship,
    MapRole,
    MapSymbol,
    MapSymbolId,
    code_symbols,
    groups,
    map_data,
    summary,
)
from librarian.core.diff import SignatureChanged
from librarian.core.graph import Impact
from librarian.shell.interfaces.map.render import embedded
from tests.support import function_named, repo_path, sample, symbol

SOURCE: Final = repo_path("a/b.py")
TOTAL: Final = function_named("a/b.py::total")
TEST: Final = function_named("tests/t.py::test_total")
CALL: Final = MapRelationship(
    consumer=str(TEST.id),
    input=str(TOTAL.id),
    kind="symbol",
    aspect="body",
    evidence="scip · call",
    resolution="resolved",
)
NAMED: Final = MapRelationship(
    consumer=str(TOTAL.id),
    input=str(TEST.id),
    kind="symbol",
    aspect="signature",
    evidence="name · ref",
    resolution="unresolved",
)
CHANGED: Final = CodeMap(
    base="main",
    symbols=FrozenList((TOTAL, TEST)),
    relationships=FrozenList((CALL, NAMED)),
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
    changes=FrozenList(),
    impact=Impact(reach=FrozenOrderedDict()),
)


def test_map_order_compares_full_file_names_before_qualified_names() -> None:
    before = function_named("a-file.py::z")
    after = function_named("a/b.py::z")
    ordered = code_symbols((after, before, TOTAL))
    assert ordered == (before, TOTAL, after)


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


def test_file_groups_keep_the_first_appearance_of_each_file() -> None:
    other = function_named("tests/t.py::test_quote")
    revised_changed = amend(
        CHANGED, to(CodeMap, symbols=FrozenList((TEST, TOTAL, other)))
    )
    data = map_data(revised_changed)
    assert FrozenList(group.id for group in data.groups) == (
        "a",
        "tests",
        "tests/t.py",
        "a/b.py",
    )


def test_map_data_marks_tests_changes_and_impact() -> None:
    assert map_data(CHANGED) == MapData(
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
        relationships=FrozenList((CALL, NAMED)),
        changes=FrozenList((
            MapChange(symbol=MapSymbolId("a/b.py::total"), kind="signature"),
        )),
        tests=FrozenList(),
        candidates=FrozenList((MapSymbolId("tests/t.py::test_total"),)),
    )


def test_embedded_data_cannot_close_its_script() -> None:
    attack = sample("data/web/hostile.html").rstrip("\n")
    hostile = amend(PLAIN, to(CodeMap, limitations=FrozenList((attack,))))
    found = embedded(map_data(hostile))
    assert "<" not in found
    payload = raised(Json.parse(found))
    assert isinstance(payload, dict)
    limits = payload.get("limitations")
    assert isinstance(limits, list)
    assert FrozenList(limits) == hostile.limitations


def test_the_summary_lists_changes_dependents_and_tests() -> None:
    assert summary(CHANGED) == (
        "## Codebase map: changes since main\n\nDefinitions 2 · Source files 2 · Relationships 2.\n"
        "\nPytest collection missing.\n"
        f"\n{COLLECT_AGAIN}\n"
        f"\n{RUNNER_UNAVAILABLE}\n"
        "\n### Changed symbols\n\n- `a/b.py::total`: signature changed\n"
        "\n### Dependents\n\n- `tests/t.py::test_total` at distance 1\n"
        "\n### Confirmed tests linked to changed symbols\n\nNone.\n"
        "\n### Test candidates linked to changed symbols\n\n- `tests/t.py::test_total`\n"
    )


def test_changes_outside_the_graph_reach_the_viewer_and_summary() -> None:
    paths = FrozenList(("rates.json", "a\n### heading.md"))
    data = amend(PLAIN, to(CodeMap, base="main", unmapped=paths))
    assert map_data(data).unmapped == paths
    expected = (
        "\n### Changed files outside the symbol graph\n\n"
        "- `rates.json`\n- `a ### heading.md`\n"
        "\nThese files can change check keys even when no symbol changes.\n"
    )
    assert summary(data).endswith(expected)


def test_without_a_base_the_summary_counts_and_reports_collection() -> None:
    assert summary(PLAIN) == (
        "## Codebase map\n\nDefinitions 1 · Source files 1 · Relationships 0.\n\nPytest collection missing.\n"
        f"\n{COLLECT_AGAIN}\n"
        f"\n{RUNNER_UNAVAILABLE}\n"
    )
