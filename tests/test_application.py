from dataclasses import replace
from enum import Enum
from functools import partial
from pathlib import Path
from typing import Final
lazy from collections.abc import Iterable

import pytest
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)

from librarian.core import units
from librarian.core.agents import Named, Session, SessionId, Subagent
from librarian.core.claims import ClaimResult, Edit, Reading, Terms
from librarian.core.codemap import CodeMap
from librarian.core.declarations import AlwaysRuns
from librarian.core.diff import SignatureChanged, change_line
from librarian.core.digests import Digest, blob_id
from librarian.core.edges import Edge, EdgeKind
from librarian.core.holds import AgentName, Aspect, Stated
from librarian.core.indexers import (
    RUST_ANALYZER,
    RUST_SCIP,
    BuildSources,
    Detect,
    FailedBuild,
)
from librarian.core.keys import GraphChanged, IndexerMissing, Snapshot
from librarian.core.recordings import UnknownModule, UnparsableTest
from librarian.core.resync import Since, resync_paths
from librarian.core.scip import (
    NO_CONTENTS,
    IndexContents,
    IndexMeta,
    decode_index,
    index_meta,
    scip_edges,
)
from librarian.core.selection import tree_files
from librarian.core.symbols import body_of, extract
from librarian.core.units import Unit, UnknownTest
from librarian.core.writes import WRITE, HookPath, ToolInput, WriteRequest
from librarian.shell.application import (
    CaseRun,
    Librarian,
    ModuleRun,
    Notification,
    RunRecordings,
    SessionRuns,
    recorded,
)
from librarian.shell.history import Advance, History, RevisionInfo
from librarian.shell.infrastructure.graph import GraphStore
from librarian.shell.infrastructure.index import unwrapped
from librarian.shell.interfaces.library import Keys
from librarian.shell.interfaces.mcp import claim_view
from tests.fakes import (
    EMPTY_INDEX,
    TREE_ROOT,
    FakeGraph,
    FakeHolds,
    FakeIndex,
    FakeNotes,
    FakeOutcomes,
    FakeTree,
    FakeWorktree,
    IndexPresence,
    call,
    configured,
)
from tests.scip_fixtures import CALLER, billing_index
from tests.support import (
    BILLING,
    TESTS,
    FakeCode,
    entry,
    repo_path,
    symbol,
    symbols,
    unit_keys,
    write_file,
)
from tests.test_data_keys import PYTEST
lazy from librarian.core.agents import Identity
lazy from librarian.core.check import Decision
lazy from librarian.core.recordings import CaseRecording
lazy from librarian.core.symbols import SymbolId

ROOT: Final = Path("/repo")
INDEX: Final = FrozenList(("index",))
P: Final = "billing.py"
PYPROJECT: Final = "pyproject.toml"
TOTAL: Final = symbol("billing.py::total")
AMOUNT: Final = symbol("billing.py::Invoice.amount")
VAT: Final = symbol("billing.py::Invoice.vat")
INVOICE: Final = symbol("billing.py::Invoice")
REPORT: Final = symbol("caller.py::report")
TOPLEVEL: Final = symbol("caller.py::<toplevel>")
MODULE: Final = symbol("billing.py::")
TEST_AMOUNT: Final = symbol("tests/test_billing.py::test_amount")
MANDATORY: Final = f'[tool.librarian]\nalways = ["{TEST_AMOUNT}"]\n'
OPTIONAL: Final = "[tool.librarian]\nalways = []\n"
AGENT_A: Final = AgentName("a")
AGENT_B: Final = AgentName("b")
SRC: Final = BILLING.encode()
BODY_EDIT: Final = BILLING.replace("sum(i.price", "math.fsum(i.price").encode()
SIG_EDIT: Final = BILLING.replace(
    "def total(items):", "def total(items, discount=0):"
).encode()
FILES: Final = FrozenOrderedDict[str, str]((
    (P, BILLING),
    ("caller.py", CALLER),
    ("tests/test_billing.py", TESTS),
))
RS: Final = """struct Item {
    price: f64,
}

pub struct Invoice {
    items: Vec<Item>,
}

fn total(items: &[Item]) -> f64 {
    items.iter().map(|i| i.price).sum()
}

impl Invoice {
    pub fn amount(&self) -> f64 {
        total(&self.items)
    }
}
"""
CALC: Final = """RATE = 2


def double(value):
    return value * RATE


def unused():
    return 0
"""
TEST_CALC: Final = """from calc import double


def test_double():
    assert double(3) == 6
"""
UNCALLED: Final = """def test_nothing():
    assert True
"""
TEST_FILE: Final = repo_path("test_calc.py")
MODULE_CODE: Final = "<module>"


def _billing_contents() -> IndexContents:
    meta = index_meta(
        None,
        commands=FrozenList(),
        sources=FrozenOrderedDict(
            (path, text.encode()) for path, text in FILES.items()
        ),
    )
    tested = Edge(
        src=TEST_AMOUNT,
        dst=AMOUNT,
        kind=EdgeKind.CALL,
        path=repo_path("tests/test_billing.py"),
    )
    edges = scip_edges(unwrapped(decode_index(billing_index())), meta=meta)
    return IndexContents(edges=FrozenList((*edges, tested)), meta=meta)


def _librarian(
    worktree: FakeWorktree,
    index: FakeIndex | None = None,
    commands: Iterable[str] = (),
    holds: FakeHolds | None = None,
) -> Librarian:
    return Librarian(
        checkout=worktree,
        holds=holds if holds is not None else FakeHolds(),
        graph=FakeGraph(),
        notes=FakeNotes(),
        outcomes=FakeOutcomes(),
        index=index
        if index is not None
        else FakeIndex(stored=_billing_contents()),
        indexer=EMPTY_INDEX,
        tree=FakeTree(root=TREE_ROOT),
        indexers=configured(commands),
    )


