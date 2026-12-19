from functools import partial
from typing import Final
lazy from collections.abc import Iterable
lazy from pathlib import Path

import pytest
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)

from librarian.core.agents import Named, SessionId, Subagent, name_of
from librarian.core.claims import (
    ClaimPlan,
    ClaimResult,
    Edit,
    Module,
    Reading,
    Terms,
    describe,
    dropped,
    plan_claim,
    released,
    resolve,
    subject_of,
    touching,
)
from librarian.core.holds import AgentName, Aspect, Auto, Stated, WorktreeRoot
from librarian.core.keys import Snapshot
from librarian.core.notices import Drift, Message
from librarian.core.selection import Graph, import_graph
from librarian.core.symbols import extract
from librarian.core.tree import file_tree
from librarian.shell.infrastructure.holds import HoldStore
from librarian.shell.infrastructure.shared.database import connect
from tests.support import (
    BILLING,
    PINS,
    FakeClock,
    regular,
    repo_path,
    symbol,
)
lazy from librarian.core.agents import Identity
lazy from librarian.core.claims import Held
lazy from librarian.core.holds import Intent
lazy from librarian.core.symbols import SymbolId

TOTAL: Final = symbol("billing.py::total")
VAT: Final = symbol("billing.py::Invoice.vat")
INVOICE: Final = symbol("billing.py::Invoice")
WHOLE: Final = symbol("billing.py::")
A: Final = AgentName("a")
BILLING_PY: Final = repo_path("billing.py")
STATED: Final = Stated(text="")
STORED_TERMS: Final = '{"edits":[{"target":{"kind":"function","id":"billing.py::total","parent":null,"span":{"start":{"line":6,"column":0},"end":{"line":7,"column":38}},"name_at":{"line":6,"column":4},"signature":"72d5554a2f0463b0","body":"6f7845ec2342dbd7"},"aspect":"body"}],"reads":[{"target":{"path":"billing.py"},"aspect":"signature"}],"intent":{"kind":"stated","text":""}}'


def _snapshot() -> Snapshot:
    tree = file_tree(FrozenList((BILLING_PY,)))
    found = FrozenList(extract(BILLING_PY, source=BILLING.encode()).values())
    return Snapshot(
        tree=tree,
        graph=Graph.of(
            import_graph(FrozenList(), tree=tree),
            symbols=found,
            edges=FrozenList(),
        ),
        files=FrozenOrderedDict(((BILLING_PY, regular("billing")),)),
        pins=PINS,
    )


SNAPSHOT: Final = _snapshot()


@pytest.fixture
def store(tmp_path: Path, clock: FakeClock) -> HoldStore:
    return HoldStore(path=tmp_path / "holds.db", ttl=600, clock=clock)


def _claim(
    store: HoldStore,
    agent: Identity | str,
    aspect: Aspect,
    *symbol_ids: SymbolId,
    reads: Iterable[SymbolId] = (),
    intent: Intent = STATED,
) -> ClaimResult:
    targets = resolve(FrozenList(symbol_ids), graph=SNAPSHOT.graph)
    widening = resolve(FrozenList(reads), graph=SNAPSHOT.graph)
    assert isinstance(targets, FrozenOrderedDict)
    assert isinstance(widening, FrozenOrderedDict)
    edits = FrozenOrderedSet(
        Edit(target=target, aspect=aspect) for target in targets.values()
    )
    terms = Terms(
        edits=edits,
        reads=FrozenList(
            Reading(target=target, aspect=Aspect.SIGNATURE)
            for target in widening.values()
        ),
        intent=intent,
    )
    who = Named(name=AgentName(agent)) if isinstance(agent, str) else agent
    name = name_of(who)

    def plan(live: OrderedSequence[Held], cap: int) -> ClaimPlan:
        return plan_claim(
            name, terms=terms, snapshot=SNAPSHOT, live=live, cap=cap
        )

    return store.claim(
        who,
        plan=plan,
        base=None,
        worktree=WorktreeRoot("repo"),
    )


def _owners(store: HoldStore, symbol_id: SymbolId) -> OrderedSequence[Held]:
    return touching(symbol_id, live=store.active(), snapshot=SNAPSHOT)


def _every(_held: Held) -> bool:
    return True


def _later(store: HoldStore, clock: FakeClock, seconds: float) -> HoldStore:
    return HoldStore(
        path=store.path,
        ttl=store.ttl,
        max_per_agent=store.max_per_agent,
        clock=FakeClock(now=clock.now + seconds),
    )


