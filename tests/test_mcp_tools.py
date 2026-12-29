from asyncio import run
from pathlib import Path, PurePath
from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.agents import AgentName, Named, Session, SessionId
from librarian.core.claims import (
    ClaimRequest,
    ClaimResult,
    SymbolAspect,
    UnknownSymbol,
)
from librarian.core.diff import BodyChanged
from librarian.core.edges import Edge, EdgeKind
from librarian.core.graph import Impact
from librarian.core.hermetic import EnvironmentFailed, PreparationFailure
from librarian.core.holds import Aspect, HoldId, Stated
from librarian.core.index_view import IndexStatus
from librarian.core.notices import Notice
from librarian.shell.interfaces.mcp import (
    CLAIM,
    DEPENDENCIES,
    DEPENDENTS,
    IMPACT,
    INDEX_STATUS,
    MY_HOLDS,
    NO_AGENT,
    NOTICES,
    OWNED_FORM,
    PREVIEW,
    RELEASE,
    RENEW,
    RETRY_INDEX,
    SYMBOLS,
    WHO_OWNS,
    AspectItem,
    ImpactDetail,
    MissingAgentError,
    OutsideRepository,
    Tools,
    build_server,
    edge_views,
    impact_view,
)
from tests.calls import call
from tests.fakes import FakeApplication, FakeCallers, FakeWorktrees
from tests.support import repo_path, symbol
lazy from librarian.core.agents import Committer

TOTAL: Final = symbol("billing.py::total")
REPORT: Final = symbol("caller.py::report")
AMOUNT: Final = symbol("billing.py::Invoice.amount")
A: Final = AgentName("a")
B: Final = AgentName("b")
NAMED_A: Final = Named(name=A)
START: Final = Path("/repo")
DESCRIPTIONS: Final = FrozenOrderedDict((
    ("claim", CLAIM),
    ("index_status", INDEX_STATUS),
    ("retry_index", RETRY_INDEX),
    ("renew", RENEW),
    ("release", RELEASE),
    ("who_owns", WHO_OWNS),
    ("my_holds", MY_HOLDS),
    ("notices", NOTICES),
    ("symbols", SYMBOLS),
    ("dependents", DEPENDENTS),
    ("dependencies", DEPENDENCIES),
    ("impact", IMPACT),
    ("preview", PREVIEW),
))
EMPTY_CLAIM: Final = ClaimRequest(
    writes=FrozenList(), reads=FrozenList(), intent=Stated(text="fsum")
)


def _tools(
    application: FakeApplication,
    mcp_callers: FakeCallers,
    *,
    fallback: Committer | None,
) -> Tools:
    return Tools(
        callers=mcp_callers,
        fallback=fallback,
        start=START,
        worktree=FakeWorktrees(
            found=FrozenOrderedDict(((START, application),))
        ),
    )


def _answered[T](found: T | OutsideRepository) -> T:
    assert not isinstance(found, OutsideRepository)
    return found


def test_server_names_itself_and_describes_every_tool(
    mcp_callers: FakeCallers,
) -> None:
    server = build_server(
        mcp_callers, fallback=NAMED_A, start=START, worktree=FakeWorktrees()
    )
    listed = run(server.list_tools())
    assert server.name == "librarian"
    assert (
        FrozenOrderedDict((tool.name, tool.description) for tool in listed)
        == DESCRIPTIONS
    )


def test_retry_reports_the_build_failure_without_claiming(
    mcp_callers: FakeCallers,
) -> None:
    failure = EnvironmentFailed(
        command=FrozenList(), reason=PreparationFailure.INVALID_INSTALLATION
    )
    application = FakeApplication(unverified=failure)
    tools = _tools(application, mcp_callers, fallback=NAMED_A)
    response = _answered(tools.indexing.retry_index())
    assert response.get("error") == str(failure)
    assert application.log.calls == FrozenList((call("retry_index"),))


def test_index_status_needs_no_identity_and_launches_nothing(
    mcp_callers: FakeCallers,
) -> None:
    application = FakeApplication()
    tools = _tools(application, mcp_callers, fallback=None)
    assert _answered(tools.indexing.index_status()) == IndexStatus()
    assert application.log.calls == FrozenList((call("index_status"),))


def test_tools_without_an_agent_refuse(mcp_callers: FakeCallers) -> None:
    application = FakeApplication()
    with pytest.raises(MissingAgentError, match=NO_AGENT):
        _ = _tools(application, mcp_callers, fallback=None).renew()
    assert not application.log.calls


