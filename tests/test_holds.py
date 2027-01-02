from itertools import pairwise
from typing import Final, assert_never

from hypothesis import given, strategies
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.record import amend, to

from librarian.core import declared_reads
from librarian.core.agents import AgentName
from librarian.core.declarations import Declarations
from librarian.core.digests import Digest, FileDigest
from librarian.core.edges import ALL_KINDS, Edge, EdgeKind
from librarian.core.holds import (
    Agent,
    Aspect,
    BothWrite,
    Claim,
    ClaimSubjects,
    Commit,
    Conflict,
    Hold,
    HoldId,
    PositionFact,
    Read,
    ReadFact,
    Stated,
    Write,
    WriteUnderRead,
    Written,
    agent_claim,
    claim_subjects,
    conflicts,
    drifted,
    fingerprint,
    read_digests,
    read_facts,
    read_subjects,
    read_traces,
    touched,
    widened,
    written,
)
from librarian.core.keys import Indexed, Key, Pins, Snapshot
from librarian.core.selection import (
    Closure,
    Exactly,
    Graph,
    One,
    Reached,
    Union,
    Uses,
    all_symbols,
    import_graph,
    select,
)
from librarian.core.symbols import Class, Function, Position, Span, Symbol
from librarian.core.tree import RepoPath, file_tree
from tests.support import PINS, regular, repo_path, symbol, tracked_file
lazy from librarian.core.selection import Selection

PATHS: Final = FrozenList(repo_path(text) for text in ("src/a.py", "src/b.py"))
TREE: Final = file_tree(PATHS)
ALICE: Final = Agent(name=AgentName("alice"))
BOB: Final = Agent(name=AgentName("bob"))
INTENT: Final = Stated(text="edit")


def _symbol(text: str) -> Function:
    return Function(
        id=symbol(text),
        parent=None,
        span=Span(
            start=Position(line=1, column=0), end=Position(line=2, column=0)
        ),
        name_at=Position(line=1, column=4),
        signature=Digest("signature"),
        body=Digest("body"),
    )


RUN: Final = _symbol("src/a.py::run")
HELPER: Final = _symbol("src/b.py::helper")
LEAF: Final = _symbol("src/b.py::leaf")
MODEL: Final = Class(
    id=symbol("src/b.py::Model"),
    parent=None,
    span=Span(start=Position(line=1, column=0), end=Position(line=2, column=0)),
    name_at=Position(line=1, column=6),
    signature=Digest("signature"),
    body=Digest("body"),
)
SYMBOLS: Final = FrozenList((RUN, HELPER, LEAF, MODEL))
EDGES: Final = FrozenList((
    Edge(src=RUN.id, dst=HELPER.id, kind=EdgeKind.CALL, path=RUN.id.path),
    Edge(src=HELPER.id, dst=LEAF.id, kind=EdgeKind.CALL, path=HELPER.id.path),
))
DIGESTS: Final = FrozenOrderedDict[RepoPath, FileDigest](
    (path, regular("content")) for path in PATHS
)


def _graph(symbols: OrderedSequence[Symbol]) -> Graph:
    imports = import_graph(FrozenList(), tree=TREE)
    return Graph.of(imports, symbols=symbols, edges=EDGES)


def _snapshot(
    symbols: OrderedSequence[Symbol] = SYMBOLS,
    digests: OrderedMapping[RepoPath, FileDigest] = DIGESTS,
) -> Snapshot:
    return Snapshot(
        tree=TREE,
        graph=_graph(symbols),
        files=FrozenOrderedDict.of(digests),
        pins=PINS,
    )


SNAPSHOT: Final = _snapshot()
USES_OF_RUN: Final = Uses(
    kinds=ALL_KINDS,
    of=Union(parts=FrozenList((One(symbol=RUN),))),
    within=all_symbols(TREE),
)
GRAPH: Final = SNAPSHOT.graph


def _claim(agent: Agent, target: Symbol, aspect: Aspect) -> Claim:
    return agent_claim(
        agent,
        writes=FrozenList((
            Write(selection=One(symbol=target), aspect=aspect),
        )),
        intent=INTENT,
        tree=TREE,
    )


def _read(selection: Selection) -> Read:
    return Read(selection=selection, aspect=Aspect.SIGNATURE)


def _hold(claim: Claim) -> Hold:
    return Hold(
        id=HoldId(1),
        claim=claim,
        fingerprint=fingerprint(claim, snapshot=SNAPSHOT),
        base=Commit("base"),
    )


