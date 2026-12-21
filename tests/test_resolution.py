from dataclasses import replace
from typing import Final
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.scip import IndexDocuments, index_meta
from librarian.shell.graph_nodes import index_for
from librarian.shell.index_wire import wire_index_meta
from librarian.shell.infrastructure.graph import SQLiteHistory
from librarian.shell.infrastructure.index import document_versions
from librarian.shell.infrastructure.shared.database import connect
from librarian.shell.resolution_nodes import GRAPH
from tests.scip_fixtures import field_bytes, index, symbol_info
from tests.support import entry, symbol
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
    meta = index_meta(
        None,
        commands=FrozenList(),
        sources=FrozenOrderedDict(sources),
        data=data,
    )
    stored = wire_index_meta(meta).stored()
    return IndexDocuments(
        versions=FrozenList(document_versions(data)),
        meta=stored.meta,
        snapshots=stored.snapshots,
    )


def _refresh(
    tmp_path: Path,
    before: IndexDocuments,
    *,
    after: IndexDocuments,
    unread: str | None = None,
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
        if unread is not None:
            graph = GRAPH.validate_json(
                store.read(entry(store.roots(), "analysis/4/before"))
            )
            with reopened:
                _ = reopened.execute(
                    "UPDATE history_objects SET data = ? WHERE id = ?",
                    (b"unavailable", entry(graph.facts, unread)),
                )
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
    added = _refresh(tmp_path, missing, after=present, unread="other.py")
    assert FrozenOrderedSet(added.loaded) == FrozenOrderedSet(("a.py", "b.py"))
    assert FrozenList(edge.dst for edge in present.contents().edges) == (
        symbol("b.py::base"),
    )
    removed = _refresh(
        tmp_path / "removed", present, after=missing, unread="other.py"
    )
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


def test_new_parse_facts_invalidate_a_lookup_with_unchanged_source_and_scip(
    tmp_path: Path,
) -> None:
    before = _source(index(CALLER, PROVIDER, OTHER), *SOURCES)
    meta = replace(
        before.meta,
        files=FrozenList(
            replace(snap, imports=FrozenList((5,)))
            if str(snap.path) == "a.py"
            else snap
            for snap in before.meta.files
        ),
    )
    stored = wire_index_meta(meta).stored()
    after = replace(before, meta=stored.meta, snapshots=stored.snapshots)
    assert before.contents().edges
    assert not after.contents().edges
    updated = _refresh(tmp_path, before, after=after, unread="other.py")
    assert FrozenList(updated.loaded) == ("a.py",)


def test_missing_snapshot_versions_force_a_fresh_resolution(
    tmp_path: Path,
) -> None:
    before = _source(index(CALLER, PROVIDER, OTHER), *SOURCES)
    after = replace(before, snapshots=FrozenOrderedDict())
    updated = _refresh(tmp_path, before, after=after)
    assert updated.loaded.keys() == updated.index.files.keys()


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


def test_a_body_edit_in_a_cycle_keeps_the_bindings_of_all_its_callers(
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
    assert FrozenList(updated.loaded) == ("b.py",)
    assert not updated.recomputed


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
        "main.py",
    ))


def test_a_new_call_follows_the_return_type_and_base_without_reading_unrelated_facts(
    tmp_path: Path,
) -> None:
    factory = "py factory/make()."
    child = "py child/Child#"
    base = "py base/Base#"
    providers = (
        document(
            "factory.py",
            occurrence(factory, 0, 4, 8, DEFINITION),
            occurrence(child, 0, 14, 19),
        ),
        document("child.py", occurrence(child, 0, 6, 11, DEFINITION)),
        document("relation.py", infos=field_bytes(3, symbol_info(child, base))),
        document(
            "base.py",
            occurrence(base, 0, 6, 10, DEFINITION),
            occurrence(f"{base}__str__().", 1, 8, 15, DEFINITION),
        ),
        PROVIDER,
    )
    sources = (
        ("factory.py", b"def make() -> Child: ...\n"),
        ("child.py", b"class Child: pass\n"),
        ("base.py", b"class Base:\n    def __str__(self): pass\n"),
        ("main.py", b"str(make())\n"),
        ("b.py", BASE_SOURCE),
    )
    before = _source(index(document("main.py"), *providers), *sources)
    call = document("main.py", occurrence(factory, 0, 4, 8))
    after = _source(index(call, *providers), *sources)
    refreshed = _refresh(tmp_path, before, after=after, unread="b.py")
    assert FrozenList(refreshed.loaded) == ("main.py",)
    assert FrozenList(
        edge.dst
        for edge in after.contents().edges
        if str(edge.src.path) == "main.py"
    ) == (symbol("factory.py::make"), symbol("base.py::Base.__str__"))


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


