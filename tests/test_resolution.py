from typing import Final
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.scip import IndexDocuments, index_meta
from librarian.shell.graph_nodes import index_for
from librarian.shell.infrastructure.graph import SQLiteHistory
from librarian.shell.infrastructure.index import document_versions
from librarian.shell.infrastructure.shared.database import connect
from tests.scip_fixtures import field_bytes, index, symbol_info
from tests.support import symbol
from tests.test_scip_edges import (
    BASE,
    BASE_SOURCE,
    CRATE,
    DEFINITION,
    RUST,
    SOURCE,
    F,
    document,
    occurrence,
)
lazy from librarian.shell.graph_nodes import Resolved

OTHER: Final = document("other.py", occurrence("local 0", 0, 4, 8, DEFINITION))
UNRELATED: Final = ("other.py", BASE_SOURCE)


def _source(data: bytes, *sources: tuple[str, bytes]) -> IndexDocuments:
    return IndexDocuments(
        versions=FrozenList(document_versions(data)),
        meta=index_meta(
            None,
            commands=FrozenList(),
            sources=FrozenOrderedDict(sources),
            data=data,
        ),
    )


def _refresh(
    tmp_path: Path, before: IndexDocuments, *, after: IndexDocuments
) -> Resolved:
    tmp_path.mkdir(exist_ok=True)
    database = tmp_path / "nodes.db"

    def original() -> IndexDocuments:
        return before

    def edited() -> IndexDocuments:
        return after

    with connect(database) as db:
        _ = index_for(
            SQLiteHistory(db=db), "before", contents=original, previous=None
        )
    with connect(database) as reopened:
        store = SQLiteHistory(db=reopened)
        updated = index_for(store, "after", contents=edited, previous="before")
        fresh = index_for(
            store, "clean", contents=after.contents, previous=None
        )
        assert updated.index == fresh.index
        assert updated.id == fresh.id
        return updated


CALLER: Final = document(
    "a.py", occurrence(F, 3, 4, 5, DEFINITION), occurrence(BASE, 4, 11, 13)
)
PROVIDER: Final = document("b.py", occurrence(BASE, 0, 4, 8, DEFINITION))
SOURCES: Final = (("a.py", SOURCE), ("b.py", BASE_SOURCE), UNRELATED)


def test_an_unresolved_call_gains_a_target_and_loses_it_again(
    tmp_path: Path,
) -> None:
    missing = _source(index(CALLER, OTHER), ("a.py", SOURCE), UNRELATED)
    present = _source(index(CALLER, PROVIDER, OTHER), *SOURCES)
    added = _refresh(tmp_path, missing, after=present)
    assert FrozenOrderedSet(added.loaded) == FrozenOrderedSet(("a.py", "b.py"))
    assert FrozenList(edge.dst for edge in present.contents().edges) == (
        symbol("b.py::base"),
    )
    removed = _refresh(tmp_path / "removed", present, after=missing)
    assert FrozenList(removed.loaded) == ("a.py",)
    assert "b.py" not in removed.index.files


def test_a_changed_definition_owner_redirects_a_caller_with_the_same_scip_bytes(
    tmp_path: Path,
) -> None:
    data = index(CALLER, PROVIDER, OTHER)
    moved = _source(
        data,
        ("a.py", SOURCE),
        ("b.py", BASE_SOURCE.replace(b"base", b"cost")),
        UNRELATED,
    )
    updated = _refresh(tmp_path, _source(data, *SOURCES), after=moved)
    assert FrozenOrderedSet(updated.loaded) == FrozenOrderedSet((
        "a.py",
        "b.py",
    ))
    assert FrozenList(edge.dst for edge in moved.contents().edges) == (
        symbol("b.py::cost"),
    )


def test_a_scip_only_edit_keeps_dependencies_as_context_and_skips_their_other_users(
    tmp_path: Path,
) -> None:
    sibling = document("c.py", occurrence(BASE, 4, 11, 13))
    sources = (*SOURCES, ("c.py", SOURCE))
    before = _source(
        index(document("a.py"), PROVIDER, sibling, OTHER), *sources
    )
    after = _source(index(CALLER, PROVIDER, sibling, OTHER), *sources)
    assert FrozenList(_refresh(tmp_path, before, after=after).loaded) == (
        "a.py",
    )


def test_changing_a_member_of_a_cycle_reaches_its_callers_once(
    tmp_path: Path,
) -> None:
    recursive = document(
        "b.py", occurrence(BASE, 0, 4, 8, DEFINITION), occurrence(F, 1, 11, 12)
    )
    user = document("user.py", occurrence(F, 1, 11, 12))
    data = index(CALLER, recursive, user, OTHER)
    original = _source(data, *SOURCES, ("user.py", BASE_SOURCE))
    after = _source(
        data,
        ("b.py", BASE_SOURCE.replace(b"0", b"1")),
        ("a.py", SOURCE),
        ("user.py", BASE_SOURCE),
        UNRELATED,
    )
    updated = _refresh(tmp_path, original, after=after)
    assert FrozenOrderedSet(updated.loaded) == FrozenOrderedSet((
        "a.py",
        "b.py",
        "user.py",
    ))