def _billing() -> tuple[FakeWorktree, Librarian]:
    worktree = FakeWorktree(ROOT, FILES)
    return worktree, _librarian(worktree)


def _identity(agent: Identity | str) -> Identity:
    match agent:
        case str():
            return Named(name=AgentName(agent))
        case _:
            return agent


def _claim(
    found: Librarian,
    agent: Identity | str,
    aspect: Aspect,
    *symbol_ids: SymbolId,
    reads: Iterable[SymbolId] = (),
    read_as: Aspect = Aspect.SIGNATURE,
) -> ClaimResult:
    targets = found.resolve(FrozenList(symbol_ids))
    widening = found.resolve(FrozenList(reads))
    assert isinstance(targets, FrozenOrderedDict)
    assert isinstance(widening, FrozenOrderedDict)
    edits = FrozenOrderedSet(
        Edit(target=target, aspect=aspect) for target in targets.values()
    )
    terms = Terms(
        edits=edits,
        reads=FrozenList(
            Reading(target=target, aspect=read_as)
            for target in widening.values()
        ),
        intent=Stated(text=""),
    )
    return found.claim(_identity(agent), terms=terms)


def _read(
    found: Librarian,
    agent: Identity | str,
    *symbol_ids: SymbolId,
    aspect: Aspect = Aspect.SIGNATURE,
) -> ClaimResult:
    return _claim(found, agent, Aspect.BODY, reads=symbol_ids, read_as=aspect)


def _edit(
    worktree: FakeWorktree,
    found: Librarian,
    agent: Identity | str,
    path: str,
    change: tuple[bytes, bytes],
) -> Decision:
    old, new = change
    worktree.write(path, old)
    target = worktree.root / path
    decision = found.check_write(
        WriteRequest(
            tool=WRITE,
            target=target,
            agent=_identity(agent),
            tool_input=ToolInput(
                file_path=HookPath(str(target)), content=new.decode()
            ),
        )
    )
    assert decision is not None
    return decision


def _staged(worktree: FakeWorktree, data: bytes) -> None:
    worktree.write(P, data)
    worktree.stage()


def _conflicts(result: ClaimResult) -> FrozenList[str]:
    return claim_view(result).get("conflicts", FrozenList())


def test_full_and_incremental_keys_read_the_same_root_across_a_revert(
    tmp_path: Path,
) -> None:
    _, application = _billing()
    original = replace(
        application, graph=GraphStore.open(tmp_path / "graph.db")
    )
    before = Keys.opened(original)
    assert isinstance(before, Keys)
    contents = _billing_contents()
    redirected = replace(
        contents,
        edges=FrozenList(
            replace(edge, dst=AMOUNT)
            if edge.src == REPORT and edge.dst == TOTAL
            else edge
            for edge in contents.edges
        ),
    )
    edited = replace(
        original, index=FakeIndex(stored=redirected, stamped="edited")
    )
    with edited.verification() as current:
        changed = resync_paths(before.synced, after=current.synced)
        assert changed == FrozenOrderedSet((REPORT.path,))
        assert isinstance(changed, FrozenOrderedSet)
        _ = original.refresh()
        assert original.graph.synced() == before.synced
        full = current.snapshot(None)
        incremental = current.snapshot(
            Since(session=before.session, changed=changed)
        )
    assert isinstance(full, Snapshot)
    assert full == incremental
    assert full.graph.uses.get(REPORT) != before.session.graph.uses.get(REPORT)
    assert original.keys() == before.session
    assert edited.keys() == GraphChanged()


def test_an_edit_between_graph_refresh_and_keying_cannot_mix_file_versions(
    tmp_path: Path,
) -> None:
    worktree, application = _billing()
    found = replace(application, graph=GraphStore.open(tmp_path / "graph.db"))
    with found.verification() as current:
        _staged(worktree, BODY_EDIT)
        assert current.snapshot(None) == GraphChanged()
    refreshed = Keys.opened(found)
    assert isinstance(refreshed, Keys)
    assert refreshed.synced == found.graph.synced()


@pytest.mark.parametrize(
    ("before", "after"),
    FrozenList(((MANDATORY, OPTIONAL), (OPTIONAL, MANDATORY))),
)
def test_verification_keeps_the_declared_reuse_of_the_digested_project(
    before: str,
    after: str,
) -> None:
    worktree = FakeWorktree(
        ROOT, FrozenOrderedDict((*FILES.items(), (PYPROJECT, before)))
    )
    found = _librarian(worktree)
    baseline = Keys.opened(found)
    assert isinstance(baseline, Keys)
    worktree.after_digests = partial(worktree.write, PYPROJECT, after.encode())
    with found.verification() as current:
        snapshot = current.snapshot(None)
    assert isinstance(snapshot, Snapshot)
    assert snapshot.content(repo_path(PYPROJECT)) == blob_id(before.encode())
    unit = Unit(
        check=PYTEST,
        subject=units.TestCase(
            test=entry(snapshot.graph.by_id, TEST_AMOUNT), case=None
        ),
    )
    assert isinstance(
        entry(unit_keys((unit,), snapshot=snapshot), unit), AlwaysRuns
    ) == (before == MANDATORY)
    held = replace(baseline, session=snapshot)
    assert held.analysis.explain((unit,)) == baseline.analysis.explain((unit,))
    clean = Keys.opened(
        _librarian(
            FakeWorktree(
                ROOT, FrozenOrderedDict((*FILES.items(), (PYPROJECT, after)))
            )
        )
    )
    assert isinstance(clean, Keys)
    worktree.after_digests = None
    refreshed = baseline.refreshed()
    assert isinstance(refreshed, Keys)
    assert refreshed.session == clean.session


