from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
lazy from std.collections import OrderedMapping

from librarian.core.check import proposed
from librarian.core.diff import BodyChanged, Change, SignatureChanged
from librarian.core.languages import spec_for
from librarian.core.names import references
from librarian.core.symbols import Contract, SymbolId, extract, scope_of
from tests.support import entry, repo_path, sample, source_of, symbol

TS: Final = sample("data/web/invoice.ts")

RS: Final = """\
use std::fmt;

#[derive(Debug, Clone)]
pub struct Invoice {
    items: Vec<Item>,
}

impl Invoice {
    pub fn new(items: Vec<Item>) -> Self {
        Invoice { items }
    }

    #[inline]
    pub fn amount(&self) -> f64 {
        total(&self.items)
    }
}

impl fmt::Display for Invoice {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        write!(f, "{}", self.amount())
    }
}

pub trait Priced {
    fn price(&self) -> f64;
    fn twice(&self) -> f64 { self.price() * 2.0 }
}

pub fn total(items: &[Item]) -> f64 {
    items.iter().map(|i| i.price()).sum()
}
"""


def kinds(
    path_text: str,
    old: str,
    new: str,
) -> OrderedMapping[SymbolId, type[Change]]:
    return FrozenOrderedDict(
        (c.symbol_id, type(c))
        for c in proposed(
            repo_path(path_text), old=old.encode(), new=new.encode()
        ).changes
    )


def test_ts_symbols() -> None:
    syms = extract(repo_path("app.ts"), source=TS.encode())
    assert FrozenOrderedSet((
        symbol("app.ts::add"),
        symbol("app.ts::total"),
        symbol("app.ts::Invoice"),
        symbol("app.ts::Invoice.amount"),
        symbol("app.ts::Invoice.onClick"),
        symbol("app.ts::Invoice.of"),
        symbol("app.ts::Item"),
        symbol("app.ts::Id"),
    )) <= FrozenOrderedSet(syms)
    item_syms = entry(syms, symbol("app.ts::Item"))
    assert isinstance(item_syms, Contract)
    input_item_syms = entry(syms, symbol("app.ts::Invoice.amount"))
    assert scope_of(input_item_syms) == symbol("app.ts::Invoice")


@pytest.mark.parametrize(
    "path_text", FrozenList(("app.tsx", "app.js", "app.jsx", "app.mts"))
)
def test_ts_family_extensions(path_text: str) -> None:
    assert spec_for(path_text) is not None
    src = sample("data/web/family.ts")
    extracted = extract(repo_path(path_text), source=src.encode())
    assert FrozenOrderedSet((
        symbol(f"{path_text}::f"),
        symbol(f"{path_text}::g"),
    )) <= FrozenOrderedSet(extracted)


def test_ts_arrow_function_body_vs_signature() -> None:
    assert kinds("app.ts", TS, TS.replace("1", "2", 1)) == FrozenOrderedDict((
        (symbol("app.ts::add"), BodyChanged),
    ))
    assert kinds(
        "app.ts",
        TS,
        TS.replace("number", "bigint", 1),
    ) == FrozenOrderedDict(((symbol("app.ts::add"), SignatureChanged),))


def test_ts_method_decorator_is_part_of_its_signature() -> None:
    assert kinds(
        "app.ts", TS, TS.replace("memo", "cached")
    ) == FrozenOrderedDict((
        (symbol("app.ts::Invoice.amount"), SignatureChanged),
    ))


def test_ts_method_body_does_not_touch_class() -> None:
    new = TS.replace(".items", ".entries")
    assert kinds("app.ts", TS, new) == FrozenOrderedDict((
        (symbol("app.ts::Invoice.amount"), BodyChanged),
    ))


def test_ts_class_field_arrow_is_a_method() -> None:
    new = TS.replace("save", "submit")
    assert kinds("app.ts", TS, new) == FrozenOrderedDict((
        (symbol("app.ts::Invoice.onClick"), BodyChanged),
    ))


def test_ts_interface_edit_is_a_contract_change() -> None:
    new = "cost".join(TS.rsplit("price", 1))
    assert kinds("app.ts", TS, new) == FrozenOrderedDict((
        (symbol("app.ts::Item"), SignatureChanged),
    ))


def test_ts_references() -> None:
    source = source_of("app.ts", source=TS.encode())
    refs = references(source)
    assert "total" in entry(refs, symbol("app.ts::Invoice.amount"))
    assert "Invoice" in entry(refs, symbol("app.ts::Invoice.of"))
    assert "save" in entry(refs, symbol("app.ts::Invoice.onClick"))
    assert "Component" in entry(refs, symbol("app.ts::Invoice"))


def test_rust_symbols() -> None:
    syms = extract(repo_path("lib.rs"), source=RS.encode())
    assert FrozenOrderedSet((
        symbol("lib.rs::Invoice"),
        symbol("lib.rs::impl Invoice"),
        symbol("lib.rs::Invoice.new"),
        symbol("lib.rs::Invoice.amount"),
        symbol("lib.rs::impl Display for Invoice"),
        symbol("lib.rs::Invoice as Display.fmt"),
        symbol("lib.rs::Priced"),
        symbol("lib.rs::Priced.price"),
        symbol("lib.rs::Priced.twice"),
        symbol("lib.rs::total"),
    )) <= FrozenOrderedSet(syms)
    item_syms = entry(syms, symbol("lib.rs::Invoice"))
    assert isinstance(item_syms, Contract)
    input_item_syms = entry(syms, symbol("lib.rs::Invoice.amount"))
    assert scope_of(input_item_syms) == symbol("lib.rs::impl Invoice")


