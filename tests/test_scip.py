from functools import partial
from typing import Final
lazy from pathlib import Path

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.result import raised
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.codemap import code_symbols
from librarian.core.digests import Digest
from librarian.core.edges import Edge, EdgeKind, Evidence
from librarian.core.scip import (
    IndexContents,
    SymbolHashes,
    decode_index,
    exact_symbols,
    index_meta,
    scip_edges,
)
from librarian.core.symbols import Position, SymbolId
from librarian.shell.infrastructure.graph import GraphStore
from tests.recorded import stored
from tests.scip_fixtures import (
    CALLER,
    IMPL_SRC,
    TOTAL,
    OccurrenceRole,
    Range,
    RangeEncoding,
    billing_index,
    doc,
    field_bytes,
    index,
    occ,
    symbol_info,
)
from tests.support import BILLING, entry, sample, symbol


def _hashes(sid: SymbolId, signature: str, body: str) -> SymbolHashes:
    return SymbolHashes(id=sid, signature=Digest(signature), body=Digest(body))


def contents(data: bytes, sources: OrderedMapping[str, str]) -> IndexContents:
    meta = index_meta(
        None,
        commands=FrozenList(),
        sources=FrozenOrderedDict(
            (path, source.encode()) for path, source in sources.items()
        ),
    )
    decoded = raised(decode_index(data))
    return IndexContents(edges=scip_edges(decoded, meta=meta), meta=meta)


def edges(data: bytes, sources: OrderedMapping[str, str]) -> FrozenList[Edge]:
    return contents(data, sources).edges


ORIGINAL: Final = FrozenOrderedDict[str, str]((
    ("billing.py", BILLING),
    ("caller.py", CALLER),
))


def encoded(sources: OrderedMapping[str, str]) -> OrderedMapping[str, bytes]:
    return FrozenOrderedDict(
        (path, source.encode()) for path, source in sources.items()
    )


def named_graph(
    tmp_path: Path,
    sources: OrderedMapping[str, str] = ORIGINAL,
) -> GraphStore:
    graph = GraphStore.open(tmp_path / "graph.db")
    _ = stored(graph, encoded(sources))
    return graph


def indexed_graph(tmp_path: Path) -> GraphStore:
    graph = GraphStore.open(tmp_path / "graph.db")
    new_contents = partial(contents, billing_index(), ORIGINAL)
    with graph.updating() as writer:
        assert writer.load_index("fixture", contents=new_contents)
    _ = stored(graph, encoded(ORIGINAL))
    return graph


def edited_graph(tmp_path: Path, path_text: str, source: str) -> GraphStore:
    graph = indexed_graph(tmp_path)
    input_encoded = encoded(
        FrozenOrderedDict((*ORIGINAL.items(), (path_text, source)))
    )
    _ = stored(
        graph,
        input_encoded,
        mtime_ns=1,
    )
    return graph


def dependents(graph: GraphStore, symbol_id: SymbolId) -> OrderedSet[SymbolId]:
    return FrozenOrderedSet(edge.src for edge in graph.edges_to(symbol_id))


def dependencies(
    graph: GraphStore,
    symbol_id: SymbolId,
) -> OrderedSet[SymbolId]:
    return FrozenOrderedSet(edge.dst for edge in graph.edges_from(symbol_id))


def named(graph: GraphStore, *path_names: str) -> OrderedSet[str]:
    found = code_symbols(graph.stored_symbols())
    return FrozenOrderedSet(
        path
        for path in path_names
        for symbol in found
        if str(symbol.id.path) == path and not graph.is_exact(symbol.id)
    )


def users(
    found: OrderedSequence[Edge],
    symbol_id: SymbolId,
) -> OrderedSet[SymbolId]:
    return FrozenOrderedSet(edge.src for edge in found if edge.dst == symbol_id)


@pytest.mark.parametrize("encoding", FrozenList(RangeEncoding))
def test_decoder_reads_both_range_encodings(encoding: RangeEncoding) -> None:
    decoded = decode_index(billing_index(encoding=encoding))
    documents = raised(decoded)
    assert [d.relative_path for d in documents] == ["billing.py", "caller.py"]
    first, *rest = next(iter(documents)).occurrences
    assert (first.symbol, first.is_definition, first.start, first.end) == (
        TOTAL,
        True,
        Position(line=6, column=4),
        Position(line=6, column=9),
    )
    _, _, reference, *_ = rest
    assert not reference.is_definition


