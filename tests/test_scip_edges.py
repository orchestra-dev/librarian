from typing import Final

from std.collections import FrozenList, FrozenOrderedDict
lazy from std.collections import OrderedMapping

from librarian.core.edges import Edge, EdgeKind, Evidence, Site
from librarian.core.scip import decode_index, index_meta, scip_edges
from librarian.shell.infrastructure.index.store import unwrapped
from tests.scip_fixtures import (
    field_bytes,
    field_int,
    index,
    symbol_info,
    varint,
)
from tests.support import repo_path, symbol

SOURCE: Final = b"import os\n\n\ndef f(x):\n    return ff(x)\n\n\ndef ff(y):\n    return y\n\n\nclass C:\n    def m(self):\n        return f(1)\n"
BASE_SOURCE: Final = b"def base():\n    return 0\n"
F: Final = "py a/f()."
FF: Final = "py a/ff()."
CLS: Final = "py a/C#"
METHOD: Final = "py a/C#m()."
PARAMETER: Final = "py a/ff().(y)"
MODULE_NAME: Final = "py a/os."
BASE: Final = "py b/base()."
DEFINITION: Final = 1
IMPORT: Final = 2


def occurrence(
    symbol: str,
    line: int,
    start: int,
    end: int,
    roles: int = 0,
) -> bytes:
    return (
        field_bytes(
            8, field_int(1, line) + field_int(2, start) + field_int(3, end)
        )
        + field_bytes(2, symbol.encode())
        + field_int(3, roles)
    )


def document(file_name: str, *occurrences: bytes, infos: bytes = b"") -> bytes:
    return field_bytes(
        2,
        field_bytes(1, file_name.encode())
        + b"".join(field_bytes(2, found) for found in occurrences)
        + infos,
    )


def _edge(
    src: str,
    dst: str,
    kind: EdgeKind,
    path_text: str,
    *,
    site: Site = Site.SIGNATURE,
) -> Edge:
    return Edge(
        src=symbol(src),
        dst=symbol(dst),
        kind=kind,
        path=repo_path(path_text),
        site=site,
    )


def edges(data: bytes, sources: OrderedMapping[str, bytes]) -> FrozenList[Edge]:
    decoded = unwrapped(decode_index(data))
    meta = index_meta("abc", commands=FrozenList(), sources=sources)
    return scip_edges(
        decoded,
        meta=meta,
    )


def test_references_become_typed_edges_from_their_innermost_owner() -> None:
    source_document = document(
        "a.py",
        occurrence(F, 3, 4, 5, DEFINITION),
        occurrence(FF, 7, 4, 6, DEFINITION),
        occurrence(CLS, 11, 6, 7, DEFINITION),
        occurrence(METHOD, 12, 8, 9, DEFINITION),
        occurrence(PARAMETER, 7, 7, 8, DEFINITION),
        occurrence(MODULE_NAME, 0, 7, 9, DEFINITION),
        occurrence(FF, 4, 11, 13),
        occurrence(FF, 4, 11, 13),
        occurrence(PARAMETER, 4, 14, 15),
        occurrence(F, 13, 15, 16),
        occurrence(F, 4, 4, 5),
        occurrence(CLS, 12, 4, 5),
        occurrence(METHOD, 11, 0, 1),
        occurrence(MODULE_NAME, 13, 8, 14),
        occurrence(CLS, 0, 0, 1),
        occurrence(FF, 13, 8, 10, IMPORT),
        occurrence(CLS, 20, 0, 1),
    )
    data = index(source_document)
    assert edges(data, FrozenOrderedDict((("a.py", SOURCE),))) == FrozenList((
        _edge("a.py::f", "a.py::ff", EdgeKind.CALL, "a.py", site=Site.BODY),
        _edge("a.py::f", "a.py::ff", EdgeKind.MEMBER, "a.py", site=Site.BODY),
        _edge("a.py::C.m", "a.py::f", EdgeKind.CALL, "a.py", site=Site.BODY),
        _edge("a.py::C.m", "a.py::C", EdgeKind.TYPE, "a.py"),
        _edge(
            "a.py::C.m",
            "a.py::<toplevel>",
            EdgeKind.MEMBER,
            "a.py",
            site=Site.BODY,
        ),
        _edge("a.py::<toplevel>", "a.py::C", EdgeKind.TYPE, "a.py"),
    ))


