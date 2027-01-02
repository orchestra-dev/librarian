from asyncio import CancelledError, run
from functools import partial
from io import StringIO
from json import dumps
from pathlib import Path
from stat import S_IMODE
from typing import Final, final

import pytest
from mcp.client import Client
from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, RequestParamsMeta
from std import runtime
from std.capabilities import retry
from std.collections import FrozenList, FrozenOrderedDict
from std.consumers import drain, taken
from std.effect import Scope, Steps, do, effect
from std.network import Connection, Unix, accepting, connected, listening
from std.record import record
from std.result import Ok, raised
from std.schedule import Spaced
from std.stream import Pipeline
lazy from std.collections import OrderedMapping, OrderedSequence
lazy from std.files import Held

from librarian.core.agents import (
    AgentName,
    Named,
    Session,
    SessionId,
    Subagent,
    ToolUseId,
)
from librarian.core.holds import Aspect
from librarian.core.index_request import Analysis
from librarian.core.index_view import IndexFailure, IndexStage, PreparedGraph
from librarian.core.symbols import SymbolId
from librarian.core.writes import ALLOWED, BLOCKED, Caller, Notification
from librarian.shell.application import callers_at, committed_by, worktrees
from librarian.shell.index_progress import IndexProgress, observing
from librarian.shell.index_worker import INCOMPLETE, MESSAGES, PreparationReader
from librarian.shell.infrastructure.callers import STATE_ENV, CallerStore
from librarian.shell.infrastructure.graph import SCHEMA, GraphStore, updating
from librarian.shell.infrastructure.shared.database import connect, transaction
from librarian.shell.interfaces import hook
from librarian.shell.interfaces.cli import OK, main
from librarian.shell.interfaces.mcp import (
    TOOL_USE,
    AspectView,
    ClaimView,
    HoldView,
    SymbolView,
    build_server,
)
from librarian.shell.interfaces.project.host import hosted
from librarian.shell.project_client import private_folder
from librarian.shell.project_jobs import Offers, accept_jobs, launched
from librarian.shell.project_protocol import (
    MESSAGE,
    Attachment,
    Exit,
    Output,
    Ready,
    Worker,
    heard,
    joined,
    said,
)
from tests import caller_identities
from tests.activity import tracking
from tests.caller_identities import LANE
from tests.calls import CallLog, call
from tests.claiming import claim
from tests.fakes import FakeApplication, FakeOpener
from tests.hook_paths import nowhere
from tests.indexer import EMPTY_INDEX, RecordedIndex
from tests.program import (
    InProcessLaunch,
    dependents,
    holds_path,
    librarian_at,
    make_repo,
    write_index,
)
from tests.scip_fixtures import OccurrenceRole, Range, doc, index, occ
from tests.session_environment import NOTIFY, in_session
from tests.support import (
    BILLING,
    Answer,
    FakeClock,
    add_worktree,
    answer,
    call_tool,
    commit,
    init,
    stage,
    symbol,
    write_file,
)
lazy from librarian.shell.index_worker import Preparation
lazy from librarian.shell.project_protocol import Failure, Message

TOTAL: Final = symbol("billing.py::total")
AMOUNT: Final = symbol("billing.py::Invoice.amount")
CALLER: Final = symbol("a.py::caller")
ONLY_IN_WT: Final = symbol("a.py::only_in_wt")
PRICE: Final = symbol("shop/pricing.py::price")
LINE: Final = symbol("shop/report.py::line")
PRICING: Final = (
    "def price(amount: int, rate: float) -> float:\n    return amount * rate\n"
)
REPORT: Final = "from shop.pricing import price\n\n\ndef line(amount: int) -> str:\n    return str(price(amount, 1.25))\n"
SCIP_PRICE: Final = "py . shop shop.pricing/price()."
_DOCUMENT: Final = doc(
    "shop/pricing.py",
    occ(
        SCIP_PRICE,
        Range(line=0, start=4, end=9),
        role=OccurrenceRole.DEFINITION,
    ),
)
SECOND_DOCUMENT: Final = doc(
    "shop/report.py",
    occ(SCIP_PRICE, Range(line=0, start=25, end=30)),
    occ(
        "py . shop shop.report/line().",
        Range(line=3, start=4, end=8),
        role=OccurrenceRole.DEFINITION,
    ),
    occ(SCIP_PRICE, Range(line=4, start=15, end=20)),
)
SHOP_INDEX: Final = index(
    doc("billing.py"),
    _DOCUMENT,
    SECOND_DOCUMENT,
)
PLAIN: Final = FrozenOrderedDict[str, str]()
SESSION: Final = Session(id=SessionId("s"))
AS_A: Final = Named(name=AgentName("a"))
type Claimed = Answer[ClaimView]
type Holds = Answer[FrozenList[HoldView]]
type Symbols = Answer[FrozenList[SymbolView]]
SIG_EDIT: Final = BILLING.replace(
    "def total(items):", "def total(items, discount=0):"
).encode()