def test_scip_graph_is_exact(tmp_path: Path) -> None:
    graph = indexed_graph(tmp_path)
    assert dependents(graph, symbol("billing.py::total")) == FrozenOrderedSet((
        symbol("billing.py::Invoice.amount"),
        symbol("caller.py::report"),
    ))
    assert dependents(
        graph, symbol("billing.py::Invoice.amount")
    ) == FrozenOrderedSet((symbol("billing.py::Invoice.vat"),))
    assert dependencies(graph, symbol("caller.py::report")) == FrozenOrderedSet((
        symbol("billing.py::total"),
    ))


def test_names_miss_aliased_calls(tmp_path: Path) -> None:
    graph = named_graph(tmp_path)
    assert symbol("caller.py::report") not in dependents(
        graph, symbol("billing.py::total")
    )


def test_typed_edges(tmp_path: Path) -> None:
    graph = indexed_graph(tmp_path)
    found = FrozenOrderedSet(
        (e.src, e.kind) for e in graph.edges_to(symbol("billing.py::total"))
    )
    assert found == FrozenOrderedSet((
        (symbol("billing.py::Invoice.amount"), EdgeKind.CALL),
        (symbol("caller.py::report"), EdgeKind.CALL),
    ))


def test_fully_fresh_index_is_exact_everywhere(tmp_path: Path) -> None:
    assert not named(indexed_graph(tmp_path), "billing.py", "caller.py")


LATE: Final = """\
from billing import total


def late(items):
    return total(items)
"""


def test_a_current_index_serves_indexed_files_without_names(
    tmp_path: Path,
) -> None:
    graph = indexed_graph(tmp_path)
    assert not graph.edges_to(symbol("caller.py::total"))
    assert all(
        edge.evidence is Evidence.SCIP
        for edge in graph.edges_to(symbol("billing.py::total"))
    )
    assert not named(graph, "billing.py", "caller.py")


def test_a_caller_added_after_the_build_links_by_no_name(
    tmp_path: Path,
) -> None:
    graph = edited_graph(tmp_path, "late.py", LATE)
    assert dependents(graph, symbol("billing.py::total")) == FrozenOrderedSet((
        symbol("billing.py::Invoice.amount"),
        symbol("caller.py::report"),
    ))
    assert not graph.edges_to(symbol("caller.py::total"))
    assert not graph.edges_from(symbol("late.py::late"))
    assert named(graph, "billing.py", "caller.py", "late.py") == (
        FrozenOrderedSet(("late.py",))
    )


def test_a_file_of_a_language_the_index_missed_links_by_name(
    tmp_path: Path,
) -> None:
    graph = edited_graph(
        tmp_path,
        "late.ts",
        sample("data/web/late.ts"),
    )
    found = FrozenOrderedDict(
        (e.src, e.evidence) for e in graph.edges_to(symbol("billing.py::total"))
    )
    assert entry(found, symbol("late.ts::late")) is Evidence.NAME


def test_a_symbol_is_exact_when_the_index_saw_its_hashes() -> None:
    same = _hashes(symbol("a.py::f"), "h", "b")
    symbols = (
        same,
        _hashes(symbol("a.py::g"), "h", "new"),
        _hashes(symbol("a.py::k"), "new", "b"),
        _hashes(symbol("b.py::n"), "h", "b"),
    )
    indexed = (
        same,
        _hashes(symbol("a.py::g"), "h", "old"),
        _hashes(symbol("a.py::k"), "old", "b"),
    )
    assert exact_symbols(
        FrozenList(symbols), indexed=FrozenList(indexed)
    ) == FrozenList((symbol("a.py::f"),))


def test_an_edited_symbol_links_to_no_same_named_symbol_elsewhere(
    tmp_path: Path,
) -> None:
    graph = edited_graph(
        tmp_path,
        "billing.py",
        BILLING.replace("self.amount() * RATE", "total(self.items) * RATE"),
    )
    assert not graph.edges_to(symbol("caller.py::total"))
    assert named(graph, "billing.py", "caller.py") == FrozenOrderedSet((
        "billing.py",
    ))


def test_edited_file_keeps_exact_edges_for_untouched_symbols(
    tmp_path: Path,
) -> None:
    graph = edited_graph(
        tmp_path,
        "caller.py",
        "# moved\n\n" + CALLER + "\n\ndef again():\n    return total(1)\n",
    )
    assert graph.is_exact(symbol("caller.py::report"))
    assert not graph.is_exact(symbol("caller.py::again"))
    assert FrozenOrderedDict(
        (e.src, e.evidence) for e in graph.edges_to(symbol("billing.py::total"))
    ) == FrozenOrderedDict((
        (symbol("billing.py::Invoice.amount"), Evidence.SCIP),
        (symbol("caller.py::report"), Evidence.SCIP),
    ))


