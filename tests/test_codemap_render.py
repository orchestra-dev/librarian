from typing import Final

from hypothesis import given, strategies
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)

from librarian.core.codemap import (
    COLLECT_AGAIN,
    RUNNER_UNAVAILABLE,
    CodeMap,
    MapData,
    MapFile,
    MapRole,
    MapSymbol,
    MapSymbolId,
    groups,
    map_data,
    summary,
)
from librarian.core.diff import BodyChanged, Change, SymbolAdded, SymbolRemoved
from librarian.core.graph import Impact
from librarian.core.symbols import Class, Name, QualName, SymbolId
from librarian.shell.interfaces.map.render import embedded, page
from tests.support import class_named, function_named, repo_path, symbol

TOTAL: Final = function_named("a/b.py::total")
MODULE: Final = symbol("a/b.py::")
NO_IMPACT: Final = Impact(reach=FrozenOrderedDict())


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


def test_the_page_lays_out_the_title_navigation_and_data() -> None:
    codemap = _plain("v1 <rc> & $title")
    rendered = page(codemap)
    assert (
        rendered.count("Codebase map: changes since v1 &lt;rc&gt; &amp; $title")
        == 2
    )
    assert embedded(map_data(codemap)) in rendered
    assert all(
        rendered.count(f'id="{name}"') == 1
        for name in (
            "graph",
            "info",
            "search",
            "back",
            "map-data",
        )
    )


def test_without_a_base_the_page_is_titled_plainly() -> None:
    rendered = page(_plain(None))
    assert "Codebase map" in rendered
    assert "Codebase map: changes since" not in rendered


def test_embedded_data_is_compact_with_lowercase_escapes() -> None:
    assert embedded(map_data(_plain("a < b"))) == (
        '{"base":"a \\u003c b","groups":[{"id":"a","name":"a","parent":null},'
        '{"id":"a/b.py","name":"b.py","parent":"a"}],"symbols":[{"id":'
        '"a/b.py::total","name":"total","file":"a/b.py","kind":"function",'
        '"role":"code","cases":[]}],"edges":[],"changes":[],"dependents":[],"tests":[],'
        '"unmapped":[],"candidates":[],"collection":{"status":"missing",'
        '"invocation":{"directory":"","arguments":[],"targets":[],"version":""},"case_count":0,"function_count":0,"unmapped_count":0},'
        '"relationships":[],"limitations":[],"changed_files":[],'
        f'"verification":["{RUNNER_UNAVAILABLE}"],"checks":[],"packages":[]}}'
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
        groups=groups(FrozenOrderedSet((found.id.path,))),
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
        "\nPytest collection missing.\n"
        f"\n{COLLECT_AGAIN}\n"
        f"\n{RUNNER_UNAVAILABLE}\n"
        "\n### Changed symbols\n\n"
        "- `a/b.py::odd`: body changed\n"
        "- `a/b.py::new`: added\n"
        "- `a/b.py::old`: removed\n"
        "\n### Dependents\n\nNone.\n"
        "\n### Confirmed tests linked to changed symbols\n\nNone.\n"
        "\n### Test candidates linked to changed symbols\n\nNone.\n"
    )


def test_artifact_works_offline_and_explains_missing_runner_evidence() -> None:
    rendered = page(_plain(None))
    assert "<script src=" not in rendered
    assert "Runner evidence unavailable" in summary(_plain(None))
