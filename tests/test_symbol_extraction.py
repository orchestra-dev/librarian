from hashlib import sha256
from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedSet

from librarian.core.digests import Digest
from librarian.core.names import name_facts, references
from librarian.core.symbols import (
    Class,
    DeclarationIndex,
    File,
    Function,
    Name,
    Position,
    QualName,
    Span,
    SymbolId,
    TopLevel,
    body_of,
    extract,
    import_lines,
    owner_of,
    parse_symbol_id,
    scope_of,
)
from tests.support import entry, repo_path, sample, source_of, symbol

PY: Final = '''\
"""doc"""
import os
from x import (
    y,
)


@deco
class A(B):
    z = 1
    w = 2

    def m(self):
        return self.n().o(p)


def f(): pass
print(f())
handlers[0]()
'''

RS: Final = """\
impl<T> Wrap<T> {
    fn g(&self) { x.f::<u8>(); }
}
impl fmt::Debug for &a::Wrap {}
impl X for [a::B] {}
#[cfg(test)]
"""

TS: Final = sample("data/web/namespace.ts")


PY_PATH: Final = repo_path("a.py")
RS_PATH: Final = repo_path("lib.rs")
TS_PATH: Final = repo_path("b.ts")
RUST_SLICE_IMPL: Final = SymbolId(
    path=RS_PATH,
    qualname=QualName(parts=FrozenList((Name("impl X for [a::B]"),))),
)


def digest(data: bytes) -> Digest:
    return Digest(sha256(data).hexdigest()[:16])


def joined(*parts: bytes) -> Digest:
    return digest(b"\n".join(parts))


def function(
    qualname: str,
    parent: SymbolId | None,
    span: Span,
    name_at: Position,
    hashes: tuple[Digest, Digest],
) -> Function:
    signature, body = hashes
    return Function(
        id=symbol(f"a.py::{qualname}"),
        parent=parent,
        span=span,
        name_at=name_at,
        signature=signature,
        body=body,
    )


BOUND: Final = """import json
import sys


def f():
    return json.dumps(1)
"""


def _bound_body(source: str) -> Digest:
    found = extract(PY_PATH, source=source.encode())
    item_found = entry(found, symbol("a.py::f"))
    return body_of(item_found)


def test_a_body_digest_follows_the_imports_it_uses_and_no_others() -> None:
    assert _bound_body(BOUND.replace("import sys\n", "")) == _bound_body(BOUND)
    assert _bound_body(BOUND.replace("import json\n", "")) != _bound_body(BOUND)


def test_python_symbols_have_exact_spans_and_hashes() -> None:
    assert FrozenList(
        extract(PY_PATH, source=PY.encode()).values()
    ) == FrozenList((
        function(
            "A.m",
            symbol("a.py::A"),
            Span(
                start=Position(line=13, column=4),
                end=Position(line=14, column=28),
            ),
            Position(line=13, column=8),
            (digest(b"def m ( self ) :"), joined(b"return self.n().o(p)")),
        ),
        Class(
            id=symbol("a.py::A"),
            parent=None,
            span=Span(
                start=Position(line=8, column=0),
                end=Position(line=14, column=28),
            ),
            name_at=Position(line=9, column=6),
            signature=digest(b"@ deco class A ( B ) :"),
            body=joined(b"z = 1", b"w = 2"),
        ),
        function(
            "f",
            None,
            Span(
                start=Position(line=17, column=0),
                end=Position(line=17, column=13),
            ),
            Position(line=17, column=4),
            (digest(b"def f ( ) :"), joined(b"pass")),
        ),
        TopLevel(
            path=PY_PATH,
            span=Span(
                start=Position(line=1, column=0),
                end=Position(line=20, column=0),
            ),
            body=joined(b'"""doc"""', b"print(f())", b"handlers[0]()"),
        ),
    ))


def test_unknown_language_is_one_whole_file_symbol() -> None:
    source = b"a: 1\nb: 2\n"
    found = extract(repo_path("notes.yaml"), source=source)
    assert FrozenList(found.values()) == FrozenList((
        File(path=repo_path("notes.yaml"), content=digest(source)),
    ))
    item_found = entry(found, symbol("notes.yaml::*"))
    assert scope_of(item_found) == symbol("notes.yaml::")