def _conflicts(claim: Claim, held: Claim) -> OrderedSequence[Conflict]:
    return conflicts(
        claim,
        subjects=_subjects(claim),
        holds=FrozenOrderedDict(((_hold(held), _subjects(held)),)),
    )


def _subjects(claim: Claim) -> ClaimSubjects:
    return claim_subjects(claim, tree=TREE, graph=GRAPH)


def _changed(target: Symbol, changed: Symbol) -> Snapshot:
    return _snapshot(
        FrozenList(changed if found == target else found for found in SYMBOLS)
    )


def test_an_agent_claim_reads_what_its_writes_use() -> None:
    claim = _claim(ALICE, RUN, Aspect.BODY)
    assert claim.reads == FrozenList((
        Read(selection=USES_OF_RUN, aspect=Aspect.SIGNATURE),
    ))
    assert read_subjects(claim, tree=TREE, graph=GRAPH) == FrozenOrderedSet((
        HELPER.id,
    ))


def test_a_widened_claim_also_reads_the_wider_selection() -> None:
    claim = widened(
        _claim(ALICE, RUN, Aspect.BODY),
        wider=FrozenList((_read(One(symbol=MODEL)),)),
    )
    assert read_subjects(claim, tree=TREE, graph=GRAPH) == FrozenOrderedSet((
        HELPER.id,
        MODEL.id,
    ))


@given(strategies.sampled_from(SYMBOLS), strategies.sampled_from(SYMBOLS))
def test_body_writes_to_different_symbols_never_conflict(
    mine: Symbol,
    theirs: Symbol,
) -> None:
    if mine != theirs:
        assert not _conflicts(
            _claim(BOB, mine, Aspect.BODY), _claim(ALICE, theirs, Aspect.BODY)
        )


@given(strategies.integers(min_value=1, max_value=40))
def test_one_resolution_of_a_claim_is_checked_against_every_live_hold(
    count: int,
) -> None:
    claim = _claim(BOB, HELPER, Aspect.BODY)
    holds = FrozenList(
        _hold(
            _claim(Agent(name=AgentName(f"agent{index}")), HELPER, Aspect.BODY)
        )
        for index in range(count)
    )
    assert conflicts(
        claim,
        subjects=_subjects(claim),
        holds=FrozenOrderedDict(
            (hold, _subjects(hold.claim)) for hold in holds
        ),
    ) == FrozenList(
        BothWrite(
            hold=hold, subject=HELPER.id, wanted=Aspect.BODY, held=Aspect.BODY
        )
        for hold in holds
    )


def test_a_body_write_to_a_called_function_does_not_conflict() -> None:
    assert not _conflicts(
        _claim(BOB, HELPER, Aspect.BODY), _claim(ALICE, RUN, Aspect.BODY)
    )


CLASHING: Final = FrozenOrderedSet(
    FrozenOrderedSet(aspects)
    for aspects in (
        (Aspect.BODY,),
        (Aspect.SIGNATURE,),
        (Aspect.BODY, Aspect.SIGNATURE),
        (Aspect.SIGNATURE, Aspect.MEMBERS),
        (Aspect.PRESENCE, Aspect.MEMBERS),
    )
)


@given(strategies.sampled_from(Aspect), strategies.sampled_from(Aspect))
def test_writes_to_one_symbol_conflict_when_their_aspects_clash(
    mine: Aspect,
    theirs: Aspect,
) -> None:
    held = _claim(ALICE, MODEL, theirs)
    clash = FrozenOrderedSet((mine, theirs)) in CLASHING
    expected = FrozenList((
        BothWrite(hold=_hold(held), subject=MODEL.id, wanted=mine, held=theirs),
    ))
    assert _conflicts(_claim(BOB, MODEL, mine), held) == (
        expected if clash else FrozenList()
    )


def test_writes_to_a_symbol_not_yet_in_the_graph_conflict() -> None:
    new = _symbol("src/a.py::added")
    assert _conflicts(
        _claim(BOB, new, Aspect.SIGNATURE), _claim(ALICE, new, Aspect.SIGNATURE)
    ) == FrozenList((
        BothWrite(
            hold=_hold(_claim(ALICE, new, Aspect.SIGNATURE)),
            subject=new.id,
            wanted=Aspect.SIGNATURE,
            held=Aspect.SIGNATURE,
        ),
    ))


