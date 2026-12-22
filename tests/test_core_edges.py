import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.edges import Edge, EdgeKind, of_kinds
from librarian.core.grouping import group
from librarian.core.languages import (
    PYTHON,
    RUST,
    TSX,
    TYPESCRIPT,
    LanguageSpec,
    parse,
    spec_for,
    text,
)
from tests.support import repo_path, sample, symbol


def test_edges_of_kinds_filter_and_sort_by_source_target_and_kind() -> None:
    a, b = repo_path("a.py"), repo_path("b.py")
    late = Edge(
        src=symbol("b.py::b"), dst=symbol("b.py::x"), kind=EdgeKind.CALL, path=b
    )
    typed = Edge(
        src=symbol("a.py::a"), dst=symbol("b.py::y"), kind=EdgeKind.TYPE, path=a
    )
    called = Edge(
        src=symbol("a.py::a"), dst=symbol("b.py::y"), kind=EdgeKind.CALL, path=a
    )
    member = Edge(
        src=symbol("a.py::a"),
        dst=symbol("b.py::x"),
        kind=EdgeKind.MEMBER,
        path=a,
    )
    edges = (late, typed, called, member)
    assert of_kinds(FrozenList(edges), kinds=None) == FrozenList((
        member,
        called,
        typed,
        late,
    ))
    assert of_kinds(
        FrozenList(edges), kinds=FrozenList((EdgeKind.CALL,))
    ) == FrozenList((called, late))
    assert of_kinds(FrozenList(edges), kinds=FrozenList()) == FrozenList()


def test_group_keeps_first_seen_order_and_drops_repeats() -> None:
    pairs = (("b", 1), ("a", 2), ("b", 3), ("b", 1))
    assert group(FrozenList(pairs)) == FrozenOrderedDict((
        ("b", FrozenOrderedSet((1, 3))),
        ("a", FrozenOrderedSet((2,))),
    ))


def test_a_path_picks_the_language_of_its_suffix() -> None:
    assert spec_for("a/b.py") is PYTHON
    assert spec_for("b.pyi") is PYTHON
    assert spec_for("b.ts") is TYPESCRIPT
    assert spec_for("b.jsx") is TSX
    assert spec_for("b.rs") is RUST
    assert spec_for("Cargo.toml") is None
    assert spec_for("py") is None


@pytest.mark.parametrize(
    ("spec", "source", "root"),
    FrozenList((
        (PYTHON, b"def f(): pass\n", "module"),
        (TYPESCRIPT, sample("data/web/assertion.ts").encode(), "program"),
        (TSX, sample("data/web/jsx.tsx").encode(), "program"),
        (RUST, b"fn f() {}\n", "source_file"),
    )),
)
def test_each_language_parses_its_own_grammar(
    spec: LanguageSpec,
    source: bytes,
    root: str,
) -> None:
    tree = parse(spec, source=source)
    assert tree.root_node.type == root
    assert not tree.root_node.has_error
    assert text(tree.root_node) == source.decode()