def test_graph_lives_next_to_holds_and_queries_with_sql(repo: Path) -> None:
    found = librarian_at(make_repo(repo))
    assert claim(found, "b", Aspect.BODY, AMOUNT).ok
    assert isinstance(found.graph, GraphStore)
    with connect(found.graph.path) as db:
        _ = db.execute("ATTACH DATABASE ? AS shared", (str(holds_path(found)),))
        rows = db.execute(
            "SELECT h.agent, e.src FROM graph_edges e JOIN shared.holds h JOIN json_each(h.terms, '$.edits') w ON json_extract(w.value, '$.target.id') = e.src WHERE e.dst = 'billing.py::total' AND e.kind = 'call'"
        ).fetchall()
    assert rows == [("b", "billing.py::Invoice.amount")]


def test_an_indexer_can_open_the_workspace_during_a_graph_update(
    repo: Path,
) -> None:
    found = librarian_at(make_repo(repo))
    assert isinstance(found.graph, GraphStore)
    with transaction(holds_path(found)), updating(found.graph):
        other = librarian_at(repo)
        assert other.graph == found.graph
        assert holds_path(other) == holds_path(found)


def test_an_older_writer_cannot_replace_an_open_graphs_tables(
    repo: Path,
) -> None:
    found = librarian_at(make_repo(repo))
    with connect(holds_path(found)) as older:
        _ = older.executescript(
            "DROP TABLE IF EXISTS graph_edges; CREATE TABLE graph_edges (src TEXT, dst TEXT, kind TEXT, path TEXT);"
        )
        _ = found.refresh()
        _ = older.execute(
            "INSERT INTO graph_edges VALUES ('old', 'target', 'call', 'a.py')"
        )
        _ = librarian_at(repo).refresh()
        assert older.execute("SELECT src FROM graph_edges").fetchall() == [
            ("old",)
        ]
    assert AMOUNT in dependents(found, TOTAL)


def test_old_graph_schema_is_rebuilt_without_touching_holds(repo: Path) -> None:
    found = librarian_at(make_repo(repo))
    assert isinstance(found.graph, GraphStore)
    path = found.graph.path
    assert claim(found, "a", Aspect.BODY, TOTAL).ok
    with connect(path) as db:
        _ = db.executescript(
            "DROP TABLE graph_files; CREATE TABLE graph_files (path TEXT, hash TEXT, source TEXT); DELETE FROM graph_meta;"
        )
    graph = librarian_at(repo)
    _ = graph.refresh()
    assert TOTAL in graph.graph.symbols_by_id((TOTAL,))
    with connect(path) as db:
        assert SCHEMA.get(db, key="schema") == SCHEMA.version
    owners = found.who_owns(TOTAL)
    assert isinstance(owners, FrozenList)
    [held] = owners
    assert held.agent == "a"


def test_a_signature_change_under_a_dependent_hold_is_refused(
    repo: Path,
) -> None:
    found = librarian_at(make_repo(repo))
    assert AMOUNT in dependents(found, TOTAL)
    assert claim(found, "b", Aspect.BODY, AMOUNT).ok
    _ = (repo / "billing.py").write_bytes(SIG_EDIT)
    stage(repo, "billing.py")
    decision = found.gate(Named(name=AgentName("a")), notify=Notification.SEND)
    assert not decision.allowed
    assert "billing.py::total: you change its signature, which b reads" in (
        decision.message
    )


def test_a_hold_reads_no_same_named_symbol_of_another_file(
    repo: Path,
) -> None:
    found = librarian_at(make_repo(repo))
    _ = (repo / "billing.py").write_text(
        BILLING.replace("total(self.items)", "total(self.items) + 0")
    )
    assert claim(found, "b", Aspect.BODY, AMOUNT).ok
    assert claim(found, "a", Aspect.SIGNATURE, symbol("caller.py::total")).ok