def test_refresh_drops_the_settings_and_manifest_of_a_missing_project() -> None:
    worktree = FakeWorktree(
        ROOT,
        FrozenOrderedDict((
            *FILES.items(),
            (PYPROJECT, '[project]\nname = "billing"\n'),
        )),
    )
    baseline = Keys.opened(_librarian(worktree))
    assert isinstance(baseline, Keys)
    worktree.write(PYPROJECT, None)
    refreshed = baseline.refreshed()
    clean_tree = FakeWorktree(
        ROOT, FrozenOrderedDict((*FILES.items(), (PYPROJECT, MANDATORY)))
    )
    clean_tree.write(PYPROJECT, None)
    clean = Keys.opened(_librarian(clean_tree))
    assert isinstance(refreshed, Keys)
    assert isinstance(clean, Keys)
    assert refreshed.session == clean.session


@pytest.mark.parametrize(
    ("path", "before", "after"),
    FrozenList((
        (".python-version", "3.15\n", "3.14\n"),
        (
            "uv.lock",
            "version = 1\n",
            'version = 1\n[[package]]\nname = "sample"\nversion = "1.0"\n',
        ),
    )),
)
def test_verification_refuses_pin_bytes_that_disagree_with_the_snapshot(
    path: str,
    before: str,
    after: str,
) -> None:
    worktree = FakeWorktree(
        ROOT, FrozenOrderedDict((*FILES.items(), (path, before)))
    )
    found = _librarian(worktree)
    worktree.after_digests = partial(worktree.write, path, after.encode())
    assert found.keys() == GraphChanged()


def test_an_untracked_pytest_config_cannot_change_verification_discovery() -> (
    None
):
    worktree, found = _billing()
    clean = Keys.opened(found)
    assert isinstance(clean, Keys)
    worktree.write("pytest.ini", b"[pytest]\npython_files = different_*.py\n")
    refreshed = clean.refreshed()
    assert isinstance(refreshed, Keys)
    assert refreshed.session == clean.session


def test_verification_uses_the_pytest_settings_of_the_digested_config() -> None:
    config = "pytest.ini"
    before = "[pytest]\npython_files = other_*.py\n"
    worktree = FakeWorktree(
        ROOT, FrozenOrderedDict((*FILES.items(), (config, before)))
    )
    found = _librarian(worktree)
    worktree.after_digests = partial(worktree.write, config, b"[pytest]\n")
    with found.verification() as current:
        snapshot = current.snapshot(None)
    assert isinstance(snapshot, Snapshot)
    assert snapshot.content(repo_path(config)) == blob_id(before.encode())
    test = next(
        file
        for file in tree_files(snapshot.tree)
        if file.path == TEST_AMOUNT.path
    )
    assert not snapshot.collection.includes(test)
    worktree.after_digests = None
    assert found.keys() == GraphChanged()
    refreshed = Keys.opened(found)
    assert isinstance(refreshed, Keys)
    assert refreshed.session.collection.includes(test)


def test_revision_records_the_declarations_of_its_source(
    tmp_path: Path,
) -> None:
    sources = FrozenOrderedDict((*FILES.items(), (PYPROJECT, MANDATORY)))
    for path, source in sources.items():
        write_file(tmp_path, path, source)
    checkout = FakeWorktree(tmp_path, sources)
    application = _librarian(checkout)
    with application.verification() as current:
        checkout.after_digests = partial(
            checkout.write, PYPROJECT, OPTIONAL.encode()
        )
        snapshot = current.snapshot(None)
    assert isinstance(snapshot, Snapshot)
    opened = Keys(
        session=snapshot,
        synced=current.synced,
        application=application,
    )
    with History.sqlite(tmp_path / "history.db") as history:
        recorded = opened.record_revision(
            history,
            root=tmp_path,
            advance=Advance(branch="main", expected=None),
            info=RevisionInfo(author="Ada", message="first"),
            context="python",
        )
        view = history.view(recorded, context="python")
    assert view is not None
    assert view.session.declarations.always == FrozenOrderedSet((TEST_AMOUNT,))


def test_free_symbol_is_auto_claimed() -> None:
    worktree, found = _billing()
    assert _edit(worktree, found, "a", P, (SRC, BODY_EDIT)).allowed
    assert [
        (held.agent, [edit.aspect for edit in held.terms.edits])
        for held in found.who_owns(TOTAL)
    ] == [("a", [Aspect.BODY])]


def test_the_hook_and_a_claim_record_the_same_signature_reads() -> None:
    worktree, found = _billing()
    before = CALLER.encode()
    after = before.replace(b"return t(", b"return 2 * t(")
    assert _edit(worktree, found, "a", "caller.py", (before, after)).allowed
    (held,) = found.held(AGENT_A)
    assert found.release(AGENT_A) == 1
    (claimed,) = _claim(found, "a", Aspect.BODY, REPORT).granted
    assert held.fingerprint == claimed.fingerprint
    decision = _edit(worktree, found, "b", P, (SRC, SIG_EDIT))
    assert not decision.allowed
    assert "you change its signature, which a reads" in decision.message


def test_who_owns_a_file_finds_holds_on_its_symbols() -> None:
    _, found = _billing()
    assert _claim(found, "a", Aspect.BODY, AMOUNT).ok
    assert [held.agent for held in found.who_owns(repo_path(P))] == ["a"]
    assert not found.who_owns(repo_path("caller.py"))