def test_a_write_to_a_file_writes_its_module() -> None:
    module = Write(
        selection=Exactly(file=tracked_file(TREE, "src/a.py")),
        aspect=Aspect.MEMBERS,
    )
    claim = agent_claim(
        ALICE, writes=FrozenList((module,)), intent=INTENT, tree=TREE
    )
    assert written(claim, tree=TREE, graph=GRAPH) == FrozenOrderedSet((
        Written(subject=symbol("src/a.py::"), aspect=Aspect.MEMBERS),
    ))


def test_members_conflict_with_signature() -> None:
    assert _conflicts(
        _claim(BOB, MODEL, Aspect.MEMBERS),
        _claim(ALICE, MODEL, Aspect.SIGNATURE),
    )
    assert not _conflicts(
        _claim(BOB, MODEL, Aspect.MEMBERS), _claim(ALICE, MODEL, Aspect.BODY)
    )


def test_a_signature_write_conflicts_with_a_hold_that_reads_the_symbol() -> (
    None
):
    held = _claim(ALICE, RUN, Aspect.BODY)
    assert _conflicts(_claim(BOB, HELPER, Aspect.SIGNATURE), held) == (
        FrozenList((
            WriteUnderRead(hold=_hold(held), subject=HELPER.id, writer=BOB),
        ))
    )


def test_a_signature_write_two_steps_down_does_not_conflict() -> None:
    assert not _conflicts(
        _claim(BOB, LEAF, Aspect.SIGNATURE), _claim(ALICE, RUN, Aspect.BODY)
    )


def test_reads_widened_to_the_closure_conflict_two_steps_down() -> None:
    held = widened(
        _claim(ALICE, RUN, Aspect.BODY),
        wider=FrozenList((_read(Closure(step=USES_OF_RUN)),)),
    )
    assert _conflicts(_claim(BOB, LEAF, Aspect.SIGNATURE), held) == FrozenList((
        WriteUnderRead(hold=_hold(held), subject=LEAF.id, writer=BOB),
    ))


def test_a_held_signature_write_conflicts_with_a_claim_that_reads_it() -> None:
    held = _claim(ALICE, HELPER, Aspect.SIGNATURE)
    assert _conflicts(_claim(BOB, RUN, Aspect.BODY), held) == FrozenList((
        WriteUnderRead(hold=_hold(held), subject=HELPER.id, writer=ALICE),
    ))


def test_a_signature_write_outside_the_reads_does_not_conflict() -> None:
    assert not _conflicts(
        _claim(BOB, MODEL, Aspect.SIGNATURE), _claim(ALICE, RUN, Aspect.BODY)
    )


def test_a_holder_does_not_conflict_with_its_own_holds() -> None:
    assert not _conflicts(
        _claim(ALICE, HELPER, Aspect.SIGNATURE), _claim(ALICE, RUN, Aspect.BODY)
    )


@given(strategies.text(min_size=1))
def test_a_hold_drifts_when_a_read_symbol_changes_signature(
    digest: str,
) -> None:
    changed = amend(
        HELPER, to(Function, signature=Digest(f"{HELPER.signature}{digest}"))
    )
    hold = _hold(_claim(ALICE, RUN, Aspect.BODY))
    assert drifted(hold, snapshot=_changed(HELPER, changed))


@given(strategies.text(min_size=1))
def test_a_hold_does_not_drift_when_a_signature_two_steps_down_changes(
    digest: str,
) -> None:
    changed = amend(
        LEAF, to(Function, signature=Digest(f"{LEAF.signature}{digest}"))
    )
    hold = _hold(_claim(ALICE, RUN, Aspect.BODY))
    assert not drifted(hold, snapshot=_changed(LEAF, changed))


@given(strategies.sampled_from(SYMBOLS), strategies.text(min_size=1))
def test_a_hold_does_not_drift_when_only_a_body_changes(
    target: Function | Class,
    digest: str,
) -> None:
    body = Digest(f"{target.body}{digest}")
    match target:
        case Function():
            changed = amend(target, to(Function, body=body))
        case Class():
            changed = amend(target, to(Class, body=body))
        case _:
            assert_never(target)
    input_widened = widened(
        _claim(ALICE, RUN, Aspect.BODY),
        wider=FrozenList((_read(One(symbol=target)),)),
    )
    hold = _hold(input_widened)
    assert not drifted(hold, snapshot=_changed(target, changed))


