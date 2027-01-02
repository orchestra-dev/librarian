import pytest
from std.collections import FrozenList, FrozenOrderedSet
lazy from std.collections import OrderedSet

from librarian.core.symbols import SymbolId
from tests.examples import package_files
from tests.recorded import recorded_repo
from tests.support import IMPLICIT_MODULE, symbol
lazy from librarian.shell.infrastructure.graph import GraphStore


def _sid(qualname: str) -> SymbolId:
    return symbol(f"{IMPLICIT_MODULE}::{qualname}")


@pytest.fixture(scope="module")
def indexed_package(tmp_path_factory: pytest.TempPathFactory) -> GraphStore:
    return recorded_repo(
        package_files(), tmp_path_factory.mktemp("package") / "graph.db"
    ).graph


def _uses(found: GraphStore, qualname: str) -> OrderedSet[SymbolId]:
    return FrozenOrderedSet.of(
        edge.dst for edge in found.edges_from(_sid(qualname))
    )


@pytest.mark.parametrize(
    ("caller", "implicit"),
    FrozenList(
        ("build", "Plain.__init__"),
        ("make", "Data.__post_init__"),
        ("inherited", "Plain.__init__"),
        ("show", "Plain.__str__"),
        ("rep", "Plain.__repr__"),
        ("fmt", "Plain.__str__"),
        ("fmt_repr", "Plain.__repr__"),
        ("fallback", "Shown.__repr__"),
        ("typed_constant", "Plain.__str__"),
        ("typed_constant", "Plain.__repr__"),
        ("qualified_constant", "Plain.__str__"),
        ("qualified_constant", "Plain.__repr__"),
        ("returned_constant", "Plain.__str__"),
        ("returned_constant", "Plain.__repr__"),
        ("constructed_constant", "Shown.__repr__"),
        ("either_str", "Plain.__str__"),
        ("either_str", "Shown.__repr__"),
        ("constructed", "Plain.__str__"),
        ("measure", "Plain.size"),
        ("param_str", "Plain.__str__"),
        ("param_repr", "Plain.__repr__"),
        ("param_fmt", "Plain.__str__"),
        ("Plain.describe", "Plain.__str__"),
        ("Holder.field_fmt", "Plain.__str__"),
        ("Holder.assigned_str", "Plain.__str__"),
        ("Holder.property_repr", "Plain.__repr__"),
        ("attribute_str", "Plain.__str__"),
        ("comprehension_str", "Plain.__str__"),
        ("comprehension_fmt", "Plain.__str__"),
        ("aliased_each", "Plain.__str__"),
        ("loop_each", "Plain.__repr__"),
        ("Shelf.field_each", "Plain.__str__"),
        ("Shelf.property_each", "Plain.__str__"),
        ("fail", "Failed.__init__"),
        ("run_command", "Hook.run"),
        ("run_command", "Gate.run"),
        ("run_either", "Gate.run"),
        ("run_optional", "Gate.run"),
        ("run_maybe", "Gate.run"),
        ("run_union", "Gate.run"),
        ("run_site", "Gate.at"),
        ("site_at", "Hook.at"),
        ("site_at", "Gate.at"),
        ("Station.run", "Gate.run"),
    ),
)
def test_an_implicit_call_links_its_caller_to_the_implementation(
    indexed_package: GraphStore,
    caller: str,
    implicit: str,
) -> None:
    assert _sid(implicit) in _uses(indexed_package, caller)


def test_a_conversion_links_only_the_dunder_python_calls(
    indexed_package: GraphStore,
) -> None:
    assert _sid("Plain.__repr__") not in _uses(indexed_package, "show")


def test_a_name_whose_value_has_no_declared_type_links_nothing(
    indexed_package: GraphStore,
) -> None:
    assert _sid("Plain.__str__") not in _uses(indexed_package, "opaque_value")


def test_an_iterable_without_a_declared_element_type_links_nothing(
    indexed_package: GraphStore,
) -> None:
    assert _sid("Plain.__str__") not in _uses(indexed_package, "opaque_each")