def test_a_subagents_commit_holds_nothing(repo: Path) -> None:
    found = librarian_at(make_repo(repo))
    _ = (repo / "billing.py").write_bytes(SIG_EDIT)
    stage(repo, "billing.py")
    lane = Subagent(session=SessionId("s"), agent="x")
    assert found.gate(lane, notify=Notification.SEND).allowed
    assert not found.who_owns(TOTAL)


def test_worktrees_keep_their_own_graph_and_hear_no_unread_change(
    repo: Path,
    tmp_path: Path,
) -> None:
    write_file(
        repo,
        "a.py",
        "def shared(x: int) -> int:\n    return x\n\n\ndef caller() -> int:\n    return shared(1)\n",
    )
    stage(repo)
    commit(repo, "a")
    other = tmp_path / "wt"
    add_worktree(repo, "wt", other)
    write_file(
        other,
        "a.py",
        "def shared(x: int, y: int) -> int:\n    return x + y\n\n\ndef only_in_wt() -> int:\n    return shared(1, 2)\n",
    )
    stage(other)
    commit(other, "wt")
    main, branch = librarian_at(repo), librarian_at(other)
    _ = main.refresh()
    _ = branch.refresh()
    stored = main.graph.stored_symbols()
    assert CALLER in (each.id for each in stored)
    assert ONLY_IN_WT not in (each.id for each in stored)
    assert claim(main, "a", Aspect.BODY, CALLER).ok
    write_file(other, "b.py", "def unrelated() -> int:\n    return 1\n")
    stage(other)
    for _ in range(2):
        assert branch.gate(
            Named(name=AgentName("b")), notify=Notification.SEND
        ).allowed
        assert main.notices(AgentName("a")) == ()


def _shop(repo: Path, tmp_path: Path) -> tuple[Path, Path]:
    write_file(repo, "shop/pricing.py", PRICING)
    write_file(repo, "shop/report.py", REPORT)
    stage(repo)
    commit(repo, "shop")
    wa, wb = tmp_path / "wa", tmp_path / "wb"
    add_worktree(repo, "wa", wa)
    add_worktree(repo, "wb", wb)
    return wa, wb


def test_a_cancelled_claim_keeps_completed_index_work_without_a_hold(
    repo: Path,
) -> None:
    commands = FrozenList("index")
    completed = CallLog()

    def stage(message: str) -> None:
        if message.startswith("Validating compiler documents"):
            completed.add("compiled")

    def check() -> None:
        if completed.calls:
            raise CancelledError

    launcher = InProcessLaunch(
        indexer=RecordedIndex(data=index(doc("billing.py"))), commands=commands
    )
    first = launcher.wired(librarian_at(repo))
    with (
        tracking(stage),
        observing(IndexProgress(send=stage, check=check)),
        pytest.raises(CancelledError),
    ):
        _ = claim(first, "a", Aspect.BODY, TOTAL)
    assert not first.held(AS_A.name)
    assert raised(first.index_status() > runtime.run).last_generation
    other = InProcessLaunch(
        indexer=RecordedIndex(data=b"\xff"), commands=commands
    ).wired(librarian_at(repo))
    assert claim(other, "b", Aspect.BODY, TOTAL).ok


def test_a_claim_reads_a_call_added_since_the_last_index(repo: Path) -> None:
    write_file(repo, "shop/pricing.py", PRICING)
    write_file(
        repo, "shop/report.py", REPORT.replace("price(amount, 1.25)", "amount")
    )
    stage(repo)
    commit(repo, "before the call")
    commands = FrozenList("index")
    previous = index(
        doc("billing.py"), doc("shop/pricing.py"), doc("shop/report.py")
    )
    initial = InProcessLaunch(
        indexer=RecordedIndex(data=previous), commands=commands
    )
    found = initial.wired(librarian_at(repo))
    _ = found.build_index()
    _ = found.refresh()
    assert not found.graph.edges_from(LINE)
    write_file(repo, "shop/report.py", REPORT)
    changed = InProcessLaunch(
        indexer=RecordedIndex(data=SHOP_INDEX), commands=commands
    ).wired(found)
    assert claim(changed, "a", Aspect.BODY, LINE).ok
    assert claim(changed, "b", Aspect.SIGNATURE, PRICE).conflicts