def _notify(store: HoldStore, text: str) -> int:
    def plan(live: OrderedSequence[Held]) -> Drift:
        return Drift(
            messages=FrozenList(
                Message(hold=held.id, agent=held.agent, text=text)
                for held in live
            ),
            rebased=FrozenList(),
        )

    return store.drift(plan)


def _stored_notices(path: Path) -> FrozenList[tuple[int]]:
    with connect(path) as db:
        return FrozenList[tuple[int]](
            db.execute("SELECT id FROM notices").fetchall()
        )


def test_reading_notices_deletes_them(store: HoldStore) -> None:
    assert _claim(store, "a", Aspect.BODY, TOTAL).ok
    assert _notify(store, "total moved") == 1
    assert [notice.message for notice in store.notices(A)] == ["total moved"]
    assert not store.notices(A)
    assert not _stored_notices(store.path)


def test_notices_go_with_their_expired_hold(
    store: HoldStore, clock: FakeClock
) -> None:
    assert _claim(store, "a", Aspect.BODY, TOTAL).ok
    assert _notify(store, "total moved") == 1
    assert not _later(store, clock, 700).active()
    assert not _stored_notices(store.path)


def test_a_claim_is_all_or_nothing(store: HoldStore) -> None:
    assert _claim(store, "a", Aspect.BODY, TOTAL).ok
    result = _claim(store, "b", Aspect.BODY, VAT, TOTAL)
    assert not result.ok
    assert not result.granted
    assert not _owners(store, VAT)


def test_a_signature_hold_covers_a_body_write(store: HoldStore) -> None:
    assert _claim(store, "a", Aspect.SIGNATURE, TOTAL).ok
    covered = _claim(store, "a", Aspect.BODY, TOTAL)
    assert covered.ok
    assert not covered.granted
    assert _claim(store, "a", Aspect.SIGNATURE, VAT).granted


def _described(result: ClaimResult) -> FrozenList[str]:
    return FrozenList(map(describe, result.conflicts))


def test_a_file_body_write_holds_every_symbol_in_it(store: HoldStore) -> None:
    assert _claim(store, "a", Aspect.BODY, WHOLE).ok
    assert _described(_claim(store, "b", Aspect.BODY, TOTAL)) == FrozenList((
        f"{TOTAL}: you write its body, a writes its body",
    ))


def test_a_file_write_is_refused_while_a_symbol_in_it_is_held(
    store: HoldStore,
) -> None:
    assert _claim(store, "b", Aspect.BODY, TOTAL).ok
    assert _described(_claim(store, "a", Aspect.SIGNATURE, WHOLE)) == (
        FrozenList((f"{TOTAL}: you write its signature, b writes its body",))
    )


def test_a_file_members_write_clashes_only_with_the_module(
    store: HoldStore,
) -> None:
    assert _claim(store, "a", Aspect.MEMBERS, WHOLE).ok
    assert _claim(store, "b", Aspect.SIGNATURE, TOTAL).ok
    assert _described(_claim(store, "c", Aspect.SIGNATURE, WHOLE)) == (
        FrozenList((
            f"{WHOLE}: you write its signature, a writes its members",
            f"{TOTAL}: you write its signature, b writes its signature",
        ))
    )


def test_holds_expire_and_renew(store: HoldStore, clock: FakeClock) -> None:
    assert _claim(store, "a", Aspect.BODY, TOTAL).ok
    assert _later(store, clock, 500).renew(A, renewable=_every) == 1
    assert _owners(_later(store, clock, 1000), TOTAL)
    later = _later(store, clock, 1700)
    assert not _owners(later, TOTAL)
    assert _claim(later, "b", Aspect.BODY, TOTAL).ok


def test_renew_skips_the_holds_it_is_not_asked_to_renew(
    store: HoldStore, clock: FakeClock
) -> None:
    assert _claim(store, "a", Aspect.BODY, TOTAL).ok
    assert _claim(store, "a", Aspect.BODY, VAT).ok
    kept = FrozenList(held.id for held in store.holds_for(A))[:1]
    later = _later(store, clock, 500)

    def renewable(held: Held) -> bool:
        return held.id in kept

    assert later.renew(A, renewable=renewable) == 1
    assert [held.id for held in _later(store, clock, 1000).holds_for(A)] == [
        *kept
    ]


