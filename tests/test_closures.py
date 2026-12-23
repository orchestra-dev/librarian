from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.closures import (
    by_path,
    closure,
    closures,
    members,
    own,
    routes,
)
from librarian.core.symbols import SymbolId
from tests.support import repo_path, symbol, symbols

ORDER: Final = symbols("a.py::f", "a.py::g", "b.py::h", "b.py::k")
LINKS: Final = FrozenOrderedDict((
    (symbol("a.py::f"), symbols("a.py::g")),
    (symbol("a.py::g"), symbols("a.py::f", "b.py::k")),
    (symbol("b.py::h"), symbols("a.py::f")),
    (symbol("c.py::outside"), symbols("b.py::h")),
))


def _links(each: SymbolId) -> FrozenList[SymbolId]:
    return LINKS.get(each, FrozenList())


CLOSURES: Final = closures(ORDER, links=_links)


def _reached(*seeds: str) -> FrozenList[SymbolId]:
    input_closure = closure(symbols(*seeds), closures=CLOSURES)
    return members(input_closure, closures=CLOSURES)


def test_a_closure_follows_links_through_a_cycle_in_the_given_order() -> None:
    assert _reached("b.py::h") == ORDER


def test_routes_keep_the_first_shortest_path_through_a_cycle() -> None:
    edges = FrozenOrderedDict[str, FrozenOrderedSet[str]]((
        ("a", FrozenOrderedSet(("b", "c"))),
        ("b", FrozenOrderedSet(("c", "d"))),
        ("c", FrozenOrderedSet(("a", "d"))),
    ))
    assert FrozenList(routes("a", edges=edges)) == (
        ("a", ("a",)),
        ("b", ("a", "b")),
        ("c", ("a", "c")),
        ("d", ("a", "b", "d")),
    )


def test_a_closure_inside_a_cycle_reaches_the_whole_cycle_and_beyond() -> None:
    assert _reached("a.py::g") == symbols("a.py::f", "a.py::g", "b.py::k")


def test_a_symbol_without_links_reaches_only_itself() -> None:
    assert _reached("b.py::k") == symbols("b.py::k")


def test_a_seed_outside_the_order_reaches_what_its_links_reach() -> None:
    assert _reached("c.py::outside") == ORDER


def test_a_changed_edge_changes_reach_for_the_same_symbol_order() -> None:
    links = LINKS | FrozenOrderedDict.of({
        symbol("b.py::h"): symbols("b.py::k")
    })

    def changed_links(each: SymbolId) -> FrozenList[SymbolId]:
        return links.get(each, FrozenList())

    changed = closures(ORDER, links=changed_links)
    input_closure = closure(symbols("b.py::h"), closures=changed)
    assert members(input_closure, closures=changed) == symbols(
        "b.py::h", "b.py::k"
    )
    assert _reached("b.py::h") == ORDER


def test_an_unknown_seed_without_links_reaches_nothing() -> None:
    assert _reached("c.py::nowhere") == FrozenList()


def test_own_marks_only_the_named_symbols() -> None:
    mask = own(symbols("b.py::k", "c.py::nowhere"), closures=CLOSURES)
    assert members(mask, closures=CLOSURES) == symbols("b.py::k")


def test_paths_mark_the_symbols_each_file_defines() -> None:
    found = FrozenOrderedDict(
        (path, members(mask, closures=CLOSURES))
        for path, mask in by_path(CLOSURES).items()
    )
    assert found == FrozenOrderedDict((
        (repo_path("a.py"), symbols("a.py::f", "a.py::g")),
        (repo_path("b.py"), symbols("b.py::h", "b.py::k")),
    ))
    assert FrozenOrderedSet(found) == FrozenOrderedSet(sorted(found, key=str))
