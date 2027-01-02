from compression.zstd import compress, decompress
from functools import partial
from typing import Final
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
lazy from std.collections import OrderedSequence

from librarian.core.indexers import RUST_ANALYZER
from librarian.core.resync import SyncedFilePath
from librarian.core.scip import IndexMeta, Snapshot, SnapshotRef, index_meta
from librarian.core.sync import read_files
from librarian.shell.graph_nodes import index_for
from librarian.shell.history_objects import restored
from librarian.shell.index_inputs import IndexDocuments
from librarian.shell.index_wire import EncodedMeta, StoredMeta
from librarian.shell.infrastructure.graph import (
    GraphStore,
    SQLiteHistory,
    updating,
)
from librarian.shell.infrastructure.index.store import (
    BuildRequest,
    IndexPart,
    index_documents,
)
from librarian.shell.infrastructure.shared.database import connect
from librarian.shell.resolution_nodes import GRAPH
from tests import index_builds
from tests.calls import CallLog, call
from tests.indexer import DISCOUNTED, RecordedIndex
from tests.recorded import present, stored
from tests.scip_fixtures import field_bytes, index, symbol_info
from tests.support import entry, sample, symbol
from tests.test_scip_edges import (
    BASE,
    BASE_SOURCE,
    CRATE,
    DEFINITION,
    RUST,
    RUST_TEST,
    SHARED,
    SOURCE,
    F,
    document,
    enclosing,
    occurrence,
    rust_test,
)
lazy from librarian.core.digests import Digest
lazy from librarian.shell.graph_nodes import Resolved
lazy from librarian.shell.history_objects import Object
lazy from librarian.shell.index_inputs import Documents, IndexInput
lazy from librarian.shell.index_wire import WireSnapshot
lazy from librarian.shell.infrastructure.index.store import IndexView

OTHER: Final = document("other.py", occurrence("local 0", 0, 4, 8, DEFINITION))
UNRELATED: Final = ("other.py", BASE_SOURCE)


def _stored(meta: IndexMeta) -> StoredMeta:
    encoded = EncodedMeta.of(meta)
    return StoredMeta(meta=encoded.manifest, snapshots=encoded.additions)


def _part(
    data: bytes,
    *sources: tuple[str, bytes],
    prefix: str = "",
) -> IndexPart:
    meta = index_meta(
        None,
        commands=FrozenList(),
        sources=FrozenOrderedDict.of_pairs(sources),
        data=data,
    )
    return IndexPart(data=data, stored=_stored(meta), prefix=prefix)


def _source(data: bytes, *sources: tuple[str, bytes]) -> IndexDocuments:
    return index_documents(_part(data, *sources))


def _observed(source: IndexDocuments, *, log: CallLog) -> IndexDocuments:
    def read(nodes: OrderedSequence[Object]) -> Documents:
        found = source.read(nodes)
        for doc in found.values():
            log.add("document", doc.relative_path)
        return found

    def snapshot(key: Digest) -> WireSnapshot:
        found = source.stored(key)
        log.add("snapshot", str(found.path))
        return found

    return amend(source, to(IndexDocuments, read=read, stored=snapshot))


