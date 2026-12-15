from typing import Final

from hypothesis import given, strategies
from std.collections import FrozenList, FrozenOrderedDict, OrderedSequence

from librarian.core.codemap import (
    CYTOSCAPE,
    CYTOSCAPE_INTEGRITY,
    SCRIPT,
    STYLE,
    CodeMap,
    MapData,
    MapFile,
    MapRole,
    MapSymbol,
    MapSymbolId,
    embedded,
    groups,
    map_data,
    page,
    summary,
)
from librarian.core.diff import BodyChanged, Change, SymbolAdded, SymbolRemoved
from librarian.core.graph import Impact
from librarian.core.symbols import Class, Name, QualName, SymbolId
from tests.support import class_named, function_named, repo_path, symbol

TOTAL: Final = function_named("a/b.py::total")
MODULE: Final = symbol("a/b.py::")
NO_IMPACT: Final = Impact(reach=FrozenOrderedDict(), tests=FrozenList())


def _plain(base: str | None) -> CodeMap:
    return CodeMap(
        base=base,
        symbols=FrozenList((TOTAL,)),
        edges=FrozenList(),
        changes=FrozenList(),
        impact=NO_IMPACT,
    )


def _changed(*changes: Change) -> CodeMap:
    return CodeMap(
        base="main",
        symbols=FrozenList((TOTAL,)),
        edges=FrozenList(),
        changes=FrozenList(changes),
        impact=NO_IMPACT,
    )


def _key(style: str, label: str) -> str:
    return f'<span class="key" style="{style}"></span>{label}'


def test_the_page_lays_out_the_title_controls_legend_and_data() -> None:
    codemap = _plain("v1 <rc>")
    title = "Codebase map: changes since v1 &lt;rc&gt;"
    legend = "".join((
        _key("background:#c0392b", "signature changed"),
        _key("background:#e69500", "body changed"),
        _key("background:#2e9e4f", "added"),
        _key("border:2px solid #c0392b", "dependent"),
        _key("border:2px solid #2e6bd6", "affected test"),
    ))
    assert page(codemap) == (
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{title}</title>\n<style>{STYLE}</style>\n"
        f'<script src="{CYTOSCAPE}" integrity="{CYTOSCAPE_INTEGRITY}"'
        ' crossorigin="anonymous"></script>\n'
        f"</head>\n<body>\n<header><strong>{title}</strong>\n"
        '<input id="search" list="symbols" placeholder="Find a symbol">\n'
        '<datalist id="symbols"></datalist>\n'
        f"<span>{legend}</span></header>\n"
        '<main><div id="graph"></div><pre id="info"></pre></main>\n'
        '<script type="application/json" id="map-data">'
        f"{embedded(map_data(codemap))}"
        f"</script>\n<script>{SCRIPT}</script>\n</body>\n</html>\n"
    )


def test_without_a_base_the_page_is_titled_plainly() -> None:
    assert "<title>Codebase map</title>" in page(_plain(None))


def test_embedded_data_is_compact_with_lowercase_escapes() -> None:
    assert embedded(map_data(_plain("<b>"))) == (
        '{"base":"\\u003cb>","groups":[{"id":"a","name":"a","parent":null},'
        '{"id":"a/b.py","name":"b.py","parent":"a"}],"symbols":[{"id":'
        '"a/b.py::total","name":"total","file":"a/b.py","kind":"function",'
        '"test":false}],"edges":[],"changes":[],"dependents":[],"tests":[]}'
    )


@given(
    strategies.from_regex(r"[a-z]{1,4}(/[a-z]{1,4})?\.py", fullmatch=True),
    strategies.lists(
        strategies.text(
            strategies.characters(exclude_characters="."),
            min_size=1,
            max_size=6,
        ),
        min_size=2,
        max_size=3,
    ),
)
def test_a_symbol_is_named_by_its_qualname_and_filed_by_its_path(
    path: str, names: OrderedSequence[str]
) -> None:
    qualname = QualName(parts=FrozenList(Name(name) for name in names))
    model = class_named("a.py::Model")
    found = Class(
        id=SymbolId(path=repo_path(path), qualname=qualname),
        parent=None,
        span=model.span,
        name_at=model.name_at,
        signature=model.signature,
        body=model.body,
    )
    codemap = CodeMap(
        base=None,
        symbols=FrozenList((found,)),
        edges=FrozenList(),
        changes=FrozenList(),
        impact=NO_IMPACT,
    )
    assert map_data(codemap) == MapData(
        base=None,
        groups=groups((path,)),
        symbols=FrozenList((
            MapSymbol(
                id=MapSymbolId(str(found.id)),
                name=".".join(names),
                file=MapFile(path),
                kind="class",
                role=MapRole.CODE,
            ),
        )),
        edges=FrozenList(),
        changes=FrozenList(),
        dependents=FrozenList(),
        tests=FrozenList(),
    )


def test_the_summary_names_each_kind_of_change() -> None:
    assert summary(
        _changed(
            BodyChanged(symbol_id=symbol("a/b.py::`odd`"), parent=MODULE),
            SymbolAdded(symbol_id=symbol("a/b.py::new"), parent=MODULE),
            SymbolRemoved(symbol_id=symbol("a/b.py::old"), parent=MODULE),
        )
    ) == (
        "## Codebase map: changes since main\n\n1 symbols in 1 files, 0 edges.\n"
        "\n### Changed symbols\n\n"
        "- `a/b.py::odd`: body changed\n"
        "- `a/b.py::new`: added\n"
        "- `a/b.py::old`: removed\n"
        "\n### Dependents\n\nNone.\n"
        "\n### Affected tests\n\nNone.\n"
    )