def test_rust_struct_field_is_a_contract_change() -> None:
    new = RS.replace(
        "    items: Vec<Item>,\n", "    items: Vec<Item>,\n    paid: bool,\n"
    )
    assert kinds("lib.rs", RS, new) == FrozenOrderedDict((
        (symbol("lib.rs::Invoice"), SignatureChanged),
    ))


MACROS: Final = """\
#[macro_export]
macro_rules! plus { ($n:expr) => { $n + 1 }; }
fn plus() {}
fn both() { crate::plus!(1); plus(); }
mod nested {
    macro_rules! names { ($id:ident) => { fn $id() {} }; }
    names!(published);
}
"""


def test_rust_macros_and_functions_keep_distinct_names() -> None:
    parsed = source_of("lib.rs", source=MACROS.encode())
    declaration = entry(parsed.symbols, symbol("lib.rs::plus!"))
    assert isinstance(declaration, Contract)
    assert symbol("lib.rs::plus") in parsed.symbols
    assert symbol("lib.rs::nested.names!") in parsed.symbols
    assert symbol("lib.rs::nested.published") not in parsed.symbols
    refs = references(parsed)
    assert entry(refs, symbol("lib.rs::both")) == FrozenOrderedSet((
        "plus!",
        "plus",
    ))
    assert entry(refs, symbol("lib.rs::nested")) == FrozenOrderedSet((
        "names!",
    ))


@pytest.mark.parametrize(
    ("before", "after"),
    FrozenList((("+ 1", "+ 2"), ("#[macro_export]\n", ""), ("+ 1", "+1"))),
)
def test_rust_macro_changes_affect_the_contract(
    before: str,
    after: str,
) -> None:
    assert kinds(
        "lib.rs", MACROS, MACROS.replace(before, after)
    ) == FrozenOrderedDict((
        (symbol("lib.rs::<toplevel>"), BodyChanged),
        (symbol("lib.rs::plus!"), SignatureChanged),
    ))


def test_rust_macro_textual_order_belongs_to_its_enclosing_scope() -> None:
    first = "macro_rules! m { () => { 1 }; }"
    second = "macro_rules! m { () => { 2 }; }"
    use = "fn a() -> usize { m!() }"
    before = f"mod inner {{ {first} {use} {second} }}"
    after = f"mod inner {{ {first} {second} {use} }}"
    assert kinds("lib.rs", before, after) == FrozenOrderedDict((
        (symbol("lib.rs::inner"), BodyChanged),
    ))
    changed = before.replace("m!()", "m!() + 1")
    assert kinds("lib.rs", before, changed) == FrozenOrderedDict((
        (symbol("lib.rs::inner.a"), BodyChanged),
    ))


def test_rust_derive_attribute_is_part_of_the_struct() -> None:
    new = RS.replace("#[derive(Debug, Clone)]", "#[derive(Debug)]")
    assert kinds("lib.rs", RS, new) == FrozenOrderedDict((
        (symbol("lib.rs::Invoice"), SignatureChanged),
    ))


def test_rust_method_attribute_is_part_of_its_signature() -> None:
    assert kinds(
        "lib.rs", RS, RS.replace("    #[inline]\n", "")
    ) == FrozenOrderedDict((
        (symbol("lib.rs::Invoice.amount"), SignatureChanged),
    ))


def test_rust_method_body_vs_signature() -> None:
    body = RS.replace("total(&self.items)", "total(&self.items) * 1.0")
    sig = RS.replace(
        "pub fn amount(&self) -> f64", "pub fn amount(&self, vat: bool) -> f64"
    )
    assert kinds("lib.rs", RS, body) == FrozenOrderedDict((
        (symbol("lib.rs::Invoice.amount"), BodyChanged),
    ))
    assert kinds("lib.rs", RS, sig) == FrozenOrderedDict((
        (symbol("lib.rs::Invoice.amount"), SignatureChanged),
    ))


def test_rust_trait_impl_method() -> None:
    new = RS.replace(
        'write!(f, "{}", self.amount())', 'write!(f, "{:.2}", self.amount())'
    )
    assert kinds("lib.rs", RS, new) == FrozenOrderedDict((
        (symbol("lib.rs::Invoice as Display.fmt"), BodyChanged),
    ))


def test_rust_references_are_attributed_by_column() -> None:
    source = source_of("lib.rs", source=RS.encode())
    refs = references(source)
    assert entry(refs, symbol("lib.rs::Priced.twice")) == FrozenOrderedSet((
        "price",
    ))
    assert symbol("lib.rs::Priced.price") not in refs
    assert "Invoice" in entry(refs, symbol("lib.rs::Invoice.new"))
    assert "total" in entry(refs, symbol("lib.rs::Invoice.amount"))
