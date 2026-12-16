from typing import Final

from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.diff import BodyChanged, SymbolRemoved, diff_symbols
from librarian.core.digests import Digest
from librarian.core.edges import Edge, EdgeKind, Evidence
from librarian.core.graph import NameUse, edges_to
from librarian.core.indexers import IndexPlan, given
from librarian.core.symbols import Function, Position, Span, SymbolId
from tests.support import repo_path, symbol

F: Final = symbol("a.py::f")
G: Final = symbol("a.py::g")
U: Final = symbol("b.py::u")
OLD: Final = symbol("a.py::Old")
GONE: Final = symbol("a.py::Gone")
NEW: Final = symbol("a.py::New")


def _symbol(sid: SymbolId, parent: SymbolId, body: str) -> Function:
    return Function(
        id=sid,
        parent=parent,
        span=Span(
            start=Position(line=1, column=0), end=Position(line=2, column=0)
        ),
        name_at=Position(line=1, column=4),
        signature=Digest("h"),
        body=Digest(body),
    )


def test_changes_carry_the_parent_of_their_symbol() -> None:
    old = FrozenOrderedDict((
        (F, _symbol(F, OLD, "1")),
        (G, _symbol(G, GONE, "1")),
    ))
    new = FrozenOrderedDict(((F, _symbol(F, NEW, "2")),))
    assert diff_symbols(old, new=new) == FrozenList((
        BodyChanged(symbol_id=F, parent=NEW),
        SymbolRemoved(symbol_id=G, parent=GONE),
    ))


def test_name_uses_point_at_the_symbol_from_their_path() -> None:
    uses = FrozenList((
        NameUse(src=U, path=repo_path("b.py")),
        NameUse(src=F, path=repo_path("a.py")),
    ))
    assert edges_to(
        F,
        scip=FrozenList(),
        names=uses,
        target=_symbol(F, NEW, "1"),
        kinds=None,
    ) == FrozenList((
        Edge(
            src=U,
            dst=F,
            kind=EdgeKind.CALL,
            path=repo_path("b.py"),
            evidence=Evidence.NAME,
        ),
    ))


def test_given_commands_make_a_plan_with_nothing_else() -> None:
    assert given(("a", "b"), project="app") == IndexPlan(
        project="app",
        setup=FrozenList(),
        commands=FrozenList(("a", "b")),
        environment=None,
        tsconfig=None,
    )