def test_a_declaration_contains_both_ends() -> None:
    found = function(
        "f",
        None,
        Span(start=Position(line=2, column=4), end=Position(line=5, column=1)),
        Position(line=2, column=8),
        (Digest(""), Digest("")),
    )
    declared = DeclarationIndex.of(
        FrozenList((found,)), toplevel=symbol("a.py::<toplevel>")
    )
    assert declared.innermost(Position(line=2, column=4)) == found
    assert declared.innermost(Position(line=5, column=1)) == found
    assert declared.innermost(Position(line=2, column=3)) is None
    assert declared.innermost(Position(line=5, column=2)) is None


def test_crossing_declarations_keep_the_first_tie_and_restore_the_outer_owner() -> (
    None
):
    def declared(name: str, start: int, end: int) -> Function:
        at = Position(line=1, column=start)
        return function(
            name,
            None,
            Span(start=at, end=Position(line=1, column=end)),
            at,
            (Digest(""), Digest("")),
        )

    outer = declared("outer", 1, 24)
    later = declared("later", 6, 13)
    earlier = declared("earlier", 3, 10)
    inner = declared("inner", 7, 7)
    adjacent = declared("adjacent", 14, 19)
    owners = DeclarationIndex.of(
        FrozenList((outer, later, earlier, inner, adjacent)),
        toplevel=symbol("a.py::<toplevel>"),
    )
    assert owners.innermost(Position(line=1, column=5)) == earlier
    assert owners.innermost(Position(line=1, column=6)) == later
    assert owners.innermost(Position(line=1, column=7)) == inner
    assert owners.innermost(Position(line=1, column=8)) == later
    assert owners.innermost(Position(line=1, column=14)) == adjacent
    assert owners.innermost(Position(line=1, column=20)) == outer


def test_calls_literals_and_position_readers_share_the_same_scope() -> None:
    source = source_of(
        "a.py",
        source=b'logging("root")\nclass C:\n    def f(self):\n        inspect(read("a"), "a", f"{self}.py", "b")\n',
    )
    names = name_facts(source)
    owner = symbol("a.py::C.f")
    top = symbol("a.py::<toplevel>")
    assert entry(names.references, top) == FrozenOrderedSet(("logging",))
    assert entry(names.literals, top) == FrozenOrderedSet(("root",))
    assert FrozenList(entry(names.references, owner)) == ("inspect", "read")
    assert FrozenList(entry(names.literals, owner)) == ("a", "b")
    assert names.position_readers == FrozenOrderedSet((owner,))


OWNED: Final = """\
import os


class A:
    \"\"\"doc\"\"\"

    def m(self):
        return os.sep


print(A)
"""


@pytest.mark.parametrize(
    ("line", "owner"),
    FrozenList((
        (8, "a.py::A.m"),
        (7, "a.py::A.m"),
        (5, "a.py::A"),
        (1, "a.py::<toplevel>"),
        (11, "a.py::<toplevel>"),
    )),
)
def test_a_line_belongs_to_the_innermost_subject_holding_it(
    line: int,
    owner: str,
) -> None:
    found = FrozenList(extract(PY_PATH, source=OWNED.encode()).values())
    held = owner_of(found, line=line)
    assert held is not None
    assert held.id == symbol(owner)


def test_a_line_of_a_file_without_a_language_belongs_to_the_whole_file() -> (
    None
):
    path = repo_path("notes.yaml")
    found = FrozenList(extract(path, source=b"a: 1\n").values())
    held = owner_of(found, line=1)
    assert held is not None
    assert held.id == symbol("notes.yaml::*")


def test_import_lines_cover_each_import_line() -> None:
    parsed = source_of(str(PY_PATH), source=PY.encode())
    assert import_lines(parsed) == FrozenOrderedSet((
        2,
        3,
        4,
        5,
    ))