def test_a_claim_refuses_an_index_that_still_predates_the_edit() -> None:
    worktree = FakeWorktree(ROOT, FILES)
    stored = _billing_contents()
    old = replace(stored, meta=replace(stored.meta, commands=INDEX))
    index = FakeIndex(
        stored=old, failed=FailedBuild(commit="0", commands=INDEX)
    )
    found = _librarian(worktree, index, INDEX)
    worktree.write(P, BODY_EDIT)
    result = _claim(found, "a", Aspect.SIGNATURE, TOTAL)
    assert result.error == "the index is behind the checkout at billing.py"
    assert not result.granted
    assert not found.held(AGENT_A)


def test_an_unavailable_index_cannot_grant_a_claim() -> None:
    index = FakeIndex(
        stored=NO_CONTENTS,
        presence=IndexPresence.MISSING,
        failed=FailedBuild(commit="0", commands=INDEX),
    )
    found = _librarian(FakeWorktree(ROOT, FILES), index, INDEX)
    result = _claim(found, "a", Aspect.BODY, TOTAL)
    assert (
        result.error == "the pinned indexers did not index this checkout: index"
    )
    assert not found.held(AGENT_A)


def test_an_edit_the_writer_holds_claims_nothing_more() -> None:
    worktree, found = _billing()
    assert _claim(found, "a", Aspect.SIGNATURE, TOTAL).ok
    _staged(worktree, BODY_EDIT)
    assert found.gate(Named(name=AGENT_A), notify=Notification.SKIP).allowed
    assert len(found.held(AGENT_A)) == 1


def test_held_symbol_blocks_other_agent() -> None:
    worktree, found = _billing()
    assert _edit(worktree, found, "a", P, (SRC, BODY_EDIT)).allowed
    decision = _edit(worktree, found, "b", P, (SRC, BODY_EDIT))
    assert not decision.allowed
    assert "billing.py::total: you write its body, a writes its body" in (
        decision.message
    )


def test_a_held_file_blocks_another_agents_edit_of_its_function() -> None:
    worktree, found = _billing()
    assert _claim(found, "a", Aspect.BODY, MODULE).ok
    decision = _edit(worktree, found, "b", P, (SRC, BODY_EDIT))
    assert not decision.allowed
    assert "billing.py::total: you write its body, a writes its body" in (
        decision.message
    )


def test_parallel_adds_do_not_conflict() -> None:
    worktree, found = _billing()
    add_a = BILLING + "\n\ndef refund(x):\n    return -x\n"
    add_b = BILLING + "\n\ndef credit(x):\n    return x\n"
    assert _edit(worktree, found, "a", P, (SRC, add_a.encode())).allowed
    assert _edit(worktree, found, "b", P, (SRC, add_b.encode())).allowed


def test_same_new_name_conflicts() -> None:
    worktree, found = _billing()
    add = (BILLING + "\n\ndef refund(x):\n    return -x\n").encode()
    assert _edit(worktree, found, "a", P, (SRC, add)).allowed
    assert not _edit(worktree, found, "b", P, (SRC, add)).allowed


def test_a_commit_notifies_holds_whose_reads_drifted() -> None:
    worktree, found = _billing()
    assert _read(found, "b", MODULE, aspect=Aspect.BODY).ok
    _staged(worktree, BODY_EDIT)
    assert found.gate(Named(name=AGENT_A), notify=Notification.SEND).allowed
    (notice,) = found.notices(AGENT_B)
    assert notice.message.startswith(
        f"a changed the body of {TOTAL}. Your hold "
    )
    assert not found.notices(AGENT_B)


def test_head_moving_notifies_holds_whose_reads_drifted() -> None:
    worktree, found = _billing()
    assert _claim(found, "b", Aspect.BODY, AMOUNT).ok
    assert not found.notices(AGENT_B)
    _staged(worktree, SIG_EDIT)
    worktree.commit()
    head = worktree.head_commit()
    (notice,) = found.notices(AGENT_B)
    assert notice.message.startswith(f"HEAD moved to {head}. Your hold ")
    assert not found.notices(AGENT_B)


def _notified_after(change: bytes, *, read: Aspect) -> bool:
    worktree, found = _billing()
    assert _read(found, "b", TOTAL, aspect=read).ok
    _staged(worktree, change)
    worktree.commit()
    return bool(found.notices(AGENT_B))


def test_a_signature_read_is_notified_by_a_signature_change_only() -> None:
    assert not _notified_after(BODY_EDIT, read=Aspect.SIGNATURE)
    assert _notified_after(SIG_EDIT, read=Aspect.SIGNATURE)


def test_a_body_read_is_notified_by_a_body_change() -> None:
    assert _notified_after(BODY_EDIT, read=Aspect.BODY)


def test_gate_checks_staged_changes() -> None:
    worktree, found = _billing()
    _staged(worktree, SIG_EDIT)
    assert _read(found, "reader", TOTAL).ok
    decision = found.gate(Named(name=AGENT_A), notify=Notification.SEND)
    assert not decision.allowed
    assert "you change its signature, which reader reads" in decision.message


def test_a_passed_commit_leaves_no_hold_on_what_it_changed() -> None:
    worktree, found = _billing()
    _staged(worktree, BODY_EDIT)
    assert found.gate(Named(name=AGENT_B), notify=Notification.SEND).allowed
    assert not found.who_owns(TOTAL)
    assert _edit(worktree, found, "a", P, (SRC, BODY_EDIT)).allowed


