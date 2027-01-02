from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
lazy from std.collections import OrderedMapping

from librarian.core.check import proposed
from librarian.core.diff import (
    BodyChanged,
    Change,
    SignatureChanged,
    SymbolAdded,
    SymbolRemoved,
)
from librarian.core.symbols import Function, SymbolId, extract, scope_of
from tests.support import BILLING, entry, repo_path, symbol, symbols

P: Final = repo_path("billing.py")
SRC: Final = BILLING.encode()


def kinds(new: str) -> OrderedMapping[SymbolId, type[Change]]:
    return FrozenOrderedDict.of_pairs(
        (change.symbol_id, type(change))
        for change in proposed(P, old=SRC, new=new.encode()).changes
    )


def test_extracts_functions_classes_and_methods() -> None:
    found = extract(P, source=SRC)
    assert FrozenOrderedSet.of(found) == FrozenOrderedSet.of(
        symbols(
            "billing.py::RATE",
            "billing.py::total",
            "billing.py::Invoice",
            "billing.py::Invoice.amount",
            "billing.py::Invoice.vat",
            "billing.py::<toplevel>",
        )
    )
    item_found = entry(found, symbol("billing.py::Invoice.amount"))
    assert scope_of(item_found) == symbol("billing.py::Invoice")
    total = entry(found, symbol("billing.py::total"))
    assert isinstance(total, Function)
    assert total.parent is None
    assert scope_of(total) == symbol("billing.py::")


def test_body_change_is_not_a_signature_change() -> None:
    new = BILLING.replace(
        "return sum(i.price for i in items)",
        "return math.fsum(i.price for i in items)",
    )
    assert kinds(new) == FrozenOrderedDict((
        symbol("billing.py::total"),
        BodyChanged,
    ))


def test_signature_change() -> None:
    new = BILLING.replace("def total(items):", "def total(items, discount=0):")
    assert kinds(new) == FrozenOrderedDict((
        symbol("billing.py::total"),
        SignatureChanged,
    ))


def test_rewrapping_a_signature_is_not_a_change() -> None:
    new = BILLING.replace("def total(items):", "def total(\n    items\n):")
    assert not kinds(new)


def test_decorator_change_is_a_signature_change() -> None:
    new = BILLING.replace("    @property\n    def vat", "    def vat")
    assert kinds(new) == FrozenOrderedDict((
        symbol("billing.py::Invoice.vat"),
        SignatureChanged,
    ))


def test_method_edit_does_not_touch_its_class() -> None:
    new = BILLING.replace(
        "return total(self.items)", "return total(self.items) or 0"
    )
    assert kinds(new) == FrozenOrderedDict((
        symbol("billing.py::Invoice.amount"),
        BodyChanged,
    ))


def test_class_attribute_is_class_body() -> None:
    new = BILLING.replace('currency = "SEK"', 'currency = "EUR"')
    assert kinds(new) == FrozenOrderedDict((
        symbol("billing.py::Invoice"),
        BodyChanged,
    ))


def test_a_module_constant_value_is_its_body() -> None:
    new = BILLING.replace("RATE = 0.25", "RATE = 0.12")
    assert kinds(new) == FrozenOrderedDict((
        symbol("billing.py::RATE"),
        BodyChanged,
    ))


def test_a_module_constant_type_is_its_signature() -> None:
    new = BILLING.replace("RATE = 0.25", "RATE: float = 0.25")
    assert kinds(new) == FrozenOrderedDict((
        symbol("billing.py::RATE"),
        SignatureChanged,
    ))


def test_an_import_no_symbol_uses_changes_no_symbol() -> None:
    assert not kinds(BILLING.replace("import math", "import cmath"))