def _refresh(
    tmp_path: Path,
    before: IndexDocuments,
    *,
    after: IndexDocuments,
    unread: str | None = None,
    log: CallLog | None = None,
) -> Resolved:
    tmp_path.mkdir(exist_ok=True)
    database = tmp_path / "nodes.db"

    def original() -> IndexDocuments:
        return before

    def edited() -> IndexDocuments:
        return _observed(after, log=log) if log is not None else after

    def clean() -> IndexInput:
        if RUST_ANALYZER in after.meta.indexers:
            return after
        return after.contents()

    with connect(database) as db:
        _ = index_for(
            SQLiteHistory(db=db), "before", contents=original, previous=None
        )
    with connect(database) as reopened:
        store = SQLiteHistory(db=reopened)
        if unread is not None:
            key = entry(store.roots(), "analysis/6/before")
            graph = restored(store, key, codec=GRAPH)
            with reopened:
                _ = reopened.execute(
                    "UPDATE history_objects SET data = ? WHERE id = ?",
                    (b"unavailable", entry(graph.facts, unread)),
                )
        updated = index_for(store, "after", contents=edited, previous="before")
        fresh = index_for(store, "clean", contents=clean, previous=None)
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
    assert FrozenOrderedSet.of(added.loaded) == FrozenOrderedSet("a.py", "b.py")
    assert FrozenList.of(edge.dst for edge in present.contents().edges) == (
        symbol("b.py::base"),
    )
    removed = _refresh(
        tmp_path / "removed", present, after=missing, unread="other.py"
    )
    assert FrozenList.of(removed.loaded) == ("a.py",)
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
    log = CallLog()
    updated = _refresh(tmp_path, _source(data, *SOURCES), after=moved, log=log)
    assert log.calls == FrozenList(
        call("document", "b.py"),
        call("snapshot", "b.py"),
        call("document", "a.py"),
        call("snapshot", "a.py"),
    )
    assert FrozenOrderedSet.of(updated.loaded) == FrozenOrderedSet(
        "a.py", "b.py"
    )
    assert FrozenList.of(edge.dst for edge in moved.contents().edges) == (
        symbol("b.py::cost"),
    )


def test_new_parse_facts_invalidate_a_lookup_with_unchanged_source_and_scip(
    tmp_path: Path,
) -> None:
    before = _source(index(CALLER, PROVIDER, OTHER), *SOURCES)
    original = before.contents().meta
    meta = amend(
        original,
        to(
            IndexMeta[Snapshot],
            files=FrozenList.of(
                amend(snap, to(Snapshot, imports=FrozenList(5)))
                if str(snap.path) == "a.py"
                else snap
                for snap in original.files
            ),
        ),
    )
    after = index_documents(
        IndexPart(data=index(CALLER, PROVIDER, OTHER), stored=_stored(meta))
    )
    assert before.contents().edges
    assert not after.contents().edges
    updated = _refresh(tmp_path, before, after=after, unread="other.py")
    assert FrozenList.of(updated.loaded) == ("a.py",)