def test_gate_admits_a_commit_over_the_hold_cap() -> None:
    worktree, found = _billing()
    functions = (f"def f{n}():\n    return {n}\n\n" for n in range(210))
    worktree.write("many.py", "".join(functions).encode())
    worktree.stage()
    assert found.gate(Named(name=AGENT_A), notify=Notification.SKIP).allowed


def test_renew_leaves_the_write_hooks_holds_to_expire() -> None:
    worktree, found = _billing()
    assert _edit(worktree, found, "a", P, (SRC, BODY_EDIT)).allowed
    assert _claim(found, "a", Aspect.BODY, VAT).ok
    assert found.renew(AGENT_A) == 1


def test_gate_without_notify_posts_nothing() -> None:
    worktree, found = _billing()
    assert _read(found, "b", MODULE).ok
    _staged(worktree, SIG_EDIT)
    assert found.gate(Named(name=AGENT_A), notify=Notification.SKIP).allowed
    assert not found.notices(AGENT_B)


def test_bodies_of_a_caller_and_its_callee_do_not_conflict() -> None:
    _, found = _billing()
    assert _claim(found, "a", Aspect.BODY, REPORT).ok
    assert _claim(found, "b", Aspect.BODY, TOTAL).ok


def test_two_body_writes_conflict() -> None:
    _, found = _billing()
    assert _claim(found, "a", Aspect.BODY, TOTAL).ok
    assert _conflicts(_claim(found, "b", Aspect.BODY, TOTAL)) == FrozenList((
        f"{TOTAL}: you write its body, a writes its body",
    ))


def test_members_clash_with_a_signature_but_not_a_body() -> None:
    _, found = _billing()
    assert _claim(found, "a", Aspect.BODY, INVOICE).ok
    assert _claim(found, "b", Aspect.MEMBERS, INVOICE).ok
    assert _conflicts(_claim(found, "c", Aspect.SIGNATURE, INVOICE)) == (
        FrozenList((
            f"{INVOICE}: you write its signature, a writes its body",
            f"{INVOICE}: you write its signature, b writes its members",
        ))
    )


def test_a_signature_change_conflicts_with_a_hold_that_uses_it() -> None:
    _, found = _billing()
    assert _claim(found, "a", Aspect.BODY, REPORT).ok
    assert _conflicts(_claim(found, "b", Aspect.SIGNATURE, TOTAL)) == (
        FrozenList((f"{TOTAL}: you change its signature, which a reads",))
    )
    assert _claim(found, "c", Aspect.BODY, AMOUNT).ok
    assert _conflicts(_claim(found, "d", Aspect.BODY, REPORT)) == FrozenList((
        f"{REPORT}: you write its body, a writes its body",
    ))


def test_widened_reads_conflict_with_signature_writes() -> None:
    _, found = _billing()
    assert _read(found, "a", VAT).ok
    assert _conflicts(_claim(found, "b", Aspect.SIGNATURE, VAT)) == (
        FrozenList((f"{VAT}: you change its signature, which a reads",))
    )
    assert _claim(found, "b", Aspect.SIGNATURE, TOTAL).ok
    assert _conflicts(_claim(found, "a", Aspect.BODY, VAT, AMOUNT)) == (
        FrozenList((f"{TOTAL}: b changes its signature, which you read",))
    )


def test_an_aspect_the_kind_lacks_is_refused() -> None:
    _, found = _billing()
    assert _claim(found, "a", Aspect.MEMBERS, TOTAL).error == (
        f"{TOTAL} is a function and has no members to write"
    )
    assert _claim(found, "a", Aspect.SIGNATURE, TOPLEVEL).error == (
        f"{TOPLEVEL} is a toplevel and has no signature to write"
    )
    assert not found.held(AGENT_A)


def test_unknown_symbols_are_refused() -> None:
    missing = symbol("billing.py::missing")
    _, found = _billing()
    assert str(found.resolve(FrozenList((missing,)))) == (
        f"{missing} is not a symbol; to add it, claim the members of its scope"
    )


def test_edge_kinds_filter_the_graph() -> None:
    _, found = _billing()
    assert [
        (edge.src, edge.dst, edge.kind)
        for edge in found.dependencies(REPORT, kinds=[EdgeKind.CALL])
    ] == [(REPORT, TOTAL, EdgeKind.CALL)]
    assert found.dependents(TOTAL)
    assert not found.dependents(TOTAL, kinds=FrozenList((EdgeKind.TYPE,)))


def test_impact_honours_depth() -> None:
    _, found = _billing()
    impact = found.impact(FrozenList((TOTAL,)), depth=1)
    assert impact.reach == FrozenOrderedDict(((AMOUNT, 1), (REPORT, 1)))
    assert not impact.tests


def test_a_diff_lists_the_changed_symbols() -> None:
    worktree, found = _billing()
    worktree.write(P, BODY_EDIT)
    assert [change_line(change) for change in found.diff(P)] == [
        f"body      {TOTAL}"
    ]


def test_the_map_marks_committed_changes_and_their_tests() -> None:
    worktree, found = _billing()
    base = worktree.head_commit()
    assert base is not None
    _staged(worktree, SIG_EDIT)
    worktree.commit()
    codemap = found.codemap(base)
    assert isinstance(codemap, CodeMap)
    assert not codemap.unmapped
    assert (
        FrozenList(
            (change.symbol_id, type(change)) for change in codemap.changes
        ),
        codemap.impact.candidates,
        AMOUNT in codemap.impact.reach,
        FrozenOrderedSet(target.id for target in codemap.symbols)
        >= FrozenOrderedSet((TOTAL, REPORT)),
    ) == (
        FrozenList(((TOTAL, SignatureChanged),)),
        FrozenList((TEST_AMOUNT,)),
        True,
        True,
    )