def test_a_new_inherited_constructor_reaches_an_unchanged_call(
    tmp_path: Path,
) -> None:
    base = "py base/Base#"
    child = "py child/Child#"
    relationship = document(
        "relation.py", infos=field_bytes(3, symbol_info(child, base))
    )
    defined = document("child.py", occurrence(child, 0, 6, 11, DEFINITION))
    construction = document("main.py", occurrence(child, 0, 0, 5))
    top = occurrence(base, 0, 6, 10, DEFINITION)
    method = occurrence(f"{base}__init__().", 1, 8, 16, DEFINITION)
    sources = (
        ("base.py", b"class Base:\n    def __init__(self): pass\n"),
        ("child.py", b"class Child: pass\n"),
        ("main.py", b"Child()\n"),
        UNRELATED,
    )
    same = (defined, relationship, construction, OTHER)
    before = _source(index(document("base.py", top), *same), *sources)
    after = _source(index(document("base.py", top, method), *same), *sources)
    updated = _refresh(tmp_path, before, after=after)
    assert symbol("base.py::Base.__init__") in FrozenList(
        edge.dst for edge in after.contents().edges
    )
    assert FrozenOrderedSet(updated.loaded) == FrozenOrderedSet((
        "base.py",
        "child.py",
        "main.py",
    ))


def test_a_rust_trait_method_reaches_its_implementation_in_another_file(
    tmp_path: Path,
) -> None:
    trait = document(
        "trait.rs", occurrence(CRATE + "Priced#price().", 1, 7, 12, DEFINITION)
    )
    implementation = document(
        "lib.rs",
        occurrence(CRATE + "impl#[Item][Priced]price().", 6, 7, 12, DEFINITION),
    )
    sources = (("trait.rs", RUST), ("lib.rs", RUST), UNRELATED)
    before = _source(
        index(document("trait.rs"), implementation, OTHER), *sources
    )
    after = _source(index(trait, implementation, OTHER), *sources)
    updated = _refresh(tmp_path, before, after=after)
    assert after.contents().edges
    assert FrozenOrderedSet(updated.loaded) == FrozenOrderedSet((
        "trait.rs",
        "lib.rs",
    ))


def test_reordered_competing_providers_rebind_the_caller(
    tmp_path: Path,
) -> None:
    duplicate = document("c.py", occurrence(BASE, 0, 4, 8, DEFINITION))
    sources = (*SOURCES, ("c.py", BASE_SOURCE))
    first = _source(index(CALLER, PROVIDER, duplicate), *sources)
    second = _source(index(CALLER, duplicate, PROVIDER), *sources)
    assert first.contents().edges != second.contents().edges
    _ = _refresh(tmp_path, first, after=second)


def test_duplicate_documents_resolve_together(tmp_path: Path) -> None:
    before = _source(index(CALLER, PROVIDER, OTHER), *SOURCES)
    after = _source(index(CALLER, document("a.py"), PROVIDER, OTHER), *SOURCES)
    assert FrozenOrderedSet(
        _refresh(tmp_path, before, after=after).loaded
    ) == FrozenOrderedSet(("a.py", "b.py", "other.py"))


def test_an_unnamed_base_cannot_narrow_constructor_lookup(
    tmp_path: Path,
) -> None:
    child = "py child/Child#"
    relationship = document(
        "child.py",
        occurrence(child, 0, 6, 11, DEFINITION),
        infos=field_bytes(3, symbol_info(child, "")),
    )
    construction = document("main.py", occurrence(child, 0, 0, 5))
    method = occurrence("__init__().", 0, 4, 12, DEFINITION)
    sources = (
        ("base.py", b"def __init__(self): pass\n"),
        ("child.py", b"class Child: pass\n"),
        ("main.py", b"Child()\n"),
    )
    before = _source(
        index(document("base.py"), relationship, construction), *sources
    )
    after = _source(
        index(document("base.py", method), relationship, construction), *sources
    )
    updated = _refresh(tmp_path, before, after=after)
    assert "main.py" in updated.loaded
    assert symbol("base.py::__init__") in FrozenList(
        edge.dst for edge in after.contents().edges
    )


def test_a_type_alias_reaches_implicit_dispatch_by_qualified_module_name(
    tmp_path: Path,
) -> None:
    module = "scip-python python pkg 1 types/"
    imported = "scip-python python alternate 2 types/"
    label = "scip-python python pkg 1 event/Label#"
    definition = occurrence(module, 0, 5, 7, DEFINITION)
    provider = document(
        "event.py",
        occurrence(label, 0, 6, 11, DEFINITION),
        occurrence(f"{label}__str__().", 1, 8, 15, DEFINITION),
    )
    reader = document(
        "reader.py",
        occurrence(imported, 1, 14, 16),
        occurrence("local 0", 1, 11, 12, DEFINITION),
        occurrence("local 0", 2, 15, 16),
    )
    sources = (
        ("event.py", b"class Label:\n    def __str__(self): return 'label'\n"),
        ("types.py", b"type Id = Label\n"),
        (
            "reader.py",
            b"from types import Id\ndef render(x: Id):\n    return str(x)\n",
        ),
        UNRELATED,
    )
    same = (provider, reader, OTHER)
    before = _source(index(document("types.py", definition), *same), *sources)
    alias = document("types.py", definition, occurrence(label, 0, 10, 15))
    after = _source(index(alias, *same), *sources)
    updated = _refresh(tmp_path, before, after=after)
    assert symbol("event.py::Label.__str__") in FrozenList(
        edge.dst for edge in after.contents().edges
    )
    assert FrozenOrderedSet(updated.loaded) == FrozenOrderedSet((
        "types.py",
        "reader.py",
    ))
