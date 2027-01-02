from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedSet

from librarian.core.symbols import SymbolId
from tests.examples import narrowed_files
from tests.recorded import recorded_repo
from tests.support import symbol
lazy from librarian.shell.infrastructure.graph import GraphStore

MODULE: Final = "src/pkg/__init__.py"


def _sid(qualname: str) -> SymbolId:
    return symbol(f"{MODULE}::{qualname}")


@pytest.fixture(scope="module")
def indexed(tmp_path_factory: pytest.TempPathFactory) -> GraphStore:
    return recorded_repo(
        narrowed_files(), tmp_path_factory.mktemp("narrowed") / "graph.db"
    ).graph


@pytest.mark.parametrize(
    ("caller", "called"),
    FrozenList(("asserted", "C.refresh"), ("matched", "C.refresh")),
)
def test_a_call_on_a_typed_receiver_links_its_method(
    indexed: GraphStore,
    caller: str,
    called: str,
) -> None:
    assert _sid(called) in FrozenOrderedSet.of(
        edge.dst for edge in indexed.edges_from(_sid(caller))
    )