def test_the_map_reports_a_data_change_even_when_no_symbol_changed() -> None:
    worktree, found = _billing()
    base = worktree.head_commit()
    assert base is not None
    worktree.write("rates.json", b'{"vat": 1.5}')
    worktree.stage()
    worktree.commit()
    worktree.write("uncommitted.toml", b"")
    codemap = found.codemap(base)
    assert isinstance(codemap, CodeMap)
    assert codemap.unmapped == ("rates.json",)
    assert not codemap.changes
    assert not codemap.impact.tests


def test_the_map_without_a_base_has_no_changes() -> None:
    _, found = _billing()
    codemap = found.codemap()
    assert isinstance(codemap, CodeMap)
    assert (codemap.base, codemap.changes, codemap.impact.reach) == (
        None,
        FrozenList(),
        FrozenOrderedDict(),
    )


def test_opening_a_map_with_no_index_keeps_the_symbols_without_running_a_build() -> (
    None
):
    index = FakeIndex(stored=NO_CONTENTS, presence=IndexPresence.MISSING)
    found = _librarian(FakeWorktree(ROOT, FILES), index, INDEX)
    codemap = found.codemap()
    assert isinstance(codemap, CodeMap)
    assert TOTAL in FrozenOrderedSet(symbol.id for symbol in codemap.symbols)
    assert not index.log.calls


def test_reading_a_stale_graph_rebuilds_the_index_in_the_background() -> None:
    index = FakeIndex(
        stored=_billing_contents(), presence=IndexPresence.MISSING
    )
    found = _librarian(FakeWorktree(ROOT, FILES), index, INDEX)
    _ = found.impact(())
    assert index.log.calls == FrozenList((call("rebuild", ROOT),))


def test_reading_the_graph_waits_on_a_failed_build_until_its_sources_change() -> (
    None
):
    failed = FailedBuild(commit="0", commands=FrozenList(("index",)))
    index = FakeIndex(
        stored=_billing_contents(),
        presence=IndexPresence.MISSING,
        failed=failed,
    )
    worktree = FakeWorktree(ROOT, FILES)
    found = _librarian(worktree, index, INDEX)
    _ = found.impact(())
    assert index.log.calls == FrozenList()
    worktree.write(P, f"{BILLING}\nLATE = 1\n".encode())
    worktree.stage()
    worktree.commit()
    _ = found.impact(())
    assert index.log.calls == FrozenList((call("rebuild", ROOT),))


def test_an_index_build_runs_in_the_tracked_tree_on_the_sources_at_head() -> (
    None
):
    index = FakeIndex(stored=NO_CONTENTS, presence=IndexPresence.MISSING)
    worktree = FakeWorktree(
        ROOT, FrozenOrderedDict((*FILES.items(), ("README.md", "# billing\n")))
    )
    _ = _librarian(worktree, index, INDEX).build_index()
    sources = BuildSources(
        commit="0",
        sources=FrozenOrderedDict(
            (path, text.encode()) for path, text in FILES.items()
        ),
    )
    assert index.log.calls == FrozenList((
        call("build", Path(TREE_ROOT), sources),
    ))


def test_an_untracked_manifest_or_lock_cannot_switch_the_index_plan() -> None:
    worktree = FakeWorktree(ROOT, FILES)
    detected = replace(_librarian(worktree), indexers=Detect())
    before = detected.build_index()
    worktree.write(PYPROJECT, b'[project]\nname = "ignored"\n')
    worktree.write("uv.lock", b"version = 1\n")
    assert detected.build_index() == before
    worktree.stage()
    assert detected.build_index().project == "ignored"
    assert detected.build_index().commands != before.commands


def test_the_index_uses_the_active_pytest_paths_in_declaration_order() -> None:
    worktree = FakeWorktree(
        ROOT,
        FrozenOrderedDict((
            *FILES.items(),
            ("lib one/app.py", ""),
            ("lib2/other.py", ""),
            (PYPROJECT, '[tool.pytest]\npythonpath = ["lib2", "lib one"]\n'),
        )),
    )
    librarian = replace(_librarian(worktree), indexers=Detect())
    declared = FrozenList((repo_path("lib2"), repo_path("lib one")))
    assert librarian.build_index().python_roots == declared
    worktree.write("pytest.ini", b'[pytest]\npythonpath = "lib one" ./lib2/\n')
    assert librarian.build_index().python_roots == declared
    worktree.stage()
    assert librarian.build_index().python_roots == FrozenList(
        reversed(declared)
    )


def test_the_index_names_the_project_from_its_pyproject() -> None:
    named = FakeWorktree(
        ROOT,
        FrozenOrderedDict((
            *FILES.items(),
            ("pyproject.toml", '[project]\nname = "billing"\n'),
        )),
    )
    assert _librarian(named, commands=INDEX).build_index().project == (
        "billing"
    )
    unnamed = FakeWorktree(ROOT, FILES)
    assert _librarian(unnamed, commands=INDEX).build_index().project == (
        "project"
    )


def test_an_index_build_leaves_a_current_index_alone() -> None:
    current = index_meta(
        "0",
        commands=FrozenList(("index",)),
        sources=FrozenOrderedDict(
            (path, text.encode()) for path, text in FILES.items()
        ),
    )
    index = FakeIndex(stored=IndexContents(edges=FrozenList(), meta=current))
    _ = _librarian(FakeWorktree(ROOT, FILES), index, INDEX).build_index()
    assert index.log.calls == FrozenList()