def test_an_expired_hold_is_gone_once_seen_late(
    store: HoldStore, clock: FakeClock
) -> None:
    assert _claim(store, "a", Aspect.BODY, TOTAL).ok
    assert not _later(store, clock, 700).holds_for(A)
    assert not store.holds_for(A)


def test_the_cap_admits_exactly_its_count(store: HoldStore) -> None:
    capped = HoldStore(
        path=store.path, ttl=store.ttl, clock=store.clock, max_per_agent=2
    )
    assert _claim(capped, "a", Aspect.BODY, TOTAL).ok
    refused = _claim(capped, "a", Aspect.BODY, VAT, INVOICE)
    assert refused.error == "hold cap reached: 1 held + 2 asked > 2"
    assert _claim(capped, "a", Aspect.BODY, VAT).ok


def test_release_drops_the_named_symbols_then_the_rest(
    store: HoldStore,
) -> None:
    assert _claim(store, "a", Aspect.BODY, TOTAL, VAT).ok
    assert _claim(store, "a", Aspect.BODY, reads=(INVOICE,)).ok
    named = partial(
        released, symbols=FrozenOrderedSet((TOTAL,)), snapshot=SNAPSHOT
    )
    assert store.release(A, revise=named) == 1
    assert [
        [edit.aspect for edit in held.terms.edits]
        for held in store.holds_for(A)
    ] == [[Aspect.BODY], []]
    assert store.release(A, revise=dropped) == 2
    assert not store.holds_for(A)


def test_release_counts_holds_not_their_writes_and_reads(
    store: HoldStore,
) -> None:
    assert _claim(store, "a", Aspect.BODY, TOTAL, reads=(INVOICE,)).ok
    assert store.release(A, revise=dropped) == 1


def test_a_hold_stores_its_terms_as_tagged_json(store: HoldStore) -> None:
    module = symbol("billing.py::")
    assert _claim(store, "a", Aspect.BODY, TOTAL, reads=(module,)).ok
    with connect(store.path) as db:
        stored = db.execute("SELECT terms FROM holds").fetchall()
    (held,) = store.active()
    assert stored == [(STORED_TERMS,)]
    assert held.terms.reads == (
        Reading(target=Module(path=BILLING_PY), aspect=Aspect.SIGNATURE),
    )


@pytest.mark.parametrize("intent", FrozenList((Auto(), Stated(text="tidy"))))
def test_a_hold_reads_back_its_intent(store: HoldStore, intent: Intent) -> None:
    assert _claim(store, "a", Aspect.BODY, TOTAL, intent=intent).ok
    (held,) = store.active()
    assert held.terms.intent == intent


def test_a_store_of_an_older_schema_is_rebuilt(tmp_path: Path) -> None:
    path = tmp_path / "holds.db"
    with connect(path) as old:
        _ = old.executescript(
            "CREATE TABLE leases (id INTEGER); CREATE TABLE notices (symbol_id TEXT);"
        )
    _ = HoldStore(path=path)
    with connect(path) as db:
        tables = db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ('leases', 'holds', 'notices') ORDER BY name"
        ).fetchall()
        columns = db.execute(
            "SELECT name FROM pragma_table_info('notices')"
        ).fetchall()
    assert tables == [("holds",), ("notices",)]
    assert ("hold",) in columns


def test_a_hold_on_a_setting_reads_back_as_that_setting(
    store: HoldStore,
) -> None:
    ruff = symbol("pyproject.toml::tool.ruff")
    assert _claim(store, "a", Aspect.BODY, ruff, reads=(ruff,)).ok
    (held,) = store.active()
    assert FrozenList(reading.target for reading in held.terms.reads) == (
        subject_of(ruff),
    )
    assert FrozenList(edit.target for edit in held.terms.edits) == (
        subject_of(ruff),
    )


LANE: Final = Subagent(session=SessionId("s"), agent="x")


@pytest.mark.parametrize(
    "holder",
    FrozenList((LANE, Named(name=AgentName("s/x"), session=SessionId("s")))),
)
def test_a_hold_keeps_its_agents_session(
    store: HoldStore, holder: Subagent | Named
) -> None:
    assert _claim(store, holder, Aspect.BODY, TOTAL).ok
    (held,) = store.active()
    assert (held.agent, held.holder) == ("s/x", holder)