def test_one_assignment_links_every_name_sharing_its_span() -> None:
    source = b"def f(): return 1, 2\nA, B = f()\n"
    doc = document(
        "a.py",
        occurrence(F, 0, 4, 5, DEFINITION),
        occurrence(F, 1, 7, 8),
    )
    found = edges(index(doc), FrozenOrderedDict((("a.py", source),)))
    assert found == FrozenList((
        _edge("a.py::A", "a.py::f", EdgeKind.CALL, "a.py", site=Site.BODY),
        _edge("a.py::B", "a.py::f", EdgeKind.CALL, "a.py", site=Site.BODY),
    ))


ALIASED: Final = (
    b"def read(t):\n    return t\n\n\ntype Id = Annotated[int, read]\n"
)
ALIAS_USER: Final = (
    b"from b import Id\n\n\ndef f(x: Id) -> None:\n    return None\n"
)


def test_a_use_of_an_alias_links_the_alias_and_its_value_its_uses() -> None:
    source_document = document(
        "b.py",
        occurrence("py b/__init__:", 0, 0, 0, DEFINITION),
        occurrence("py b/read().", 0, 4, 8, DEFINITION),
        occurrence("py b/", 4, 5, 7, DEFINITION),
        occurrence("py b/read().", 4, 25, 29),
    )
    input_source_document = document(
        "a.py",
        occurrence("py a/f().", 3, 4, 5, DEFINITION),
        occurrence("py b/__init__:", 0, 5, 6),
        occurrence("py b/", 0, 14, 16),
        occurrence("py b/", 3, 9, 11),
    )
    data = index(
        source_document,
        input_source_document,
    )
    assert edges(
        data, FrozenOrderedDict((("a.py", ALIAS_USER), ("b.py", ALIASED)))
    ) == FrozenList((
        _edge("b.py::Id", "b.py::read", EdgeKind.CALL, "b.py"),
        _edge("a.py::f", "b.py::Id", EdgeKind.TYPE, "a.py"),
    ))


def test_a_reference_to_a_module_that_names_no_alias_links_nothing() -> None:
    source_document = document(
        "b.py", occurrence("py b/__init__:", 0, 0, 0, DEFINITION)
    )
    input_source_document = document(
        "a.py",
        occurrence("py b/__init__:", 4, 11, 13),
        occurrence("py b/", 3, 9, 11),
    )
    data = index(
        source_document,
        input_source_document,
    )
    assert not edges(
        data, FrozenOrderedDict((("a.py", ALIAS_USER), ("b.py", BASE_SOURCE)))
    )


CONSTANTS: Final = b"def g():\n    return 1\n\n\nLIMIT = g()\nLOW, HIGH = g(), 2\n\n\ndef f():\n    return HIGH\n"


def test_a_use_of_a_constant_links_the_constant_and_its_value_its_uses() -> (
    None
):
    source_document = document(
        "a.py",
        occurrence("py a/g().", 0, 4, 5, DEFINITION),
        occurrence("py a/LIMIT.", 4, 0, 5, DEFINITION),
        occurrence("py a/LOW.", 5, 0, 3, DEFINITION),
        occurrence("py a/HIGH.", 5, 5, 9, DEFINITION),
        occurrence("py a/f().", 8, 4, 5, DEFINITION),
        occurrence("py a/g().", 4, 8, 9),
        occurrence("py a/g().", 5, 12, 13),
        occurrence("py a/HIGH.", 9, 11, 15),
    )
    data = index(source_document)
    assert edges(data, FrozenOrderedDict((("a.py", CONSTANTS),))) == FrozenList((
        _edge("a.py::LIMIT", "a.py::g", EdgeKind.CALL, "a.py", site=Site.BODY),
        _edge("a.py::LOW", "a.py::g", EdgeKind.CALL, "a.py", site=Site.BODY),
        _edge("a.py::HIGH", "a.py::g", EdgeKind.CALL, "a.py", site=Site.BODY),
        _edge("a.py::f", "a.py::HIGH", EdgeKind.REF, "a.py", site=Site.BODY),
    ))


