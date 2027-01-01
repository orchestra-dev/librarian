from typing import Final
lazy from collections.abc import Iterable

import pytest
from hypothesis import example, given, strategies
from std.codec import Json, Tags
from std.collections import FrozenList
from std.result import Ok, raised

from librarian.core.symbols import (
    MODULE,
    IdFault,
    InvalidSymbolId,
    Name,
    QualName,
    SymbolId,
    parse_symbol_id,
)
from librarian.core.tree import InvalidPath, RepoPath, Segment
from librarian.shell.wire import WireId
from tests.support import repo_path, symbol


def _is_segment(text: str) -> bool:
    return text not in {".", ".."}


SURROGATES: Final = ("Cs",)
SEGMENTS: Final = strategies.text(
    strategies.characters(
        exclude_characters="/:", exclude_categories=SURROGATES
    ),
    min_size=1,
).filter(_is_segment)
_ONE_OF: Final = strategies.one_of(
    strategies.just(":"),
    strategies.characters(
        exclude_characters=".", exclude_categories=SURROGATES
    ),
)
NAMES: Final = strategies.text(
    _ONE_OF,
    min_size=1,
)
IDS: Final = Json(WireId, tags=Tags.OMITTED)


def _id(segments: Iterable[str], names: Iterable[str]) -> SymbolId:
    return SymbolId(
        path=RepoPath(
            parts=FrozenList(Segment(segment) for segment in segments)
        ),
        qualname=QualName(parts=FrozenList(Name(name) for name in names)),
    )


@given(strategies.lists(SEGMENTS, min_size=1), strategies.lists(NAMES))
@example(FrozenList(("src", "billing.py")), FrozenList(("Invoice", "amount")))
@example(FrozenList(("lib.rs",)), FrozenList(("impl X for [a::B]", "len")))
@example(FrozenList(("a.py",)), FrozenList((":b",)))
@example(FrozenList(("a.py",)), FrozenList())
def test_a_symbol_id_prints_and_parses_back(
    segments: Iterable[str],
    names: Iterable[str],
) -> None:
    found = _id(segments, names)
    assert parse_symbol_id(str(found)) == found
    text = raised(IDS.render(found))
    assert IDS.parse(text) == Ok(found)


def test_a_symbol_id_prints_as_path_and_dotted_qualname() -> None:
    found = symbol("src/billing.py::Invoice.amount")
    assert found.path == repo_path("src/billing.py")
    assert found.qualname.parts == FrozenList((Name("Invoice"), Name("amount")))
    assert found.name == Name("amount")
    assert str(found) == "src/billing.py::Invoice.amount"


def test_a_module_id_has_no_qualname() -> None:
    found = symbol("billing.py::")
    assert found.qualname == MODULE
    assert found.name == Name("")


def test_an_id_encloses_its_members_only() -> None:
    outer = symbol("a.py::Invoice")
    assert outer.encloses(symbol("a.py::Invoice.amount"))
    assert not outer.encloses(outer)
    assert not outer.encloses(symbol("a.py::InvoiceLine"))
    assert not outer.encloses(symbol("b.py::Invoice.amount"))
    assert not symbol("a.py::").encloses(outer)


@pytest.mark.parametrize(
    ("text", "fault"),
    FrozenList((
        ("billing.py", IdFault.SEPARATOR),
        ("billing.py::Invoice..amount", IdFault.NAME),
        ("billing.py::Invoice.", IdFault.NAME),
    )),
)
def test_a_malformed_id_names_its_fault(text: str, fault: IdFault) -> None:
    assert parse_symbol_id(text) == InvalidSymbolId(text=text, fault=fault)


def test_an_id_with_a_bad_path_names_the_path() -> None:
    found = parse_symbol_id("../billing.py::total")
    assert isinstance(found, InvalidSymbolId)
    assert isinstance(found.fault, InvalidPath)