def test_an_index_build_rebuilds_an_index_behind_an_uncommitted_edit() -> None:
    current = index_meta(
        "0",
        commands=FrozenList(("index",)),
        sources=FrozenOrderedDict(
            (path, text.encode()) for path, text in FILES.items()
        ),
    )
    index = FakeIndex(stored=IndexContents(edges=FrozenList(), meta=current))
    worktree = FakeWorktree(ROOT, FILES)
    worktree.write(P, b"RATE = 2\n")
    _ = _librarian(worktree, index, INDEX).build_index()
    assert FrozenList(call.method for call in index.log.calls) == ("build",)


def test_keying_refuses_a_rust_index_built_with_another_analyzer() -> None:
    commands = FrozenList((RUST_SCIP,))
    built: IndexMeta = IndexMeta(
        commit="0",
        files=FrozenList(),
        commands=commands,
        indexers=FrozenList((replace(RUST_ANALYZER, version="other"),)),
    )
    index = FakeIndex(
        stored=replace(NO_CONTENTS, meta=built),
        failed=FailedBuild(commit="0", commands=commands),
    )
    found = _librarian(FakeWorktree(ROOT, FrozenOrderedDict()), index, commands)
    assert found.keys() == IndexerMissing(commands=commands)


def test_reading_the_graph_rebuilds_an_index_built_by_other_indexers() -> None:
    built: IndexMeta = IndexMeta(
        commit=None, files=FrozenList(), commands=FrozenList(("other",))
    )
    index = FakeIndex(stored=IndexContents(edges=FrozenList(), meta=built))
    found = _librarian(FakeWorktree(ROOT, FILES), index, ("mine",))
    _ = found.impact(())
    assert index.log.calls == FrozenList((call("rebuild", ROOT),))


def test_rust_holds_across_agents() -> None:
    worktree = FakeWorktree(ROOT, FrozenOrderedDict((("lib.rs", RS),)))
    found = _librarian(worktree, FakeIndex(stored=NO_CONTENTS))
    body = RS.replace("total(&self.items)", "total(&self.items) * 1.0").encode()
    field = RS.replace(
        "    items: Vec<Item>,\n", "    items: Vec<Item>,\n    paid: bool,\n"
    ).encode()
    assert _edit(worktree, found, "a", "lib.rs", (RS.encode(), body)).allowed
    assert _edit(worktree, found, "b", "lib.rs", (RS.encode(), field)).allowed
    assert not _edit(
        worktree, found, "b", "lib.rs", (RS.encode(), body)
    ).allowed


def _codes(path: str, *codes: tuple[str, int]) -> OrderedSequence[FakeCode]:
    return FrozenList(
        FakeCode(
            co_filename=str(ROOT / path), co_name=name, co_firstlineno=line
        )
        for name, line in codes
    )


def _calc() -> tuple[FakeWorktree, Librarian]:
    worktree = FakeWorktree(
        ROOT,
        FrozenOrderedDict((
            ("calc.py", CALC),
            ("test_calc.py", TEST_CALC),
            ("data.json", "{}"),
            ("__pycache__/calc.cpython-315.pyc", ""),
        )),
    )
    return worktree, _librarian(worktree, FakeIndex(stored=NO_CONTENTS))


class ModuleRunState(Enum):
    INCLUDED = "included"
    OMITTED = "omitted"


def _runs(
    codes: Iterable[FakeCode],
    *,
    test: str,
    opened: Iterable[Path] = (),
    module: ModuleRunState = ModuleRunState.INCLUDED,
) -> SessionRuns:
    path = ROOT / "test_calc.py"
    imported = _codes("test_calc.py", (MODULE_CODE, 1))
    return SessionRuns(
        modules=FrozenList(
            (
                ModuleRun(
                    path=path,
                    codes=FrozenList(imported),
                    opened=FrozenOrderedSet(),
                ),
            )
            if module is ModuleRunState.INCLUDED
            else ()
        ),
        cases=FrozenList((
            CaseRun(
                path=path,
                test=test,
                case=None,
                codes=FrozenList(codes),
                opened=FrozenOrderedSet(opened),
            ),
        )),
    )


def _recorded(
    found: Librarian,
    codes: Iterable[FakeCode],
    *,
    test: str,
    opened: Iterable[Path] = (),
) -> CaseRecording:
    ran = recorded(found, runs=_runs(codes, test=test, opened=opened))
    assert ran.unrecorded == FrozenList()
    found.graph.record("run", recordings=ran.recordings)
    (recording,) = found.graph.shared_of("run")
    assert recording.module.symbols == FrozenOrderedSet(
        symbols("test_calc.py::<toplevel>")
    )
    (case,) = (
        each
        for each in recording.cases
        if each.test == symbol(f"{TEST_FILE}::{test}")
    )
    return case


def test_a_run_reports_each_test_it_could_not_record() -> None:
    _, found = _calc()
    ran = _codes("test_calc.py", ("test_double", 4))
    missing = recorded(found, runs=_runs(ran, test="test_missing"))
    unparsable = recorded(found, runs=_runs(ran, test="a..b"))
    unimported = recorded(
        found,
        runs=_runs(ran, test="test_double", module=ModuleRunState.OMITTED),
    )
    assert missing.unrecorded == FrozenList((
        UnknownTest(test=symbol(f"{TEST_FILE}::test_missing")),
    ))
    assert unparsable.unrecorded == FrozenList((
        UnparsableTest(path=TEST_FILE, test="a..b"),
    ))
    assert unimported == RunRecordings(
        recordings=FrozenList(),
        unrecorded=FrozenList((UnknownModule(path=TEST_FILE),)),
    )