def test_a_commit_in_another_worktree_notifies_the_holds_reading_it(
    repo: Path,
    tmp_path: Path,
) -> None:
    wa, wb = _shop(repo, tmp_path)
    a, b = librarian_at(wa), librarian_at(wb)
    assert claim(a, "a", Aspect.BODY, PRICE).ok
    assert claim(
        b,
        "b",
        Aspect.BODY,
        LINE,
        reads=FrozenList(PRICE),
        read_as=Aspect.BODY,
    ).ok
    write_file(
        wa,
        "shop/pricing.py",
        PRICING.replace("amount * rate", "round(amount * rate, 2)"),
    )
    stage(wa)
    assert a.gate(Named(name=AgentName("a")), notify=Notification.SEND).allowed
    assert [notice.message for notice in b.notices(AgentName("b"))] == [
        f"a changed the body of {PRICE}. Your hold 2 reads what changed: re-read it before relying on the old contract."
    ]


def test_an_agents_own_commit_does_not_notify_its_holds(
    repo: Path,
    tmp_path: Path,
) -> None:
    _, wb = _shop(repo, tmp_path)
    b = librarian_at(wb)
    assert claim(
        b,
        "b",
        Aspect.BODY,
        LINE,
        reads=FrozenList(PRICE),
        read_as=Aspect.BODY,
    ).ok
    write_file(wb, "shop/report.py", REPORT.replace("1.25", "1.5"))
    stage(wb)
    assert b.gate(Named(name=AgentName("b")), notify=Notification.SEND).allowed
    commit(wb, "b")
    write_index(wb, SHOP_INDEX)
    assert b.notices(AgentName("b")) == ()
    assert LINE in dependents(b, PRICE)


@record
class Outcome:
    code: int
    message: str


def _state(tmp_path: Path) -> OrderedMapping[str, str]:
    return FrozenOrderedDict((STATE_ENV, str(tmp_path / "state")))


def _hook(
    launch: InProcessLaunch,
    payload: OrderedMapping[str, object],
    *,
    env: OrderedMapping[str, str],
) -> Outcome:
    err = StringIO()
    stdin = StringIO(dumps(payload, default=dict))
    code = hook.run(
        stdin=stdin,
        stderr=err,
        env=env,
        cwd=Path.cwd,
        open_application=launch.opened,
    )
    return Outcome(code=code, message=err.getvalue())


def _subagent_claims(
    launch: InProcessLaunch,
    *,
    session: Path,
    agent: str,
    cwd: Path,
    write: str,
) -> None:
    tool_use = f"toolu_{agent}"
    env = _state(session.parent)
    recorded = _hook(
        launch,
        FrozenOrderedDict(
            ("session_id", "s"),
            ("agent_id", agent),
            ("cwd", str(cwd)),
            ("tool_name", "mcp__librarian__claim"),
            ("tool_use_id", tool_use),
        ),
        env=env,
    )
    assert recorded.code == ALLOWED
    worktree = worktrees(
        partial(launch.opened, environment=PLAIN), environment=PLAIN
    )
    server = build_server(
        callers_at(env),
        fallback=SESSION,
        start=session,
        worktree=worktree,
    )

    async def scenario() -> None:
        async with Client(server) as client:
            _ = await call_tool(
                client,
                "claim",
                meta=RequestParamsMeta(
                    **FrozenOrderedDict((TOOL_USE, tool_use))
                ),
                writes=FrozenList(AspectView(symbol=write, aspect="body")),
            )

    run(scenario())


def test_subagents_hold_and_edit_in_the_worktrees_of_their_files(
    repo: Path,
    tmp_path: Path,
) -> None:
    wa, wb = _shop(repo, tmp_path)
    launch = InProcessLaunch(indexer=EMPTY_INDEX)
    env = _state(tmp_path)
    _subagent_claims(launch, session=repo, agent="x", cwd=wa, write=str(PRICE))
    _subagent_claims(launch, session=repo, agent="y", cwd=wb, write=str(LINE))
    assert [
        (held.agent, held.worktree)
        for held in librarian_at(repo).holds.active()
    ] == [("s/x", str(wa.resolve())), ("s/y", str(wb.resolve()))]
    refused = _hook(
        launch,
        FrozenOrderedDict(
            ("session_id", "s"),
            ("agent_id", "y"),
            ("cwd", str(repo)),
            ("tool_name", "Edit"),
            (
                "tool_input",
                FrozenOrderedDict(
                    ("file_path", str(wb / "shop/pricing.py")),
                    ("old_string", "amount * rate"),
                    ("new_string", "amount * rate * 1.0"),
                ),
            ),
        ),
        env=env,
    )
    assert refused.code == BLOCKED
    assert "s/x writes its body" in refused.message
    write_file(wb, "shop/report.py", REPORT.replace("1.25", "1.5"))
    stage(wb)
    assert librarian_at(wb).gate(SESSION, notify=Notification.SEND).allowed