def test_a_new_call_uses_the_last_provider_even_when_an_earlier_one_was_edited(
    tmp_path: Path,
) -> None:
    last = document("c.py", occurrence(BASE, 0, 4, 8, DEFINITION))
    before = _source(
        index(
            PROVIDER,
            document("a.py", occurrence(F, 3, 4, 5, DEFINITION)),
            last,
            OTHER,
        ),
        *SOURCES,
        ("c.py", BASE_SOURCE),
    )
    after = _source(
        index(PROVIDER, CALLER, last, OTHER),
        ("a.py", SOURCE),
        ("b.py", BASE_SOURCE.replace(b"base", b"cost")),
        ("c.py", BASE_SOURCE),
        UNRELATED,
    )
    assert FrozenList(edge.dst for edge in after.contents().edges) == (
        symbol("c.py::base"),
    )
    _ = _refresh(tmp_path, before, after=after, unread="other.py")


def test_duplicate_documents_resolve_together(tmp_path: Path) -> None:
    before = _source(index(CALLER, PROVIDER, OTHER), *SOURCES)
    after = _source(index(CALLER, document("a.py"), PROVIDER, OTHER), *SOURCES)
    assert FrozenOrderedSet(
        _refresh(tmp_path, before, after=after).loaded
    ) == FrozenOrderedSet(("a.py", "b.py", "other.py"))


def test_an_unnamed_base_still_tracks_the_constructor_lookup(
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


def test_rebinding_one_of_two_functions_only_resolves_its_own_caller(
    tmp_path: Path,
) -> None:
    other = "py b/side()."
    callers = document(
        "a.py",
        occurrence(BASE, 4, 11, 13),
        occurrence(other, 8, 11, 12),
        occurrence(BASE, 4, 11, 13),
    )
    provider = document(
        "b.py",
        occurrence(BASE, 0, 4, 8, DEFINITION),
        occurrence(other, 2, 4, 8, DEFINITION),
    )
    data = index(callers, provider)
    source = BASE_SOURCE + b"def side(): return 2\n"
    before = _source(data, ("a.py", SOURCE), ("b.py", source))
    after = _source(
        data, ("a.py", SOURCE), ("b.py", source.replace(b"base", b"cost"))
    )
    updated = _refresh(tmp_path, before, after=after)
    assert FrozenList(updated.recomputed) == ("a.py::f",)
    assert FrozenList(
        (str(edge.src), str(edge.dst)) for edge in after.contents().edges
    ) == (
        ("a.py::f", "b.py::cost"),
        ("a.py::ff", "b.py::side"),
    )


def test_a_new_call_reuses_its_sibling_even_when_the_lines_shift(
    tmp_path: Path,
) -> None:
    before = _source(
        index(document("a.py", occurrence(BASE, 8, 11, 12)), PROVIDER),
        ("a.py", SOURCE),
        ("b.py", BASE_SOURCE),
    )
    after = _source(
        index(
            document(
                "a.py", occurrence(BASE, 9, 11, 12), occurrence(BASE, 5, 11, 13)
            ),
            PROVIDER,
        ),
        ("a.py", b"\n" + SOURCE),
        ("b.py", BASE_SOURCE),
    )
    updated = _refresh(tmp_path, before, after=after)
    assert FrozenList(updated.recomputed) == ("a.py::f",)
    assert FrozenList(str(edge.src) for edge in after.contents().edges) == (
        "a.py::ff",
        "a.py::f",
    )


def test_removing_a_generic_alias_drops_the_implicit_element_method(
    tmp_path: Path,
) -> None:
    module = "scip-python python pkg 1 types/"
    sequence = "scip-python python python-stdlib 3.12 typing/Sequence#"
    label = "scip-python python pkg 1 event/Label#"
    alias = document(
        "types.py",
        occurrence(module, 0, 5, 9, DEFINITION),
        occurrence(sequence, 0, 15, 23),
    )
    provider = document(
        "event.py",
        occurrence(label, 0, 6, 11, DEFINITION),
        occurrence(f"{label}__str__().", 1, 8, 15, DEFINITION),
    )
    reader = document(
        "reader.py",
        occurrence("local 0", 0, 6, 11, DEFINITION),
        occurrence(module, 0, 13, 17),
        occurrence(label, 0, 18, 23),
        occurrence("local 1", 1, 16, 17),
        occurrence("local 1", 1, 23, 24, DEFINITION),
        occurrence("local 0", 1, 28, 33),
    )
    sources = (
        ("event.py", b"class Label:\n    def __str__(self): return 'label'\n"),
        (
            "reader.py",
            b"def f(items: Held[Label]):\n    return [str(x) for x in items]\n",
        ),
    )
    before = _source(
        index(alias, provider, reader),
        *sources,
        ("types.py", b"type Held[T] = Sequence[T]\n"),
    )
    after = _source(index(provider, reader), *sources)
    method = symbol("event.py::Label.__str__")
    assert method in FrozenList(edge.dst for edge in before.contents().edges)
    assert method not in FrozenList(edge.dst for edge in after.contents().edges)
    assert FrozenList(_refresh(tmp_path, before, after=after).recomputed) == (
        "reader.py::f",
    )