def _body(source: str, test: str) -> Digest:
    found = extract(TEST_FILE, source=source.encode())
    return body_of(entry(found, symbol(f"{TEST_FILE}::{test}")))


def test_a_run_records_what_each_test_function_ran_and_opened() -> None:
    worktree, found = _calc()
    ran = (
        *_codes("calc.py", (MODULE_CODE, 1), ("double", 4)),
        *_codes("test_calc.py", (MODULE_CODE, 1), ("test_double", 4)),
        FakeCode(
            co_filename="/elsewhere.py", co_name="outside", co_firstlineno=1
        ),
    )
    opened = (
        ROOT / "data.json",
        ROOT / "calc.py",
        ROOT / "__pycache__" / "calc.cpython-315.pyc",
        ROOT / "x",
    )
    first = _recorded(found, ran, test="test_double", opened=opened)
    assert first.symbols == FrozenOrderedSet(
        symbols(
            "calc.py::<toplevel>",
            "calc.py::RATE",
            "calc.py::double",
            "test_calc.py::<toplevel>",
            "test_calc.py::test_double",
        )
    )
    assert first.opened == FrozenOrderedSet((repo_path("data.json"),))
    assert first.body == _body(TEST_CALC, "test_double")
    worktree.write("test_calc.py", UNCALLED.encode())
    worktree.stage()
    worktree.commit()
    rerun = _codes("test_calc.py", (MODULE_CODE, 1), ("test_nothing", 1))
    second = _recorded(found, rerun, test="test_nothing")
    assert second.symbols == FrozenOrderedSet(
        symbols("test_calc.py::<toplevel>", "test_calc.py::test_nothing")
    )
    assert second.body == _body(UNCALLED, "test_nothing")


def test_a_config_edit_claims_only_the_settings_it_changes() -> None:
    worktree, found = _billing()
    config = b'[tool.ruff]\nline-length = 80\n\n[tool.importlinter]\nroot_package = "billing"\n'
    worktree.write(PYPROJECT, config)
    assert _claim(
        found, "a", Aspect.BODY, symbol("pyproject.toml::tool.ruff")
    ).ok
    ruff = config.replace(b"80", b"90")
    linter = config.replace(b'"billing"', b'"other"')
    assert not _edit(worktree, found, "b", PYPROJECT, (config, ruff)).allowed
    assert _edit(worktree, found, "b", PYPROJECT, (config, linter)).allowed


def test_a_duplicate_package_name_still_grants_claims_and_says_so() -> None:
    manifest = '{"name": "@fixture/core"}'
    worktree = FakeWorktree(
        ROOT,
        FrozenOrderedDict((
            ("package.json", '{"workspaces": ["packages/*"]}'),
            ("packages/core/package.json", manifest),
            ("packages/copy/package.json", manifest),
            (P, BILLING),
        )),
    )
    result = _claim(_librarian(worktree), "a", Aspect.BODY, TOTAL)
    assert result.ok
    assert claim_view(result).get("unlinked") == (
        "package @fixture/core is declared by packages/copy/package.json,"
        " packages/core/package.json; holds see no package edges"
    )


SESSION_S: Final = SessionId("s")
LANE_X: Final = Subagent(session=SESSION_S, agent="x")
LANE_Y: Final = Subagent(session=SESSION_S, agent="y")


def _lane(root: Path, *, holds: FakeHolds) -> tuple[FakeWorktree, Librarian]:
    worktree = FakeWorktree(root, FILES)
    return worktree, _librarian(worktree, holds=holds)


def test_two_subagents_of_one_session_conflict_across_worktrees() -> None:
    holds = FakeHolds()
    first, x = _lane(ROOT, holds=holds)
    second, y = _lane(Path("/lane"), holds=holds)
    assert _edit(first, x, LANE_X, P, (SRC, BODY_EDIT)).allowed
    decision = _edit(second, y, LANE_Y, P, (SRC, BODY_EDIT))
    assert not decision.allowed
    assert "s/x writes its body" in decision.message


def test_a_subagents_claim_is_its_own_and_its_edits_pass() -> None:
    worktree, found = _billing()
    assert _claim(found, LANE_X, Aspect.BODY, TOTAL).ok
    assert [(held.agent, held.holder) for held in found.who_owns(TOTAL)] == [
        ("s/x", LANE_X)
    ]
    assert _edit(worktree, found, LANE_X, P, (SRC, BODY_EDIT)).allowed
    assert not _edit(worktree, found, LANE_Y, P, (SRC, BODY_EDIT)).allowed


def test_a_claim_named_by_the_committing_session_admits_its_commit() -> None:
    worktree, found = _billing()
    named = Named(name=AgentName("issue-263"), session=SESSION_S)
    assert _claim(found, named, Aspect.BODY, TOTAL).ok
    _staged(worktree, BODY_EDIT)
    assert found.gate(Session(id=SESSION_S), notify=Notification.SKIP).allowed
    assert not found.gate(
        Session(id=SessionId("t")), notify=Notification.SKIP
    ).allowed


def test_a_sessions_commit_is_blocked_only_by_holds_outside_its_worktree() -> (
    None
):
    holds = FakeHolds()
    first, x = _lane(ROOT, holds=holds)
    _, y = _lane(Path("/lane"), holds=holds)
    assert _read(x, LANE_X, TOTAL).ok
    assert _read(y, LANE_Y, TOTAL).ok
    _staged(first, SIG_EDIT)
    decision = x.gate(Session(id=SESSION_S), notify=Notification.SEND)
    assert not decision.allowed
    assert "which s/y reads" in decision.message
    assert "s/x" not in decision.message