def test_index_meta_keeps_its_commit_and_a_snapshot_per_source() -> None:
    meta = index_meta(
        "abc",
        commands=FrozenList(),
        sources=FrozenOrderedDict((("a.py", SOURCE), ("b.py", BASE_SOURCE))),
    )
    assert meta.commit == "abc"
    assert FrozenList(meta.snapshots()) == ("a.py", "b.py")


def test_local_and_unnamed_definitions_are_not_targets() -> None:
    source_document = document(
        "a.py",
        occurrence("local 0", 3, 4, 5, DEFINITION),
        occurrence("", 7, 4, 6, DEFINITION),
        occurrence("local 0", 13, 15, 16),
        occurrence("", 13, 8, 10),
    )
    data = index(source_document)
    assert not edges(data, FrozenOrderedDict((("a.py", SOURCE),)))


def test_only_indexed_snapshots_in_known_languages_give_edges() -> None:
    definition = document("a.py", occurrence(F, 3, 4, 5, DEFINITION))
    missing_file = document("b.py", occurrence(BASE, 0, 4, 8, DEFINITION))
    text_definition = document(
        "notes.txt", occurrence(CLS, 0, 0, 1, DEFINITION)
    )
    missing_caller = document("c.py", occurrence(F, 0, 0, 1))
    source_references = document(
        "a.py", occurrence(BASE, 4, 11, 13), occurrence(CLS, 4, 11, 13)
    )
    text_reference = document("notes.txt", occurrence(F, 0, 0, 1))
    data = index(
        definition,
        missing_file,
        text_definition,
        missing_caller,
        source_references,
        text_reference,
    )
    sources = FrozenOrderedDict[str, bytes]((
        ("a.py", SOURCE),
        ("notes.txt", b"f\n"),
    ))
    assert not edges(data, sources)


def test_declared_implementations_link_defined_symbols() -> None:
    infos = b"".join(
        field_bytes(3, symbol_info(implementer, implemented))
        for implementer, implemented in (
            (METHOD, BASE),
            (METHOD, "py b/missing()."),
            ("py a/missing().", BASE),
        )
    )
    source_document = document("b.py", occurrence(BASE, 0, 4, 8, DEFINITION))
    input_source_document = document(
        "c.py",
        occurrence(CLS, 11, 6, 7, DEFINITION),
        occurrence(METHOD, 12, 8, 9, DEFINITION),
        infos=infos,
    )
    data = index(
        source_document,
        input_source_document,
    )
    sources = FrozenOrderedDict[str, bytes]((
        ("b.py", BASE_SOURCE),
        ("c.py", SOURCE),
    ))
    assert edges(data, sources) == FrozenList((
        _edge("c.py::C.m", "b.py::base", EdgeKind.IMPLEMENTS, "c.py"),
    ))


def test_an_implementation_flag_of_zero_is_no_implementation() -> None:
    relationship = field_bytes(1, BASE.encode()) + field_int(3, 0)
    info = field_bytes(1, METHOD.encode()) + field_bytes(4, relationship)
    source_document = document(
        "a.py",
        occurrence(BASE, 3, 4, 5, DEFINITION),
        occurrence(METHOD, 12, 8, 9, DEFINITION),
        infos=field_bytes(3, info),
    )
    data = index(source_document)
    assert not edges(data, FrozenOrderedDict((("a.py", SOURCE),)))


