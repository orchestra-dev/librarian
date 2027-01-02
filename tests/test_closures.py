from itertools import pairwise
from typing import Final

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
    OrderedSet,
)
from std.consumers import tallied

from librarian.core.closures import (
    Closures,
    SymbolOrder,
    by_path,
    closure,
    members,
    own,
    routes,
)
from librarian.core.symbols import SymbolId
from tests.calls import CallLog, call
from tests.support import repo_path, symbol, symbols

ORDER: Final = symbols("a.py::f", "a.py::g", "b.py::h", "b.py::k")
LINKS: Final = FrozenOrderedDict(
    (symbol("a.py::f"), symbols("a.py::g")),
    (symbol("a.py::g"), symbols("a.py::f", "b.py::k")),
    (symbol("b.py::h"), symbols("a.py::f")),
    (symbol("c.py::outside"), symbols("b.py::h")),
)


def _links(each: SymbolId) -> FrozenList[SymbolId]:
    return LINKS.get(each, FrozenList())


POSITIONS: Final = SymbolOrder(ORDER)
CLOSURES: Final = Closures(POSITIONS, links=_links)


def _reached(*seeds: str) -> FrozenList[SymbolId]:
    input_closure = closure(symbols(*seeds), closures=CLOSURES)
    return members(input_closure, closures=CLOSURES)


def test_a_closure_follows_links_through_a_cycle_in_the_given_order() -> None:
    assert _reached("b.py::h") == ORDER


def _walked(seen: OrderedSet[SymbolId]) -> OrderedSet[SymbolId]:
    linked = FrozenOrderedSet.of(
        target for each in seen for target in _links(each) if target in ORDER
    )
    return seen if linked <= seen else _walked(seen | linked)


def _plain(seeds: OrderedSequence[SymbolId]) -> OrderedSequence[SymbolId]:
    found = _walked(FrozenOrderedSet.of(seeds))
    return FrozenList.of(each for each in ORDER if each in found)


def _traced(seeds: OrderedSequence[SymbolId]) -> OrderedSequence[SymbolId]:
    mask = closure(seeds, closures=CLOSURES)
    return members(mask, closures=CLOSURES)


def test_every_pair_of_seeds_reaches_what_a_plain_walk_reaches() -> None:
    every = FrozenList.of(
        FrozenList(first, second) for first in ORDER for second in ORDER
    )
    assert FrozenList.of(map(_traced, every)) == FrozenList.of(
        map(_plain, every)
    )


def test_routes_keep_the_first_shortest_path_through_a_cycle() -> None:
    edges = FrozenOrderedDict[str, FrozenOrderedSet[str]](
        ("a", FrozenOrderedSet("b", "c")),
        ("b", FrozenOrderedSet("c", "d")),
        ("c", FrozenOrderedSet("a", "d")),
    )
    assert FrozenList.of(routes("a", edges=edges)) == (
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

    changed = Closures(POSITIONS, links=changed_links)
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
    found = FrozenOrderedDict.of_pairs(
        (path, members(mask, closures=CLOSURES))
        for path, mask in by_path(CLOSURES).items()
    )
    assert found == FrozenOrderedDict(
        (repo_path("a.py"), symbols("a.py::f", "a.py::g")),
        (repo_path("b.py"), symbols("b.py::h", "b.py::k")),
    )
    assert FrozenOrderedSet.of(found) == FrozenOrderedSet.of(
        sorted(found, key=str)
    )


def test_only_requested_dependencies_are_expanded_once_per_graph() -> None:
    visited = CallLog()

    def observed(symbol_id: SymbolId) -> FrozenList[SymbolId]:
        visited.add("links", symbol_id)
        return _links(symbol_id)

    view = Closures(POSITIONS, links=observed)
    seeds = symbols("a.py::f")
    assert own(seeds, closures=view)
    assert not visited.calls
    mask = closure(seeds, closures=view)
    assert members(mask, closures=view) == symbols(
        "a.py::f", "a.py::g", "b.py::k"
    )
    _ = closure(symbols("a.py::g"), closures=view)
    assert (visited.calls ^ tallied()) == (
        (
            call("links", each)
            for each in symbols("a.py::f", "a.py::g", "b.py::k")
        )
        ^ tallied()
    )


def test_an_outside_link_cannot_bridge_missing_symbols() -> None:
    def leaving(each: SymbolId) -> FrozenList[SymbolId]:
        if each == symbol("a.py::f"):
            return symbols("c.py::outside")
        return _links(each)

    view = Closures(POSITIONS, links=leaving)
    starts = symbols("a.py::f", "b.py::k")
    assert members(closure(starts, closures=view), closures=view) == starts
    outside = closure(symbols("c.py::outside"), closures=view)
    assert members(outside, closures=view) == symbols("a.py::f", "b.py::h")


def test_reaching_the_end_of_a_deep_chain_does_not_require_recursion() -> None:
    chain = FrozenList.of(symbol(f"a.py::f{index}") for index in range(1500))
    successors = FrozenOrderedDict.of_pairs(pairwise(chain))

    def links(node: SymbolId) -> FrozenList[SymbolId]:
        found = successors.get(node)
        return FrozenList(found) if found is not None else FrozenList()

    view = Closures(SymbolOrder(chain), links=links)
    mask = closure(symbols("a.py::f0"), closures=view)
    assert members(mask, closures=view) == chain