def _served(tmp_path: Path) -> tuple[CallerStore, MCPServer]:
    callers = callers_at(_state(tmp_path))
    launch = InProcessLaunch(indexer=EMPTY_INDEX)
    worktree = worktrees(
        partial(launch.opened, environment=PLAIN), environment=PLAIN
    )
    return callers, build_server(
        callers,
        fallback=None,
        start=tmp_path,
        worktree=worktree,
    )


def _second_repository(tmp_path: Path) -> Path:
    other = tmp_path / "other"
    other.mkdir()
    init(other)
    write_file(other, "ledger.py", "def balance() -> int:\n    return 0\n")
    stage(other)
    commit(other, "init")
    return other


@final
class Lane:
    def __init__(
        self,
        *,
        callers: CallerStore,
        client: Client,
        cwd: Path,
    ) -> None:
        self.callers = callers
        self.client = client
        self.cwd = cwd

    async def call(self, name: str, **arguments: object) -> CallToolResult:
        tool_use = f"toolu_{name}_{self.cwd.name}"
        self.callers.record_caller(
            Caller(tool_use=ToolUseId(tool_use), cwd=str(self.cwd), agent=AS_A)
        )
        return await call_tool(
            self.client,
            name,
            meta=RequestParamsMeta(**FrozenOrderedDict((TOOL_USE, tool_use))),
            **arguments,
        )

    async def claim(self, symbol: SymbolId) -> ClaimView:
        call = self.call(
            "claim",
            writes=FrozenList(AspectView(symbol=str(symbol), aspect="body")),
        )
        return answer(
            await call,
            schema=Claimed,
        )

    async def holders(self) -> OrderedSequence[str]:
        found = answer(await self.call("my_holds"), schema=Holds)
        return FrozenList.of(held.get("agent") for held in found)

    async def symbols(self, path_text: str) -> OrderedSequence[str]:
        found = answer(
            await self.call("symbols", path=path_text), schema=Symbols
        )
        return FrozenList.of(listed.get("id") for listed in found)


def test_a_server_started_outside_any_repository_serves_one_below_it(
    repo: Path,
    tmp_path: Path,
) -> None:
    (repo / "sub").mkdir()
    callers, server = _served(tmp_path)

    async def scenario() -> None:
        async with Client(server) as client:
            lane = Lane(callers=callers, client=client, cwd=repo / "sub")
            assert (await lane.claim(TOTAL)).get("ok")
            assert await lane.holders() == FrozenList("a")
            assert str(TOTAL) in await lane.symbols("billing.py")

    run(scenario())


def test_two_repositories_from_one_server_answer_for_themselves(
    repo: Path,
    tmp_path: Path,
) -> None:
    other = _second_repository(tmp_path)
    callers, server = _served(tmp_path)

    async def scenario() -> None:
        async with Client(server) as client:
            here = Lane(callers=callers, client=client, cwd=repo)
            there = Lane(callers=callers, client=client, cwd=other)
            assert (await here.claim(TOTAL)).get("ok")
            assert await here.holders() == FrozenList("a")
            assert not await there.holders()
            assert await there.symbols("ledger.py") == FrozenList(
                "ledger.py::balance"
            )
            assert not await here.symbols("ledger.py")

    run(scenario())