RUST: Final = b"pub trait Priced {\n    fn price(&self) -> f64;\n    fn cost(&self) -> f64;\n}\n\nimpl Priced for Item {\n    fn price(&self) -> f64 {\n        1.0\n    }\n}\n"
CRATE: Final = "rust-analyzer cargo shop 0.1.0 "
SHARED: Final = CRATE + "shared()."
RUST_TEST: Final = b"fn shared() {}\nfn run() { shared(); }\n"


def enclosing(*coordinates: int) -> bytes:
    packed = b"".join(map(varint, coordinates))
    return field_bytes(7, packed)


def rust_test(file_name: str) -> bytes:
    body = enclosing(0, 0, 14)
    return document(
        file_name,
        occurrence(SHARED, 0, 3, 9, DEFINITION) + body,
        occurrence(CRATE + "run().", 1, 3, 6, DEFINITION),
        occurrence(SHARED, 1, 11, 17) + body,
    )


def test_rust_test_binaries_resolve_their_own_definitions() -> None:
    first = rust_test("tests/first.rs")
    second = rust_test("tests/second.rs")
    sources = FrozenOrderedDict[str, bytes]((
        ("tests/first.rs", RUST_TEST),
        ("tests/second.rs", RUST_TEST),
    ))
    for data in (index(first, second), index(second, first)):
        found = edges(data, sources)
        assert len(found) == 2
        assert all(edge.src.path == edge.dst.path for edge in found)
        assert all(edge.evidence is Evidence.SCIP for edge in found)


def test_rust_enclosures_disambiguate_in_one_utf16_document() -> None:
    source = """struct A;
struct B;
impl A { /*🎈*/ fn shared() {} }
impl B { fn shared() {} }
fn call() { A::shared(); }
""".encode()
    first = enclosing(2, 16, 30)
    second = enclosing(3, 9, 3, 23)
    definitions = (
        occurrence(SHARED, 2, 19, 25, DEFINITION) + first,
        occurrence(SHARED, 3, 12, 18, DEFINITION) + second,
    )
    for body, owner in ((first, "A"), (second, "B")):
        reference = occurrence(SHARED, 4, 15, 21) + body
        data = index(document("lib.rs", *definitions, reference))
        (edge,) = edges(data, FrozenOrderedDict((("lib.rs", source),)))
        assert edge.dst == symbol(f"lib.rs::{owner}.shared")
        assert edge.evidence is Evidence.SCIP


def test_rust_enclosures_with_two_owners_keep_both_as_candidates() -> None:
    source = b"impl A { fn shared() {} }\nimpl B { fn shared() {} }\nfn run() { alias(); }"
    body = enclosing(0, 0, 1, 25)
    found = document(
        "lib.rs",
        occurrence(SHARED, 0, 12, 18, DEFINITION) + body,
        occurrence(SHARED, 1, 12, 18, DEFINITION) + body,
        occurrence(SHARED, 2, 11, 16) + body,
    )
    result = edges(index(found), FrozenOrderedDict((("lib.rs", source),)))
    assert FrozenList(str(edge.dst) for edge in result) == (
        "lib.rs::A.shared",
        "lib.rs::B.shared",
    )
    assert all(edge.evidence is Evidence.NAME for edge in result)


def test_a_cross_file_rust_alias_keeps_competing_targets_unconfirmed() -> None:
    caller = document("src/lib.rs", occurrence(SHARED, 0, 13, 18))
    data = index(rust_test("a.rs"), rust_test("b.rs"), caller)
    sources = FrozenOrderedDict[str, bytes]((
        ("a.rs", RUST_TEST),
        ("b.rs", RUST_TEST),
        ("src/lib.rs", b"fn use_it(){ alias(); }\n"),
    ))
    found = FrozenList(
        edge for edge in edges(data, sources) if edge.src.name == "use_it"
    )
    assert FrozenList(str(edge.dst) for edge in found) == (
        "a.rs::shared",
        "b.rs::shared",
    )
    assert all(edge.evidence is Evidence.NAME for edge in found)