def test_added_and_removed() -> None:
    new = BILLING.replace(
        "class Invoice:", "def refund(x):\n    return -x\n\n\nclass Invoice:"
    ).replace(
        "    @property\n    def vat(self):\n        return self.amount() * RATE\n",
        "",
    )
    changes = FrozenOrderedDict.of_pairs(
        (c.symbol_id, c) for c in proposed(P, old=SRC, new=new.encode()).changes
    )
    refund, vat = (
        symbol("billing.py::refund"),
        symbol("billing.py::Invoice.vat"),
    )
    assert entry(changes, refund) == SymbolAdded(
        symbol_id=refund, parent=symbol("billing.py::")
    )
    assert entry(changes, vat) == SymbolRemoved(
        symbol_id=vat, parent=symbol("billing.py::Invoice")
    )


def test_unknown_language_is_whole_file() -> None:
    changes = proposed(
        repo_path("config.yaml"), old=b"a: 1\n", new=b"a: 2\n"
    ).changes
    assert [(c.symbol_id, type(c)) for c in changes] == [
        (symbol("config.yaml::*"), BodyChanged)
    ]


def test_new_file() -> None:
    changes = proposed(
        repo_path("new.py"), old=None, new=b"def f():\n    pass\n"
    ).changes
    assert (symbol("new.py::f"), SymbolAdded) in FrozenOrderedSet.of(
        (c.symbol_id, type(c)) for c in changes
    )


SAME_NAMED: Final = """\
from typing import overload

class C:
    @property
    def x(self) -> int:
        return 1

    @x.setter
    def x(self, value: int) -> None:
        self._x = value

@overload
def g(a: int) -> int: ...
@overload
def g(a: str) -> str: ...
def g(a: int | str) -> int | str:
    return a
"""
RUST_IMPLS: Final = """\
impl Foo {
    const A: u8 = 1;
}
impl Foo {
    const B: u8 = 2;
}
"""
JOIN: Final = 'def join(sep: str = " ") -> str:\n    return sep\n'


def changed(path_text: str, *, old: str, new: str) -> FrozenList[Change]:
    return proposed(
        repo_path(path_text), old=old.encode(), new=new.encode()
    ).changes


def test_a_getter_edit_with_a_setter_is_a_body_change() -> None:
    new = SAME_NAMED.replace("return 1", "return 2")
    assert changed("p.py", old=SAME_NAMED, new=new) == FrozenList(
        BodyChanged(symbol_id=symbol("p.py::C.x"), parent=symbol("p.py::C"))
    )


def test_an_overload_stub_edit_is_a_signature_change() -> None:
    new = SAME_NAMED.replace(
        "def g(a: int) -> int: ...", "def g(a: int, b: int = 0) -> int: ..."
    )
    assert changed("p.py", old=SAME_NAMED, new=new) == FrozenList(
        SignatureChanged(symbol_id=symbol("p.py::g"), parent=symbol("p.py::"))
    )


def test_same_named_definitions_span_all_of_them() -> None:
    extracted = extract(repo_path("p.py"), source=SAME_NAMED.encode())
    found = entry(
        extracted,
        symbol("p.py::C.x"),
    )
    assert isinstance(found, Function)
    assert (found.span.start.line, found.span.end.line) == (4, 10)


def test_an_earlier_rust_impl_block_edit_is_a_change() -> None:
    new = RUST_IMPLS.replace("A: u8 = 1", "A: u8 = 3")
    assert changed("lib.rs", old=RUST_IMPLS, new=new) == FrozenList(
        BodyChanged(
            symbol_id=symbol("lib.rs::impl Foo"), parent=symbol("lib.rs::")
        )
    )


def test_whitespace_inside_a_default_string_is_a_signature_change() -> None:
    new = JOIN.replace('" "', '""')
    assert changed("j.py", old=JOIN, new=new) == FrozenList(
        SignatureChanged(
            symbol_id=symbol("j.py::join"), parent=symbol("j.py::")
        )
    )


def test_whitespace_around_a_default_string_is_not_a_change() -> None:
    new = JOIN.replace('sep: str = " "', 'sep : str=" " ')
    assert not changed("j.py", old=JOIN, new=new)