def test_a_claim_submits_reads_and_writes_in_one_request(
    mcp_callers: FakeCallers,
) -> None:
    application = FakeApplication()
    claim = _tools(application, mcp_callers, fallback=NAMED_A).claim(
        FrozenList((AspectItem(symbol=str(TOTAL), aspect=Aspect.BODY),)),
        reads=FrozenList((
            AspectItem(symbol=str(REPORT), aspect=Aspect.SIGNATURE),
        )),
        intent="fsum",
    )
    view = _answered(claim)
    assert view.get("ok")
    assert application.log.calls == FrozenList((
        call(
            "claim",
            NAMED_A,
            ClaimRequest(
                writes=FrozenList((
                    SymbolAspect(symbol=TOTAL, aspect=Aspect.BODY),
                )),
                reads=FrozenList((
                    SymbolAspect(symbol=REPORT, aspect=Aspect.SIGNATURE),
                )),
                intent=Stated(text="fsum"),
            ),
        ),
    ))


def test_an_unresolved_claim_preserves_the_error(
    mcp_callers: FakeCallers,
) -> None:
    error = str(UnknownSymbol(symbol=TOTAL))
    application = FakeApplication(
        claimed=ClaimResult(
            granted=FrozenList(), conflicts=FrozenList(), error=error
        )
    )
    claim = _tools(application, mcp_callers, fallback=NAMED_A).claim(
        reads=FrozenList((AspectItem(symbol=str(TOTAL), aspect=Aspect.BODY),))
    )
    view = _answered(claim)
    assert view.get("error") == error
    assert not view.get("granted")


def test_unverified_ownership_cannot_report_a_free_symbol_or_grant_a_claim(
    mcp_callers: FakeCallers,
) -> None:
    failure = EnvironmentFailed(
        command=FrozenList(), reason=PreparationFailure.INVALID_INSTALLATION
    )
    application = FakeApplication(
        unverified=failure,
        claimed=ClaimResult(
            granted=FrozenList(), conflicts=FrozenList(), error=str(failure)
        ),
    )
    tools = _tools(application, mcp_callers, fallback=NAMED_A)
    write = AspectItem(symbol=str(TOTAL), aspect=Aspect.BODY)
    claim = tools.claim(writes=FrozenList((write,)))
    claimed = _answered(claim)
    assert not claimed.get("ok")
    assert not claimed.get("granted")
    assert (
        claimed.get("error")
        == "could not validate the installed package metadata"
    )
    assert tools.who_owns(str(TOTAL)) == FrozenOrderedDict((
        ("error", claimed.get("error")),
    ))


def test_explicit_agent_overrides_the_default(mcp_callers: FakeCallers) -> None:
    application = FakeApplication(count=1)
    tools = _tools(application, mcp_callers, fallback=NAMED_A)
    assert _answered(tools.claim(intent="fsum", agent="b")).get("ok")
    assert tools.renew(agent="b") == FrozenOrderedDict((("renewed", 1),))
    assert tools.release(
        FrozenList((str(TOTAL),)), agent="b"
    ) == FrozenOrderedDict((("released", 1),))
    assert tools.my_holds(agent="b") == FrozenList()
    assert tools.my_holds() == FrozenList()
    assert application.log.calls[-4:] == FrozenList((
        call("renew", B),
        call("release", B, FrozenList((TOTAL,))),
        call("held", B),
        call("held", A),
    ))
    assert call("claim", Named(name=B), EMPTY_CLAIM) in application.log.calls


def test_a_named_claim_records_the_callers_session(
    mcp_callers: FakeCallers,
) -> None:
    application = FakeApplication()
    tools = _tools(
        application, mcp_callers, fallback=Session(id=SessionId("s"))
    )
    assert _answered(tools.claim(intent="fsum", agent="b")).get("ok")
    assert call(
        "claim", Named(name=B, session=SessionId("s")), EMPTY_CLAIM
    ) in (application.log.calls)


def test_who_owns_asks_for_the_symbol(mcp_callers: FakeCallers) -> None:
    application = FakeApplication()
    assert (
        _tools(application, mcp_callers, fallback=NAMED_A).who_owns(str(TOTAL))
        == FrozenList()
    )
    assert application.log.calls == FrozenList((
        call("relative", PurePath("billing.py")),
        call("who_owns", TOTAL),
    ))