def test_unmatched_rust_enclosures_cannot_redirect_to_another_file() -> None:
    remote = document("provider.rs", occurrence(SHARED, 0, 3, 9, DEFINITION))
    sources = FrozenOrderedDict[str, bytes]((
        ("provider.rs", RUST_TEST),
        ("caller.rs", b"fn run() { shared(); }\n"),
    ))
    for body in (enclosing(1, 0, 14), enclosing(0, 1), enclosing(0, 4, 2)):
        caller = document("caller.rs", occurrence(SHARED, 0, 11, 17) + body)
        assert not edges(index(remote, caller), sources)


def test_rust_scip_separates_a_macro_alias_from_a_same_named_function() -> None:
    source = b"""\
macro_rules! plus { () => { 1 }; }
fn plus() {}
use plus as increment;
fn direct() { plus!(); }
fn aliased() { increment!(); }
fn regular() { plus(); }
#[cfg(any())]
fn disabled() { crate::plus!(); }
"""
    macro = CRATE + "plus!"
    function = CRATE + "plus()."
    source_document = document(
        "lib.rs",
        occurrence(macro, 0, 13, 17, DEFINITION),
        occurrence(function, 1, 3, 7, DEFINITION),
        occurrence(macro, 3, 14, 18),
        occurrence(macro, 4, 15, 24),
        occurrence(function, 5, 15, 19),
        occurrence(function, 7, 23, 27),
    )
    result = edges(
        index(source_document), FrozenOrderedDict((("lib.rs", source),))
    )
    assert result == FrozenList((
        _edge(
            "lib.rs::direct",
            "lib.rs::plus!",
            EdgeKind.CALL,
            "lib.rs",
            site=Site.BODY,
        ),
        _edge(
            "lib.rs::aliased",
            "lib.rs::plus!",
            EdgeKind.CALL,
            "lib.rs",
            site=Site.BODY,
        ),
        _edge(
            "lib.rs::regular",
            "lib.rs::plus",
            EdgeKind.CALL,
            "lib.rs",
            site=Site.BODY,
        ),
    ))


def test_rust_impl_methods_implement_the_same_named_trait_method() -> None:
    source_document = document(
        "lib.rs",
        occurrence(CRATE + "Priced#", 0, 10, 16, DEFINITION),
        occurrence(CRATE + "Priced#price().", 1, 7, 12, DEFINITION),
        occurrence(CRATE + "Priced#cost().", 2, 7, 11, DEFINITION),
        occurrence(CRATE + "impl#[Item][Priced]price().", 6, 7, 12, DEFINITION),
        occurrence(CRATE + "impl#[Item][Other]cost().", 6, 7, 12, DEFINITION),
    )
    data = index(source_document)
    assert edges(data, FrozenOrderedDict((("lib.rs", RUST),))) == FrozenList((
        _edge(
            "lib.rs::Item as Priced.price",
            "lib.rs::Priced.price",
            EdgeKind.IMPLEMENTS,
            "lib.rs",
        ),
    ))


SITED: Final = b"def g(y: int) -> int:\n    return y\n\n\ndef f(x: int = g(0)) -> int:\n    return g(x)\n\n\ndef h() -> int:\n    return g(1)\n"


def test_an_edge_says_whether_it_comes_from_a_signature_or_a_body() -> None:
    source_document = document(
        "a.py",
        occurrence("py a/g().", 0, 4, 5, DEFINITION),
        occurrence("py a/f().", 4, 4, 5, DEFINITION),
        occurrence("py a/h().", 8, 4, 5, DEFINITION),
        occurrence("py a/g().", 4, 15, 16),
        occurrence("py a/g().", 5, 11, 12),
        occurrence("py a/g().", 9, 11, 12),
    )
    data = index(source_document)
    assert edges(data, FrozenOrderedDict((("a.py", SITED),))) == FrozenList((
        _edge("a.py::f", "a.py::g", EdgeKind.CALL, "a.py"),
        _edge("a.py::h", "a.py::g", EdgeKind.CALL, "a.py", site=Site.BODY),
    ))