def test_a_scip_only_edit_keeps_dependencies_as_context_and_skips_their_other_users(
    tmp_path: Path,
) -> None:
    sibling = document("c.py", occurrence(BASE, 4, 11, 13))
    sources = (*SOURCES, ("c.py", SOURCE))
    encoded_index = index(document("a.py"), PROVIDER, sibling, OTHER)
    before = _source(encoded_index, *sources)
    after = _source(index(CALLER, PROVIDER, sibling, OTHER), *sources)
    log = CallLog()
    updated = _refresh(tmp_path, before, after=after, log=log)
    assert FrozenList.of(updated.loaded) == ("a.py",)
    assert log.calls == FrozenList(
        call("document", "a.py"), call("snapshot", "a.py")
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
    log = CallLog()
    updated = _refresh(tmp_path, original, after=after, unread="b.py", log=log)
    assert FrozenList.of(updated.loaded) == ("b.py",)
    assert not updated.recomputed
    assert log.calls == FrozenList(call("snapshot", "b.py"))


def test_a_new_provider_still_reaches_a_caller_with_an_edited_body(
    tmp_path: Path,
) -> None:
    body = SOURCE.replace(b"ff(x)", b"ff(1)")
    before = _source(index(CALLER, OTHER), ("a.py", SOURCE), UNRELATED)
    after = _source(
        index(CALLER, PROVIDER, OTHER),
        ("a.py", body),
        ("b.py", BASE_SOURCE),
        UNRELATED,
    )
    updated = _refresh(tmp_path, before, after=after)
    assert FrozenOrderedSet.of(updated.loaded) == FrozenOrderedSet(
        "a.py", "b.py"
    )
    assert FrozenList.of(updated.recomputed) == ("a.py::f",)


def _mixed_documents() -> bytes:
    rust = document(
        "lib.rs",
        occurrence(CRATE + "Priced#price().", 1, 7, 12, DEFINITION),
        occurrence(CRATE + "impl#[Item][Priced]price().", 6, 7, 12, DEFINITION),
    )
    script = document(
        "main.ts",
        occurrence("local 0", 0, 13, 14, DEFINITION),
        occurrence("local 0", 1, 22, 23),
    )
    return index(rust, script)


def _mixed_sources() -> FrozenOrderedDict[str, bytes]:
    return FrozenOrderedDict[str, bytes](
        ("a.py", SOURCE),
        ("b.py", BASE_SOURCE),
        ("lib.rs", RUST),
        ("main.ts", sample("data/web/family.ts").encode()),
    )


def _mixed_build(
    tmp_path: Path,
) -> tuple[IndexView, FrozenOrderedDict[str, bytes]]:
    root = index_builds.project(tmp_path)
    inputs = _mixed_sources()
    for path, data in inputs.items():
        _ = (root / path).write_bytes(data)
    files = index_builds.files(tmp_path)
    built = index_builds.build(
        files,
        BuildRequest(
            root=root,
            plan=index_builds.plan("index"),
            indexer=RecordedIndex(
                data=index(CALLER, PROVIDER) + _mixed_documents()
            ),
        ),
        snapshot=partial(index_builds.taken, root, *inputs),
    )
    assert built is not None
    return built, inputs


def _resolved_claim(
    root: Path,
    *,
    source: IndexDocuments,
    stamp: str,
    log: CallLog,
) -> GraphStore:
    graph = amend(
        GraphStore.open(root / f"{stamp}.db"),
        to(
            GraphStore,
            claim_cache=root / "claim-resolution.zst",
        ),
    )
    observed = partial(_observed, source, log=log)
    with updating(graph) as writer:
        assert writer.load_index(stamp, contents=observed)
    _ = stored(graph, _mixed_sources())
    assert graph.synced().index == stamp
    return graph


def _compiler_outputs(root: Path) -> IndexDocuments:
    _ = _mixed_build(root)
    source = index_builds.files(root).view().load()
    assert isinstance(source, IndexDocuments)
    return source


def test_identical_compiler_documents_can_resolve_under_a_new_generation(
    tmp_path: Path,
) -> None:
    source = _compiler_outputs(tmp_path)
    fresh = CallLog()
    prior = _resolved_claim(tmp_path, source=source, stamp="first", log=fresh)
    assert fresh.calls
    restored_log = CallLog()
    current = _resolved_claim(
        tmp_path, source=source, stamp="second", log=restored_log
    )
    assert not restored_log.calls
    assert prior.synced().projection == current.synced().projection
    assert prior.symbol_edges() == current.symbol_edges()
    assert prior.symbol_edges()


def test_a_truncated_resolution_is_discarded_before_resolving_again(
    tmp_path: Path,
) -> None:
    source = _compiler_outputs(tmp_path)
    prior = _resolved_claim(
        tmp_path, source=source, stamp="first", log=CallLog()
    )
    path = tmp_path / "claim-resolution.zst"
    saved = path.read_bytes()
    _ = path.write_bytes(saved[:-6])
    rebuilt = CallLog()
    current = _resolved_claim(
        tmp_path, source=source, stamp="second", log=rebuilt
    )
    assert rebuilt.calls
    assert prior.symbol_edges() == current.symbol_edges()
    retry = CallLog()
    _ = _resolved_claim(tmp_path, source=source, stamp="third", log=retry)
    assert not retry.calls


def test_a_damaged_object_discards_the_entire_resolution(
    tmp_path: Path,
) -> None:
    source = _compiler_outputs(tmp_path)
    prior = _resolved_claim(
        tmp_path, source=source, stamp="first", log=CallLog()
    )
    path = tmp_path / "claim-resolution.zst"
    raw = decompress(path.read_bytes())
    damaged = raw[:-1] + b"!"
    _ = path.write_bytes(compress(damaged))
    rebuilt = CallLog()
    current = _resolved_claim(
        tmp_path, source=source, stamp="second", log=rebuilt
    )
    assert rebuilt.calls
    assert prior.symbol_edges() == current.symbol_edges()


def test_a_redirected_archive_stays_untouched(tmp_path: Path) -> None:
    source = _compiler_outputs(tmp_path)
    _ = _resolved_claim(tmp_path, source=source, stamp="first", log=CallLog())
    path = tmp_path / "claim-resolution.zst"
    other = path.rename(tmp_path / "other")
    previous = other.stat()
    path.symlink_to(other)
    log = CallLog()
    _ = _resolved_claim(tmp_path, source=source, stamp="second", log=log)
    assert log.calls
    assert path.is_symlink()
    assert other.stat() == previous


def test_same_compiler_documents_with_different_snapshot_inputs_resolve_again(
    tmp_path: Path,
) -> None:
    source = _compiler_outputs(tmp_path)
    _ = _resolved_claim(tmp_path, source=source, stamp="first", log=CallLog())
    changed = amend(
        source,
        to(
            IndexDocuments,
            meta=amend(
                source.meta, to(IndexMeta[SnapshotRef], commit="a" * 40)
            ),
        ),
    )
    log = CallLog()
    _ = _resolved_claim(tmp_path, source=changed, stamp="second", log=log)
    assert log.calls


def test_a_changed_compiler_document_invalidates_the_saved_resolution(
    tmp_path: Path,
) -> None:
    source = _compiler_outputs(tmp_path)
    prior = _resolved_claim(
        tmp_path, source=source, stamp="first", log=CallLog()
    )
    data = index(document("a.py"), PROVIDER) + _mixed_documents()
    alternate = _source(data, *_mixed_sources().items())
    changed = amend(source, to(IndexDocuments, versions=alternate.versions))
    log = CallLog()
    current = _resolved_claim(tmp_path, source=changed, stamp="second", log=log)
    assert log.calls
    assert prior.symbol_edges() != current.symbol_edges()
    reference = GraphStore.open(tmp_path / "fresh.db")
    with updating(reference) as writer:
        assert writer.load_index("independent", contents=changed.contents)
    _ = stored(reference, _mixed_sources())
    assert current.symbol_edges() == reference.symbol_edges()


def test_working_files_reuse_only_the_indexed_path_and_bytes(
    tmp_path: Path,
) -> None:
    built, inputs = _mixed_build(tmp_path)
    current = inputs | FrozenOrderedDict[str, bytes](
        ("a.py", SOURCE.replace(b"def f(", b"def g(")), ("copy.py", BASE_SOURCE)
    )
    graph = GraphStore.open(tmp_path / "working.db")
    with updating(graph) as writer:
        assert writer.load_index(built.state.stamp, contents=built.load)
        report = writer.store(
            present(current),
            read=partial(read_files, contents=current),
            prepared=built.working,
        )
    assert report.parsed == 2
    reference = GraphStore.open(tmp_path / "reference.db")
    _ = stored(reference, current)
    assert graph.stored_symbols() == reference.stored_symbols()


def test_a_fresh_build_resolves_from_the_parsed_inputs(
    tmp_path: Path,
) -> None:
    built, inputs = _mixed_build(tmp_path)
    fresh = built.load()
    reopened = index_builds.files(tmp_path).view()
    assert built.state == reopened.state
    assert not reopened.working
    assert isinstance(fresh, IndexDocuments)
    log = CallLog()
    observed = partial(_observed, fresh, log=log)
    with connect(tmp_path / "graph.db") as db:
        store = SQLiteHistory(db=db)
        current = index_for(store, "new", contents=observed, previous=None)
        persisted = index_for(
            store, "saved", contents=reopened.load, previous=None
        )
    assert current.index == persisted.index
    assert current.id == persisted.id
    assert current.index.files.keys() == inputs.keys()
    assert observed().contents() == reopened.contents()
    assert not log.calls


def test_a_rust_edit_rebuilds_bindings_without_reparsing_unchanged_sources(
    tmp_path: Path,
) -> None:
    original, inputs = _mixed_build(tmp_path)
    root = tmp_path / "proj"
    changed = RUST.replace(b"1.0", b"2.0")
    _ = (root / "lib.rs").write_bytes(changed)
    caller = document("a.py", occurrence(F, 3, 4, 5, DEFINITION))
    data = index(caller, PROVIDER) + _mixed_documents()
    updated = index_builds.build(
        index_builds.files(tmp_path),
        BuildRequest(
            root=root,
            plan=index_builds.plan("index"),
            indexer=RecordedIndex(data=data),
        ),
        snapshot=partial(index_builds.taken, root, *inputs),
    )
    assert updated is not None
    fresh = updated.load()
    assert isinstance(fresh, IndexDocuments)
    rebuilt = FrozenList.of(
        str(snap.path) for snap in fresh.parsed.snapshots.values()
    )
    assert rebuilt == ("lib.rs",)
    assert len(updated.working) == 1
    current = index_builds.taken(root, *inputs)
    independent = _source(data, *current.sources.items()).contents()
    result = updated.contents()
    assert result.meta.files == independent.meta.files
    assert original.contents().edges != result.edges
    assert result.edges == independent.edges


def test_a_partial_build_reads_only_the_retained_inputs(tmp_path: Path) -> None:
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    files = index_builds.files(tmp_path)
    indexer = index_builds.ShopIndex()
    _ = index_builds.shop_build(
        root, files=files, indexer=indexer, chosen=index_builds.PYTHON_SHOP
    )
    _ = (root / "item.py").write_text(DISCOUNTED)
    updated = index_builds.build(
        files,
        BuildRequest(root=root, plan=index_builds.PYTHON_SHOP, indexer=indexer),
        snapshot=partial(index_builds.taken, root, "item.py", "use.py"),
    )
    assert updated is not None
    inputs = index_builds.taken(root, "item.py", "use.py")
    graph = GraphStore.open(tmp_path / "graph.db")
    with updating(graph) as writer:
        report = writer.store(
            present(inputs.sources),
            read=partial(read_files, contents=inputs.sources),
            prepared=updated.working,
        )
    assert report.parsed == 1
    fresh = updated.load()
    assert isinstance(fresh, IndexDocuments)
    log = CallLog()
    assert _observed(fresh, log=log).contents() == files.view().contents()
    assert log.calls == FrozenList(
        call("document", "use.py"), call("snapshot", "use.py")
    )


def test_rust_and_typescript_body_changes_keep_their_compiler_bindings(
    tmp_path: Path,
) -> None:
    data = _mixed_documents()
    source = sample("data/web/family.ts").encode()
    before = _source(data, ("lib.rs", RUST), ("main.ts", source))
    after = _source(
        data,
        ("lib.rs", RUST.replace(b"1.0", b"2.0")),
        ("main.ts", source.replace(b"1", b"2")),
    )
    log = CallLog()
    updated = _refresh(tmp_path, before, after=after, unread="lib.rs", log=log)
    assert FrozenList.of(updated.loaded) == ("lib.rs", "main.ts")
    assert not updated.recomputed
    assert log.calls == FrozenList(
        call("snapshot", "lib.rs"), call("snapshot", "main.ts")
    )
    assert after.contents().edges == before.contents().edges
    assert after.contents().edges


def test_a_new_inherited_constructor_reaches_an_unchanged_call(
    tmp_path: Path,
) -> None:
    base = "py base/Base#"
    child = "py child/Child#"
    infos = field_bytes(3, symbol_info(child, base))
    relationship = document("relation.py", infos=infos)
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
    encoded_index = index(document("base.py", top), *same)
    before = _source(encoded_index, *sources)
    input_encoded_index = index(document("base.py", top, method), *same)
    after = _source(input_encoded_index, *sources)
    updated = _refresh(tmp_path, before, after=after)
    assert symbol("base.py::Base.__init__") in FrozenList.of(
        edge.dst for edge in after.contents().edges
    )
    assert FrozenOrderedSet.of(updated.loaded) == FrozenOrderedSet(
        "base.py", "main.py"
    )


def test_a_new_call_follows_the_return_type_and_base_without_reading_unrelated_facts(
    tmp_path: Path,
) -> None:
    factory = "py factory/make()."
    child = "py child/Child#"
    base = "py base/Base#"
    infos = field_bytes(3, symbol_info(child, base))
    providers = (
        document(
            "factory.py",
            occurrence(factory, 0, 4, 8, DEFINITION),
            occurrence(child, 0, 14, 19),
        ),
        document("child.py", occurrence(child, 0, 6, 11, DEFINITION)),
        document("relation.py", infos=infos),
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
    encoded_index = index(document("main.py"), *providers)
    before = _source(encoded_index, *sources)
    call = document("main.py", occurrence(factory, 0, 4, 8))
    after = _source(index(call, *providers), *sources)
    refreshed = _refresh(tmp_path, before, after=after, unread="b.py")
    assert FrozenList.of(refreshed.loaded) == ("main.py",)
    assert FrozenList.of(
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
    encoded_index = index(document("trait.rs"), implementation, OTHER)
    before = _source(encoded_index, *sources)
    after = _source(index(trait, implementation, OTHER), *sources)
    updated = _refresh(tmp_path, before, after=after)
    assert after.contents().edges
    assert FrozenOrderedSet.of(updated.loaded) == FrozenOrderedSet(
        "trait.rs", "lib.rs"
    )


def test_reordered_competing_providers_rebind_the_caller(
    tmp_path: Path,
) -> None:
    duplicate = document("c.py", occurrence(BASE, 0, 4, 8, DEFINITION))
    sources = (*SOURCES, ("c.py", BASE_SOURCE))
    first = _source(index(CALLER, PROVIDER, duplicate), *sources)
    second = _source(index(CALLER, duplicate, PROVIDER), *sources)
    assert first.contents().edges != second.contents().edges
    log = CallLog()
    _ = _refresh(tmp_path, first, after=second, log=log)
    assert log.calls == FrozenList(
        call("document", "a.py"), call("snapshot", "a.py")
    )


def _rust_source(data: bytes, *sources: tuple[str, bytes]) -> IndexDocuments:
    source = _source(data, *sources)
    meta = amend(
        source.meta,
        to(IndexMeta[SnapshotRef], indexers=FrozenList(RUST_ANALYZER)),
    )
    return amend(source, to(IndexDocuments, meta=meta))


def test_rust_collisions_only_invalidate_calls_without_local_evidence(
    tmp_path: Path,
) -> None:
    caller = document(
        "caller.rs",
        occurrence(CRATE + "use_it().", 0, 3, 9, DEFINITION),
        occurrence(SHARED, 0, 14, 19),
    )
    first = rust_test("first.rs")
    second = rust_test("second.rs")
    files = (
        ("first.rs", RUST_TEST),
        ("caller.rs", b"fn use_it() { alias(); }"),
    )
    original = _rust_source(index(first, caller), *files)
    duplicate = _rust_source(
        index(first, second, caller), *files, ("second.rs", RUST_TEST)
    )
    added = _refresh(tmp_path, original, after=duplicate)
    assert "first.rs" not in added.loaded
    uncertain = entry(added.loaded, SyncedFilePath("caller.rs"))
    assert not uncertain.definitions
    assert len(uncertain.references) == 2
    removed = _refresh(tmp_path / "removed", duplicate, after=original)
    assert "first.rs" not in removed.loaded
    recovered = entry(removed.loaded, SyncedFilePath("caller.rs"))
    assert FrozenList.of(item.symbol for item in recovered.definitions) == (
        "caller.rs::use_it",
    )
    assert len(recovered.references) == 1


RUST_CLONE: Final = CRATE + "impl#[Ticket][Clone]clone()."


def _rust_method_inputs(*declarations: bytes) -> IndexDocuments:
    library = "rust-analyzer cargo core 1.0.0 impl#[Option]unwrap()."
    rust = b"fn make() { x.clone(); }\nfn read() { x.unwrap(); }\n"
    consumer = document(
        "use.rs",
        occurrence(CRATE + "make().", 0, 3, 7, DEFINITION),
        occurrence(RUST_CLONE, 0, 14, 19),
        occurrence(CRATE + "read().", 1, 3, 7, DEFINITION),
        occurrence(library, 1, 14, 20),
    )
    files = (("lib.rs", b"fn clone() {}"), ("use.rs", rust))
    provider = document("lib.rs", *declarations)
    return _rust_source(index(provider, consumer), *files)


def test_rust_self_does_not_require_a_separate_method_definition(
    tmp_path: Path,
) -> None:
    path = "lib.rs"
    source = b"struct A;\nimpl A { fn make() -> Self { Self } }\n"
    root = occurrence(CRATE + "crate/", 0, 0, 9, DEFINITION)
    method = occurrence(CRATE + "impl#[A]make().", 1, 12, 16, DEFINITION)
    receiver = occurrence(CRATE + "impl#[A]", 1, 29, 33)
    previous = document(path, root, method)
    original = _rust_source(index(previous), (path, source))
    current = document(path, root, method, receiver + enclosing(1, 0, 37))
    updated = _rust_source(index(current), (path, source))
    resolved = _refresh(tmp_path, original, after=updated)
    loaded = entry(resolved.loaded, SyncedFilePath(path))
    assert FrozenList.of(item.symbol for item in loaded.definitions) == (
        "lib.rs::A.make",
    )


def test_only_missing_workspace_methods_reduce_rust_coverage(
    tmp_path: Path,
) -> None:
    root = occurrence(CRATE + "crate/", 0, 0, 12, DEFINITION)
    concrete = occurrence(RUST_CLONE, 0, 3, 8, DEFINITION)
    known = _rust_method_inputs(root, concrete)
    missing = _rust_method_inputs(root)
    external = _rust_method_inputs()
    dropped = _refresh(tmp_path, known, after=missing)
    lost = entry(dropped.loaded, SyncedFilePath("use.rs"))
    assert FrozenList.of(item.symbol for item in lost.definitions) == (
        "use.rs::read",
    )
    restored_index = _refresh(tmp_path / "regained", missing, after=known)
    regained = entry(restored_index.loaded, SyncedFilePath("use.rs"))
    assert len(regained.definitions) == 2
    imported = _refresh(tmp_path / "imported", external, after=missing)
    assert entry(imported.loaded, SyncedFilePath("use.rs")) == lost
    exported = _refresh(tmp_path / "exported", missing, after=external)
    covered = entry(exported.loaded, SyncedFilePath("use.rs"))
    assert len(covered.definitions) == 2


def test_a_new_call_uses_the_last_provider_even_when_an_earlier_one_was_edited(
    tmp_path: Path,
) -> None:
    last = document("c.py", occurrence(BASE, 0, 4, 8, DEFINITION))
    source_document = document("a.py", occurrence(F, 3, 4, 5, DEFINITION))
    encoded_index = index(
        PROVIDER,
        source_document,
        last,
        OTHER,
    )
    before = _source(
        encoded_index,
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
    assert FrozenList.of(edge.dst for edge in after.contents().edges) == (
        symbol("c.py::base"),
    )
    _ = _refresh(tmp_path, before, after=after, unread="other.py")


def test_an_identical_document_keeps_each_mount_distinct(
    tmp_path: Path,
) -> None:
    data = index(PROVIDER)
    local = _part(data, ("b.py", BASE_SOURCE))
    mounted = _part(data, ("@deps/lib/b.py", BASE_SOURCE), prefix="@deps/lib/")
    before = index_documents(local, mounted=FrozenList(mounted))
    after = index_documents(local)
    log = CallLog()
    updated = _refresh(tmp_path, before, after=after, log=log)
    assert FrozenList.of(updated.index.files) == ("b.py",)
    assert not updated.loaded
    assert not log.calls


def test_duplicate_documents_resolve_together(tmp_path: Path) -> None:
    before = _source(index(CALLER, PROVIDER, OTHER), *SOURCES)
    encoded_index = index(CALLER, document("a.py"), PROVIDER, OTHER)
    after = _source(encoded_index, *SOURCES)
    assert FrozenOrderedSet.of(
        _refresh(tmp_path, before, after=after).loaded
    ) == FrozenOrderedSet("a.py", "b.py", "other.py")


def test_an_unnamed_base_still_tracks_the_constructor_lookup(
    tmp_path: Path,
) -> None:
    child = "py child/Child#"
    infos = field_bytes(3, symbol_info(child, ""))
    relationship = document(
        "child.py",
        occurrence(child, 0, 6, 11, DEFINITION),
        infos=infos,
    )
    construction = document("main.py", occurrence(child, 0, 0, 5))
    method = occurrence("__init__().", 0, 4, 12, DEFINITION)
    sources = (
        ("base.py", b"def __init__(self): pass\n"),
        ("child.py", b"class Child: pass\n"),
        ("main.py", b"Child()\n"),
    )
    encoded_index = index(document("base.py"), relationship, construction)
    before = _source(encoded_index, *sources)
    input_encoded_index = index(
        document("base.py", method), relationship, construction
    )
    after = _source(input_encoded_index, *sources)
    updated = _refresh(tmp_path, before, after=after)
    assert "main.py" in updated.loaded
    assert symbol("base.py::__init__") in FrozenList.of(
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
    encoded_index = index(document("types.py", definition), *same)
    before = _source(encoded_index, *sources)
    alias = document("types.py", definition, occurrence(label, 0, 10, 15))
    after = _source(index(alias, *same), *sources)
    updated = _refresh(tmp_path, before, after=after)
    assert symbol("event.py::Label.__str__") in FrozenList.of(
        edge.dst for edge in after.contents().edges
    )
    assert FrozenOrderedSet.of(updated.loaded) == FrozenOrderedSet(
        "types.py", "reader.py"
    )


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
    assert FrozenList.of(updated.recomputed) == ("a.py::f",)
    assert FrozenList.of(
        (str(edge.src), str(edge.dst)) for edge in after.contents().edges
    ) == (
        ("a.py::f", "b.py::cost"),
        ("a.py::ff", "b.py::side"),
    )


def test_a_new_call_reuses_its_sibling_even_when_the_lines_shift(
    tmp_path: Path,
) -> None:
    source_document = document("a.py", occurrence(BASE, 8, 11, 12))
    encoded_index = index(source_document, PROVIDER)
    before = _source(
        encoded_index,
        ("a.py", SOURCE),
        ("b.py", BASE_SOURCE),
    )
    input_source_document = document(
        "a.py", occurrence(BASE, 9, 11, 12), occurrence(BASE, 5, 11, 13)
    )
    input_encoded_index = index(
        input_source_document,
        PROVIDER,
    )
    after = _source(
        input_encoded_index,
        ("a.py", b"\n" + SOURCE),
        ("b.py", BASE_SOURCE),
    )
    updated = _refresh(tmp_path, before, after=after)
    assert FrozenList.of(updated.recomputed) == ("a.py::f",)
    assert FrozenList.of(str(edge.src) for edge in after.contents().edges) == (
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
    assert method in FrozenList.of(edge.dst for edge in before.contents().edges)
    assert method not in FrozenList.of(
        edge.dst for edge in after.contents().edges
    )
    assert FrozenList.of(
        _refresh(tmp_path, before, after=after).recomputed
    ) == ("reader.py::f",)