def test_a_hold_drifts_when_a_read_file_changes() -> None:
    file = tracked_file(TREE, "src/b.py")
    input_widened = widened(
        _claim(ALICE, RUN, Aspect.BODY),
        wider=FrozenList((_read(Exactly(file=file)),)),
    )
    hold = _hold(input_widened)
    edited = FrozenOrderedDict[RepoPath, FileDigest]((
        *DIGESTS.items(),
        (file.path, regular("edited")),
    ))
    assert not drifted(hold, snapshot=SNAPSHOT)
    assert drifted(hold, snapshot=_snapshot(digests=edited))


def test_a_hold_does_not_drift_when_an_unread_symbol_changes_signature() -> (
    None
):
    changed = amend(MODEL, to(Class, signature=Digest("changed")))
    hold = _hold(_claim(ALICE, RUN, Aspect.BODY))
    assert not drifted(hold, snapshot=_changed(MODEL, changed))


def _keyed(aspect: Aspect, target: Symbol, snapshot: Snapshot) -> Key:
    claim = Claim(
        holder=ALICE,
        writes=FrozenList(),
        reads=FrozenList((Read(selection=One(symbol=target), aspect=aspect),)),
        intent=INTENT,
    )
    return fingerprint(claim, snapshot=snapshot)


def test_a_body_change_changes_a_body_read_and_not_a_signature_read() -> None:
    changed = _changed(
        HELPER, amend(HELPER, to(Function, body=Digest("edited")))
    )
    assert _keyed(Aspect.BODY, HELPER, changed) != _keyed(
        Aspect.BODY, HELPER, SNAPSHOT
    )
    assert _keyed(Aspect.SIGNATURE, HELPER, changed) == _keyed(
        Aspect.SIGNATURE, HELPER, SNAPSHOT
    )


def test_a_presence_read_of_a_symbol_ignores_its_signature_and_body() -> None:
    changed = _changed(
        HELPER,
        amend(
            HELPER,
            to(Function, signature=Digest("edited"), body=Digest("edited")),
        ),
    )
    assert _keyed(Aspect.PRESENCE, HELPER, changed) == _keyed(
        Aspect.PRESENCE, HELPER, SNAPSHOT
    )


def test_adding_a_method_changes_a_members_read() -> None:
    method = amend(
        _symbol("src/b.py::Model.save"), to(Function, parent=MODEL.id)
    )
    added = _snapshot(FrozenList((*SYMBOLS, method)))
    assert _keyed(Aspect.MEMBERS, MODEL, added) != _keyed(
        Aspect.MEMBERS, MODEL, SNAPSHOT
    )


def test_an_index_arriving_does_not_drift_an_agents_hold() -> None:
    hold = _hold(_claim(ALICE, RUN, Aspect.BODY))
    indexed = amend(PINS, to(Pins, index=Indexed(commands=FrozenList())))
    assert not drifted(
        hold, snapshot=amend(SNAPSHOT, to(Snapshot, pins=indexed))
    )


def test_a_write_touches_the_reads_whose_aspect_it_changes() -> None:
    claim = widened(
        _claim(ALICE, RUN, Aspect.BODY),
        wider=FrozenList((
            Read(
                selection=Exactly(file=tracked_file(TREE, "src/a.py")),
                aspect=Aspect.BODY,
            ),
        )),
    )
    run, helper, leaf = (
        Written(subject=each.id, aspect=Aspect.BODY)
        for each in (RUN, HELPER, LEAF)
    )
    writes = FrozenOrderedSet((run, helper, leaf))
    assert touched(claim, writes=writes, tree=TREE, graph=GRAPH) == (
        FrozenOrderedSet((run,))
    )
    reshaped = Written(subject=HELPER.id, aspect=Aspect.SIGNATURE)
    assert touched(
        claim, writes=FrozenOrderedSet((reshaped,)), tree=TREE, graph=GRAPH
    ) == FrozenOrderedSet((reshaped,))


def _closure_of(start: Function) -> Read:
    return Read(selection=Reached(of=One(symbol=start)), aspect=Aspect.BODY)