def test_python_references_skip_computed_callees() -> None:
    source = source_of(str(PY_PATH), source=PY.encode())
    found = references(source)
    assert FrozenOrderedSet(found) == FrozenOrderedSet((
        symbol("a.py::A.m"),
        symbol("a.py::<toplevel>"),
    ))
    assert entry(found, symbol("a.py::A.m")) == FrozenOrderedSet(("o", "n"))
    assert entry(found, symbol("a.py::<toplevel>")) == FrozenOrderedSet((
        "print",
        "f",
    ))


def test_nested_calls_keep_outer_first_order() -> None:
    found = source_of(
        "a.rs", source=b"fn f() { start().push(next()).finish(); }"
    )
    calls = entry(name_facts(found).references, symbol("a.rs::f"))
    assert FrozenList(calls) == FrozenList(("finish", "push", "start", "next"))


def test_rust_impl_names_unwrap_generic_reference_and_scoped_types() -> None:
    found = extract(RS_PATH, source=RS.encode())
    assert FrozenOrderedSet(found) == FrozenOrderedSet((
        symbol("lib.rs::Wrap.g"),
        symbol("lib.rs::impl Wrap"),
        symbol("lib.rs::impl Debug for Wrap"),
        RUST_SLICE_IMPL,
        symbol("lib.rs::<toplevel>"),
    ))
    match entry(found, symbol("lib.rs::impl Wrap")):
        case Class(span=span, name_at=name_at):
            assert (span, name_at) == (
                Span(
                    start=Position(line=1, column=0),
                    end=Position(line=3, column=1),
                ),
                Position(line=1, column=0),
            )
        case other:
            pytest.fail(f"impl Wrap is not a class: {other}")


def test_a_name_may_hold_the_id_separator() -> None:
    assert RUST_SLICE_IMPL in extract(RS_PATH, source=RS.encode())
    assert parse_symbol_id("lib.rs::impl X for [a::B]") == RUST_SLICE_IMPL
    assert RUST_SLICE_IMPL.path == RS_PATH
    assert RUST_SLICE_IMPL.name == Name("impl X for [a::B]")


def test_trailing_attribute_is_toplevel_body() -> None:
    extracted = extract(RS_PATH, source=RS.encode())
    toplevel = entry(extracted, symbol("lib.rs::<toplevel>"))
    assert toplevel == TopLevel(
        path=RS_PATH,
        span=Span(
            start=Position(line=1, column=0), end=Position(line=7, column=0)
        ),
        body=joined(b"#[cfg(test)]"),
    )


def test_rust_reference_through_generic_method_call() -> None:
    source = source_of(str(RS_PATH), source=RS.encode())
    found = references(source)
    assert FrozenOrderedSet(found) == FrozenOrderedSet((
        symbol("lib.rs::Wrap.g"),
    ))
    assert entry(found, symbol("lib.rs::Wrap.g")) == FrozenOrderedSet(("f",))


def test_later_declarator_spans_only_itself() -> None:
    found = extract(TS_PATH, source=TS.encode())
    assert FrozenOrderedSet(found) == FrozenOrderedSet((
        symbol("b.ts::p"),
        symbol("b.ts::q"),
        symbol("b.ts::N.inner"),
        symbol("b.ts::N"),
        symbol("b.ts::<toplevel>"),
    ))
    assert entry(found, symbol("b.ts::q")) == Function(
        id=symbol("b.ts::q"),
        parent=None,
        span=Span(
            start=Position(line=1, column=19), end=Position(line=1, column=48)
        ),
        name_at=Position(line=1, column=19),
        signature=digest(sample("data/web/signature.ts").rstrip("\n").encode()),
        body=joined(sample("data/web/body.ts").rstrip("\n").encode()),
    )
    match entry(found, symbol("b.ts::p")):
        case Function(span=span):
            assert span.start == Position(line=1, column=0)
        case other:
            pytest.fail(f"b.ts::p is not a function: {other}")


def test_namespace_statement_is_a_class_scope() -> None:
    found = extract(TS_PATH, source=TS.encode())
    match (
        entry(found, symbol("b.ts::N")),
        entry(found, symbol("b.ts::N.inner")),
    ):
        case Class(span=span), Function(parent=parent):
            assert (span.start, parent) == (
                Position(line=2, column=0),
                symbol("b.ts::N"),
            )
        case other:
            pytest.fail(f"b.ts::N is not a class holding a function: {other}")