def test_a_session_commits_as_its_subagent_last_seen_in_the_worktree(
    callers: CallerStore,
    clock: FakeClock,
    repo: Path,
    tmp_path: Path,
) -> None:
    lane, other = tmp_path / "lane", tmp_path / "other"
    add_worktree(repo, "lane", lane)
    add_worktree(repo, "other", other)
    (lane / "sub").mkdir()
    session = Session(id=SessionId("s"))
    main = Subagent(session=SessionId("s"), agent="y")
    callers.record_caller(
        Caller(tool_use=caller_identities.TOOL_USE, cwd=str(repo), agent=main)
    )
    later = CallerStore(path=callers.path, clock=FakeClock(now=clock.now + 1))
    later.record_caller(
        Caller(tool_use=ToolUseId("toolu_2"), cwd=str(lane / "sub"), agent=LANE)
    )
    assert (
        committed_by(
            session,
            callers=later,
            start=lane,
            environment=FrozenOrderedDict[str, str](),
        )
        == LANE
    )
    assert (
        committed_by(
            session,
            callers=later,
            start=repo,
            environment=FrozenOrderedDict[str, str](),
        )
        == main
    )
    assert (
        committed_by(
            session,
            callers=later,
            start=other,
            environment=FrozenOrderedDict[str, str](),
        )
        == session
    )
    stranger = Session(id=SessionId("t"))
    assert (
        committed_by(
            stranger,
            callers=later,
            start=lane,
            environment=FrozenOrderedDict[str, str](),
        )
        == stranger
    )


def test_the_latest_caller_in_the_worktree_commits(
    callers: CallerStore,
    clock: FakeClock,
    repo: Path,
) -> None:
    session = Session(id=SessionId("s"))
    callers.record_caller(
        Caller(tool_use=caller_identities.TOOL_USE, cwd=str(repo), agent=LANE)
    )
    later = CallerStore(path=callers.path, clock=FakeClock(now=clock.now + 1))
    later.record_caller(
        Caller(tool_use=ToolUseId("toolu_2"), cwd=str(repo), agent=session)
    )
    assert (
        committed_by(
            session,
            callers=later,
            start=repo,
            environment=FrozenOrderedDict[str, str](),
        )
        == session
    )


def test_gate_names_the_subagent_the_hook_saw_in_the_worktree(
    repo: Path,
    tmp_path: Path,
) -> None:
    environment = in_session(tmp_path)
    lane = Subagent(session=SessionId("s"), agent="x")
    callers_at(environment).record_caller(
        Caller(tool_use=ToolUseId("toolu_1"), cwd=str(repo), agent=lane)
    )
    application = FakeApplication()
    assert (
        main(
            FrozenList("gate", "--repo", str(repo)),
            environment=environment,
            open_application=FakeOpener(application=application),
        )
        == OK
    )
    assert application.log.calls == FrozenList(call("gate", lane, NOTIFY))


def test_hook_records_who_calls_a_librarian_tool(tmp_path: Path) -> None:
    state = FrozenOrderedDict[str, str]((
        "XDG_STATE_HOME",
        str(tmp_path / "state"),
    ))
    opener = FakeOpener(application=FakeApplication())
    encoded = dumps(
        FrozenOrderedDict(
            ("session_id", "s"),
            ("cwd", str(tmp_path)),
            ("tool_name", "mcp__librarian__claim"),
            ("tool_use_id", "toolu_1"),
        ),
        default=dict,
    )
    payload = StringIO(encoded)
    assert (
        hook.run(
            stdin=payload,
            stderr=StringIO(),
            env=state,
            cwd=nowhere,
            open_application=opener,
        )
        == ALLOWED
    )
    assert callers_at(state).caller(ToolUseId("toolu_1")) == Caller(
        tool_use=ToolUseId("toolu_1"),
        cwd=str(tmp_path),
        agent=Session(id=SessionId("s")),
    )
    assert not opener.opened


REQUEST: Final = Analysis(root=Path("checkout"))
GENERATION: Final = PreparedGraph(stamp="published")


def _row(message: Message) -> bytes:
    return f"{raised(MESSAGE.render(message))}\n".encode()


TERMINAL: Final = raised(MESSAGES.render(GENERATION))
REPORTED: Final = _row(Output(line=TERMINAL))
SUCCESS: Final = _row(Exit(status=0))


@do
def _answered(at: Unix, *, rows: bytes) -> Steps[None, Failure, Scope]:
    there = yield from at >> connected
    request = yield from heard(there)
    assert request == REQUEST
    _ = yield from rows >> there.wire


@effect
async def _launched(offers: Offers) -> Ok[Preparation]:
    found = await launched(REQUEST, PreparationReader(), offers=offers)
    return Ok(found)