def test_who_owns_takes_a_file_path(mcp_callers: FakeCallers) -> None:
    application = FakeApplication()
    assert (
        _tools(application, mcp_callers, fallback=NAMED_A).who_owns(
            "/repo/billing.py"
        )
        == FrozenList()
    )
    assert application.log.calls == FrozenList((
        call("relative", PurePath("/repo/billing.py")),
        call("who_owns", repo_path("billing.py")),
    ))


def test_who_owns_refuses_a_bad_argument_with_the_expected_form(
    mcp_callers: FakeCallers,
) -> None:
    application = FakeApplication()
    found = _tools(application, mcp_callers, fallback=NAMED_A).who_owns(
        "billing.py::a..b"
    )
    assert found == FrozenOrderedDict((
        (
            "error",
            f"'billing.py::a..b' is not a symbol id (name); {OWNED_FORM}",
        ),
    ))
    assert [logged.method for logged in application.log.calls] == ["relative"]


def test_notices_are_read_for_the_named_agent(mcp_callers: FakeCallers) -> None:
    posted = FrozenList((
        Notice(id=1, hold=HoldId(2), agent=B, message="HEAD moved to abc."),
    ))
    application = FakeApplication(posted=posted)
    assert _tools(application, mcp_callers, fallback=NAMED_A).notices(
        agent="b"
    ) == FrozenList(("HEAD moved to abc.",))
    assert application.log.calls == FrozenList((call("notices", B),))


def test_symbols_are_listed_for_the_relative_path(
    mcp_callers: FakeCallers,
) -> None:
    application = FakeApplication()
    assert (
        _tools(application, mcp_callers, fallback=NAMED_A).symbols(
            Path("/repo/billing.py")
        )
        == FrozenList()
    )
    assert application.log.calls == FrozenList((
        call("relative", PurePath("/repo/billing.py")),
        call("symbols", "billing.py"),
    ))


def test_an_enclosing_scip_member_is_not_an_exact_target() -> None:
    caller = symbol("lib.rs::caller")
    generated = Edge(
        src=caller,
        dst=symbol("lib.rs::<toplevel>"),
        kind=EdgeKind.MEMBER,
        path=caller.path,
    )
    macro = Edge(
        src=caller,
        dst=symbol("lib.rs::plus!"),
        kind=EdgeKind.CALL,
        path=caller.path,
    )
    enclosing, direct = edge_views((generated, macro))
    assert enclosing.get("exact") is False
    assert direct.get("exact") is True


def test_edge_kinds_pass_to_the_graph(mcp_callers: FakeCallers) -> None:
    application = FakeApplication()
    tools = _tools(application, mcp_callers, fallback=NAMED_A)
    _ = tools.dependencies(str(REPORT), kinds=FrozenList((EdgeKind.CALL,)))
    _ = tools.dependents(str(TOTAL))
    assert application.log.calls == FrozenList((
        call("dependencies", REPORT, FrozenList((EdgeKind.CALL,))),
        call("dependents", TOTAL, None),
    ))


def test_impact_honours_depth_and_lists_the_affected(
    mcp_callers: FakeCallers,
) -> None:
    reached = Impact(reach=FrozenOrderedDict(((AMOUNT, 1), (REPORT, 1))))
    application = FakeApplication(reached=reached)
    input_impact = _tools(application, mcp_callers, fallback=NAMED_A).impact(
        FrozenList((str(TOTAL),)), depth=1
    )
    impact = _answered(input_impact)
    assert impact == impact_view(reached, view=ImpactDetail.ALL)
    assert FrozenList(impact.get("affected", ())) == FrozenList((
        FrozenOrderedDict((("symbol", str(AMOUNT)), ("hops", 1))),
        FrozenOrderedDict((("symbol", str(REPORT)), ("hops", 1))),
    ))
    assert application.log.calls == FrozenList((
        call("impact", FrozenList((TOTAL,)), 1, "default"),
    ))


def test_preview_lists_the_changed_symbols(mcp_callers: FakeCallers) -> None:
    changes = FrozenList((BodyChanged(symbol_id=TOTAL, parent=TOTAL),))
    application = FakeApplication(changes=changes)
    assert _tools(application, mcp_callers, fallback=NAMED_A).preview(
        Path("/repo/billing.py")
    ) == FrozenList((f"body      {TOTAL}",))
    *_, last = application.log.calls
    assert last == call("diff", "billing.py")