def test_edited_body_drops_its_scip_edges(tmp_path: Path) -> None:
    graph = edited_graph(
        tmp_path, "caller.py", CALLER.replace("return t(inv.items)", "return 0")
    )
    assert not graph.is_exact(symbol("caller.py::report"))
    assert symbol("caller.py::report") not in dependents(
        graph, symbol("billing.py::total")
    )


def test_edited_definition_file_still_maps_through_snapshot(
    tmp_path: Path,
) -> None:
    graph = edited_graph(tmp_path, "billing.py", "\n\n" + BILLING)
    assert FrozenOrderedSet((
        symbol("billing.py::Invoice.amount"),
        symbol("caller.py::report"),
    )) <= dependents(graph, symbol("billing.py::total"))


def test_no_index_means_names(tmp_path: Path) -> None:
    graph = named_graph(tmp_path, FrozenOrderedDict((("billing.py", BILLING),)))
    assert FrozenOrderedSet(
        e.evidence for e in graph.edges_to(symbol("billing.py::total"))
    ) == FrozenOrderedSet(("name",))
    assert symbol("billing.py::Invoice.amount") in dependents(
        graph, symbol("billing.py::total")
    )


def test_a_reference_to_a_module_links_nothing() -> None:
    document = doc(
        "mod.py",
        occ(
            "py . mod/",
            Range(line=0, start=0, end=0),
            role=OccurrenceRole.DEFINITION,
        ),
        occ(
            "py . mod/total().",
            Range(line=0, start=4, end=9),
            role=OccurrenceRole.DEFINITION,
        ),
    )
    parsed_document = doc(
        "caller.py", occ("py . mod/", Range(line=0, start=5, end=12))
    )
    data = index(
        document,
        parsed_document,
    )
    found = edges(
        data,
        FrozenOrderedDict((
            ("mod.py", "def total(items):\n    return items\n"),
            ("caller.py", CALLER),
        )),
    )
    assert not found


def test_is_implementation_relationship_links_impl_to_contract() -> None:
    base, override = "py . impl/Priced#price().", "py . impl/Book#price()."
    occurrences = (
        occ(
            "py . impl/Priced#",
            Range(line=0, start=6, end=12),
            role=OccurrenceRole.DEFINITION,
        ),
        occ(
            base, Range(line=1, start=8, end=13), role=OccurrenceRole.DEFINITION
        ),
        occ(
            "py . impl/Book#",
            Range(line=5, start=6, end=10),
            role=OccurrenceRole.DEFINITION,
        ),
        occ(
            override,
            Range(line=6, start=8, end=13),
            role=OccurrenceRole.DEFINITION,
        ),
    )
    document = (
        field_bytes(1, b"impl.py")
        + b"".join(field_bytes(2, o) for o in occurrences)
        + field_bytes(3, symbol_info(override, base))
    )
    encoded_index = index(field_bytes(2, document))
    found = edges(
        encoded_index,
        FrozenOrderedDict((("impl.py", IMPL_SRC),)),
    )
    assert symbol("impl.py::Book.price") in users(
        found, symbol("impl.py::Priced.price")
    )


def test_rust_trait_impl_derived_from_symbol_names() -> None:
    source = "pub trait Priced {\n    fn price(&self) -> f64;\n}\n\nimpl Priced for Item {\n    fn price(&self) -> f64 {\n        1.0\n    }\n}\n"
    analyzer = "rust-analyzer cargo shop 0.1.0 "
    document = doc(
        "lib.rs",
        occ(
            analyzer + "Priced#",
            Range(line=0, start=10, end=16),
            role=OccurrenceRole.DEFINITION,
        ),
        occ(
            analyzer + "Priced#price().",
            Range(line=1, start=7, end=12),
            role=OccurrenceRole.DEFINITION,
        ),
        occ(
            analyzer + "impl#[Item][Priced]price().",
            Range(line=5, start=7, end=12),
            role=OccurrenceRole.DEFINITION,
        ),
    )
    data = index(document)
    found = edges(data, FrozenOrderedDict((("lib.rs", source),)))
    assert users(found, symbol("lib.rs::Priced.price")) == FrozenOrderedSet((
        symbol("lib.rs::Item as Priced.price"),
    ))