@do
def _prepared(
    at: Unix,
    *rows: bytes,
) -> Steps[Preparation, Failure | Held, Scope]:
    offers = Offers()

    @effect
    async def park(there: Connection) -> Ok[None]:
        return Ok(await offers.held(there))

    listener = yield from at >> listening
    _ = yield from (listener >> accepting(park)).forked()
    answer = _answered(at, rows=b"".join(rows)) ^ drain()
    _ = yield from answer.forked()
    found = yield from _launched(offers)
    return found


def test_only_a_complete_worker_exit_confirms_its_report(
    tmp_path: Path,
) -> None:
    prepared = partial(_prepared, Unix(path=tmp_path / "s"))
    assert (prepared(REPORTED, SUCCESS) > runtime.run) == Ok(GENERATION)
    assert (prepared(REPORTED) > runtime.run) == Ok(INCOMPLETE)
    assert (prepared(REPORTED, b"\xff\n") > runtime.run) == Ok(INCOMPLETE)
    assert (prepared(REPORTED, SUCCESS, REPORTED) > runtime.run) == Ok(
        INCOMPLETE
    )
    failed = _row(Exit(status=7))
    assert (prepared(REPORTED, failed) > runtime.run) == Ok(
        IndexFailure(stage=IndexStage.WORKER, status=7)
    )


def test_a_session_offers_work_until_the_host_refuses(tmp_path: Path) -> None:
    at = Unix(path=tmp_path / "s")
    offers = iter((True, True, False))

    @do
    def take(there: Connection) -> Steps[None, Failure]:
        hello = yield from heard(there)
        assert hello == Worker(key="t")
        if not next(offers):
            return
        _ = yield from Ready() >> said >> there.wire
        _ = yield from Ready() >> said >> there.wire

    @effect
    async def worked() -> Ok[None]:
        return Ok(await accept_jobs(at, key="t"))

    @do
    def session() -> Steps[bool, Failure | Held, Scope]:
        listener = yield from at >> listening
        _ = yield from (listener >> accepting(take)).forked()
        yield from worked()
        return next(offers, True)

    assert (session() > runtime.run) == Ok(True)


def _attachment(key: str, *, start: Path) -> Attachment:
    return Attachment(
        key=key,
        start=start,
        agent=None,
        session=None,
        state=str(start / "state"),
        cache=str(start / "cache"),
        ceiling=str(start),
        database=None,
        index=None,
        search="",
        pending_repository=None,
    )


INITIALIZE: Final = """\
{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": \
{"protocolVersion": "2025-06-18", "capabilities": {}, \
"clientInfo": {"name": "test", "version": "0"}}}
"""


def _joining(
    hello: Attachment | Worker,
) -> Pipeline[Unix, Connection, Failure, Scope]:
    join = Pipeline(partial(joined, hello=hello))
    return retry(on=FileNotFoundError)[Spaced(seconds=0.005)](join)


@do
def _greeted(
    at: Unix,
    *,
    key: str,
    start: Path,
) -> Steps[str, Failure, Scope]:
    there = yield from at >> _joining(_attachment(key, start=start))
    _ = yield from INITIALIZE >> there.wire
    rows = yield from there.lines ^ taken(1) ^ FrozenList
    return "".join(rows)


def test_a_host_serves_sessions_and_leaves_after_the_last(
    tmp_path: Path,
) -> None:
    at = Unix(path=tmp_path / "s")

    @do
    def sessions() -> Steps[FrozenList[str], object, Scope]:
        host = yield from (hosted(at) ^ drain()).forked()
        greeting = _greeted(at, key="one", start=tmp_path)
        replies = yield from greeting ^ FrozenList
        _ = yield from host.joined()
        return replies

    [reply] = raised(sessions() > runtime.run)
    assert '"serverInfo":{"name":"librarian"' in reply
    assert not at.path.exists()


def test_work_needs_a_session_that_is_still_open(tmp_path: Path) -> None:
    at = Unix(path=tmp_path / "s")

    @do
    def strangers() -> Steps[object, Failure, Scope]:
        _ = yield from hosted(at).forked()
        refused = yield from (at >> _joining(Worker(key="none"))).merged()
        return refused

    assert isinstance(raised(strangers() > runtime.run), ConnectionError)


def test_only_the_user_can_open_the_folder_of_the_sockets(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "hosts"
    folder.mkdir(mode=0o755)
    assert (private_folder(folder) > runtime.run) == Ok(folder)
    assert S_IMODE(folder.stat().st_mode) == 0o700