def test_overlapping_walks_preserve_each_callers_position_evidence() -> None:
    snapshot = amend(
        SNAPSHOT, to(Snapshot, position_readers=FrozenOrderedSet((HELPER.id,)))
    )
    whole = _closure_of(RUN)
    tail = _closure_of(HELPER)
    leaf = _closure_of(LEAF)
    evidence = read_facts((whole, tail, leaf), snapshot=snapshot)
    assert evidence == FrozenOrderedDict(
        pair
        for read in (leaf, tail, whole)
        for pair in read_facts((read,), snapshot=snapshot).items()
    )
    found_tail = evidence.get(tail, FrozenOrderedDict())
    assert FrozenOrderedSet(found_tail) == FrozenOrderedSet((
        ReadFact(target=HELPER.id, aspect=Aspect.BODY),
        ReadFact(target=LEAF.id, aspect=Aspect.BODY),
        PositionFact(symbol=HELPER.id),
    ))
    assert PositionFact(symbol=RUN.id) in evidence.get(
        whole, FrozenOrderedDict()
    )


CHAIN_LENGTH: Final = 1100


def _chain() -> FrozenList[Function]:
    return FrozenList((
        RUN,
        *(_symbol(f"src/a.py::f{index}") for index in range(CHAIN_LENGTH)),
        LEAF,
    ))


def test_a_deep_chain_can_be_explained_as_far_as_it_can_be_keyed() -> None:
    functions = _chain()
    edges = FrozenList(
        Edge(
            src=caller.id,
            dst=callee.id,
            kind=EdgeKind.CALL,
            path=caller.id.path,
        )
        for caller, callee in pairwise(functions)
    )
    graph = Graph.of(symbols=functions, edges=edges)
    snapshot = amend(SNAPSHOT, to(Snapshot, graph=graph))
    read = _closure_of(RUN)
    [facts] = read_facts((read,), snapshot=snapshot).values()
    assert len(facts) == len(functions)
    assert ReadFact(target=LEAF.id, aspect=Aspect.BODY) in facts
    assert read in read_digests((read,), snapshot=snapshot)
    assert LEAF in select(read.selection, tree=TREE, graph=graph)


def test_deep_declared_reads_reach_the_same_endpoints_in_both_directions() -> (
    None
):
    functions = _chain()
    declarations = amend(
        SNAPSHOT.declarations,
        to(
            Declarations,
            reads=FrozenOrderedDict(
                (caller.id, FrozenOrderedSet((callee.id,)))
                for caller, callee in pairwise(functions)
            ),
        ),
    )
    graph = Graph.of(symbols=functions, edges=FrozenList())
    snapshot = amend(
        SNAPSHOT, to(Snapshot, graph=graph, declarations=declarations)
    )
    reach = declared_reads.Reach(snapshot)
    inputs = declared_reads.test_reads(
        FrozenList((One(symbol=RUN),)), reach=reach
    )
    [evidence] = read_facts(
        (each for each in inputs if isinstance(each, Read)), snapshot=snapshot
    ).values()
    assert len(evidence) == len(functions)
    assert ReadFact(target=LEAF.id, aspect=Aspect.BODY) in evidence
    assert declared_reads.declared_reaching(
        LEAF.id, reach=reach
    ).bit_count() == len(functions)


def _recursive(target: Function) -> Snapshot:
    graph = Graph.of(
        symbols=SYMBOLS,
        edges=FrozenList((
            Edge(
                src=RUN.id,
                dst=target.id,
                path=RUN.id.path,
                kind=EdgeKind.CALL,
            ),
            Edge(
                src=HELPER.id,
                dst=LEAF.id,
                path=HELPER.id.path,
                kind=EdgeKind.CALL,
            ),
            Edge(
                src=LEAF.id,
                dst=HELPER.id,
                path=LEAF.id.path,
                kind=EdgeKind.CALL,
            ),
        )),
    )
    return amend(
        SNAPSHOT,
        to(
            Snapshot,
            graph=graph,
        ),
    )


def test_a_closure_distinguishes_entry_points_in_one_recursive_group() -> None:
    closure = Read(selection=Closure(step=USES_OF_RUN), aspect=Aspect.BODY)
    before, after = _recursive(HELPER), _recursive(LEAF)
    assert read_facts((closure,), snapshot=before) == read_facts(
        (closure,), snapshot=after
    )
    assert read_digests((closure,), snapshot=before) != read_digests(
        (closure,), snapshot=after
    )


def test_a_checks_reference_evidence_is_independent_of_the_batch() -> None:
    before = _recursive(HELPER)
    read = _closure_of(RUN)
    other = _closure_of(LEAF)
    combined = read_traces((other, read), snapshot=before)
    assert combined.get(read) == read_traces((read,), snapshot=before).get(read)
    assert combined.get(other) == read_traces((other,), snapshot=before).get(
        other
    )
