from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.agents import AgentName, Named
from librarian.core.claims import (
    ClaimResult,
    Edit,
    Held,
    Module,
    Reading,
    Terms,
    describe,
)
from librarian.core.digests import Digest
from librarian.core.edges import Edge, EdgeKind, Evidence
from librarian.core.graph import Impact
from librarian.core.holds import (
    Agent,
    Aspect,
    BothWrite,
    Claim,
    Commit,
    Hold,
    HoldId,
    Stated,
    WorktreeRoot,
)
from librarian.core.inventory import NO_COLLECTION
from librarian.core.keys import Key
from librarian.core.symbols import Function, Position, Span, SymbolId, TopLevel
from librarian.shell.interfaces.mcp import (
    AspectView,
    HoldView,
    Hop,
    ImpactDetail,
    claim_view,
    hold_views,
    impact_view,
    symbol_views,
)
from tests.support import repo_path, symbol, symbols

REACH: Final = FrozenOrderedDict[SymbolId, int]((
    (symbol("b.py::g"), 2),
    (symbol("a.py::f"), 1),
    (symbol("a.py::e"), 2),
))
TESTS: Final = symbols("tests/t.py::test_f")
IMPACT: Final = Impact(reach=REACH, candidates=TESTS)
CALL: Final = Edge(
    src=symbol("a.py::f"),
    dst=symbol("b.py::g"),
    kind=EdgeKind.CALL,
    path=repo_path("a.py"),
)
NAMED: Final = Edge(
    src=symbol("a.py::f"),
    dst=symbol("b.py::h"),
    kind=EdgeKind.REF,
    path=repo_path("a.py"),
    evidence=Evidence.NAME,
)


SPAN: Final = Span(
    start=Position(line=2, column=0), end=Position(line=4, column=8)
)
FUNCTION: Final = Function(
    id=symbol("a.py::f"),
    parent=None,
    span=SPAN,
    name_at=Position(line=2, column=4),
    signature=Digest("h"),
    body=Digest("b"),
)


def test_a_claim_view_carries_the_result() -> None:
    assert claim_view(REFUSED) == FrozenOrderedDict((
        ("ok", False),
        ("pending", None),
        ("granted", FrozenList()),
        ("conflicts", FrozenList((describe(CONFLICT),))),
        ("error", "capped"),
        ("tests", FrozenList()),
        ("unlinked", None),
        ("warning", None),
    ))


def test_a_hold_view_names_every_field() -> None:
    views = hold_views((HELD,))
    (view,) = views
    intent = view.get("intent")
    assert intent.kind == "stated"
    assert intent.text == "fix"
    assert views == FrozenList((
        HoldView(
            id=7,
            agent="ann",
            writes=FrozenList((
                AspectView(symbol="a.py::f", aspect="body"),
                AspectView(symbol="a.py::", aspect="members"),
            )),
            reads=FrozenList((
                AspectView(symbol="b.py::", aspect="signature"),
            )),
            intent=intent,
            base="abc",
            expires_at=5.0,
            warning=None,
        ),
    ))


HELD: Final = Held(
    id=HoldId(7),
    holder=Named(name=AgentName("ann")),
    terms=Terms(
        edits=FrozenOrderedSet((
            Edit(target=FUNCTION, aspect=Aspect.BODY),
            Edit(target=Module(path=repo_path("a.py")), aspect=Aspect.MEMBERS),
        )),
        reads=FrozenList((
            Reading(
                target=Module(path=repo_path("b.py")), aspect=Aspect.SIGNATURE
            ),
        )),
        intent=Stated(text="fix"),
    ),
    fingerprint=Key("k"),
    base=Commit("abc"),
    worktree=WorktreeRoot("repo"),
    expires_at=5.0,
)
BOB: Final = Hold(
    id=HoldId(1),
    claim=Claim(
        holder=Agent(name=AgentName("bob")),
        writes=FrozenList(),
        reads=FrozenList(),
        intent=Stated(text=""),
    ),
    fingerprint=Key("k"),
    base=None,
)
CONFLICT: Final = BothWrite(
    hold=BOB,
    subject=symbol("a.py::g"),
    wanted=Aspect.BODY,
    held=Aspect.SIGNATURE,
)
REFUSED: Final = ClaimResult(
    granted=FrozenList(), conflicts=FrozenList((CONFLICT,)), error="capped"
)


def test_symbol_views_list_declarations_only() -> None:
    found = symbol_views(
        FrozenList((
            FUNCTION,
            TopLevel(path=repo_path("a.py"), span=SPAN, body=Digest("b")),
        ))
    )
    assert found == FrozenList((
        FrozenOrderedDict((
            ("id", "a.py::f"),
            ("kind", "function"),
            ("lines", (2, 4)),
        )),
    ))


def test_impact_lists_hops_nearest_first_and_its_tests() -> None:
    assert impact_view(IMPACT, view=ImpactDetail.ALL) == FrozenOrderedDict((
        (
            "affected",
            FrozenList((
                Hop(symbol="a.py::f", hops=1),
                Hop(symbol="a.py::e", hops=2),
                Hop(symbol="b.py::g", hops=2),
            )),
        ),
        ("tests", FrozenList()),
        ("candidates", FrozenList(("tests/t.py::test_f",))),
        ("collection", NO_COLLECTION),
    ))
    assert impact_view(IMPACT, view=ImpactDetail.TESTS) == FrozenOrderedDict((
        ("tests", FrozenList()),
        ("candidates", FrozenList(("tests/t.py::test_f",))),
        ("collection", NO_COLLECTION),
    ))
