from asyncio import CancelledError
from enum import Enum
from functools import partial
from itertools import count
from pathlib import Path, PurePath
from typing import (
    Annotated,
    Final,
    Never,
    NotRequired,
    Protocol,
    TypedDict,
    final,
)
lazy from collections.abc import Callable, Iterable

from std.collections import (
    FrozenList,
    FrozenOrderedSet,
    OrderedSequence,
)
from std.record import record, stateful
from std.result import Err, Ok, catching, raised
lazy from anyio import BrokenResourceError, ClosedResourceError, from_thread
lazy from mcp.server.mcpserver import Context
lazy from mcp_types import RequestParamsMeta
lazy from std.effect import Effect

from librarian.core.agents import Named, ToolUseId, name_of, session_of
from librarian.core.claims import (
    ClaimRequest,
    ClaimResult,
    SymbolAspect,
    describe,
    parse_owned,
    target_subject,
)
from librarian.core.diff import change_line
from librarian.core.edges import Evidence
from librarian.core.graph import nearest_first
from librarian.core.hermetic import EnvironmentFailed
from librarian.core.holds import Aspect, Stated
from librarian.core.index_view import IndexStatus
from librarian.core.indexers import IndexPlan
from librarian.core.inventory import DEFAULT_INVENTORY
from librarian.core.symbols import (
    ID_SEPARATOR,
    InvalidSymbolId,
    declarations,
    kind_of,
)
from librarian.core.tree import InvalidPath
from librarian.core.writes import Caller
from librarian.shell.index_progress import IndexProgress, observing
from librarian.shell.runtime import run
from librarian.shell.wire import (
    WireIntent,
    read_symbol_id,
    wire_intent,
)
lazy from librarian.core.agents import AgentName, Committer, Identity, SessionId
lazy from librarian.core.claims import Held, Owned, Target
lazy from librarian.core.diff import Change
lazy from librarian.core.edges import Edge, EdgeKind
lazy from librarian.core.graph import Impact
lazy from librarian.core.inventory import InventoryReport
lazy from librarian.core.notices import Notice
lazy from librarian.core.symbols import Symbol, SymbolId
lazy from librarian.shell.application import IndexResult, WorkspaceRead
lazy from librarian.shell.interfaces.project.transport import Server

TOOL_USE: Final = "claudecode/toolUseId"
NO_AGENT: Final = "pass agent, set LIBRARIAN_AGENT or run under Claude Code"

CLAIM: Final = 'Claim what you will edit before editing it. All of it is granted or none. writes: [{"symbol": "path/to/file.py::Class.method", "aspect": "body|signature|members"}]. Use "body" to change internals, "signature" to change or remove a contract, "members" on a scope ("path::" or a class) to add symbols to it. A Rust macro signature (for example "src/lib.rs::m!") also reserves the body of its enclosing scope. Librarian reads the signatures of what your writes use. List in reads any other symbol you rely on, with the aspect you rely on: [{"symbol": "path/to/file.py::price", "aspect": "signature|body"}]. Read a function you call as "signature": a change to its internals then does not notify you. Read "body" only when you rely on how it works, and "path::" for a whole file. Name a config setting by its key path in its file, such as "pyproject.toml::tool.ruff"; it has one aspect, its value, and a write to it clashes with any write or read of a setting above or below it. State your intent so other agents see it on conflict. A pending reply grants nothing. Keep the server open and work on independent tasks. Check index_status and repeat claim when activity clears. A grant expires at expires_at in Unix seconds. Use renew every few minutes while working. A warning means the hold relies on source names. MCP can use these after a first build fails. Some repositories also allow this during the first Rust build or when a current Rust index lacks a requested definition. Keep the server open for indexing. Name matching can miss aliases and flag unrelated symbols. Declare extra reads explicitly. Inspect compiler failures with index_status. If the reply is lost, check my_holds before resubmitting. After fixing a compiler failure, call retry_index once before claiming again.'
INDEX_STATUS: Final = "Inspect the active compiler stage for a claim or background refresh, its start time in Unix seconds, the last recorded generation and any indexing failure. This does not run a build, establish freshness or take a hold."
RETRY_INDEX: Final = "After fixing a compiler indexing failure, retry the remembered build once in this checkout. This can run project code. It takes no holds. Submit the claim again to check dependencies and conflicts."
RENEW: Final = "Extend the holds you claimed. Call every few minutes while you work. Holds the write hook took for your edits are not extended: they expire on their own."
RELEASE: Final = "Release your holds on the given symbols, or all of them when you finish. A Rust macro group keeps its enclosing body until you release the last macro in that claim. Zero means no active hold changed. Check my_holds if you expected a match."
WHO_OWNS: Final = "Which holds write or read a symbol, or any symbol in a file, by whom and why. Pass a symbol id (path/to/file.py::Class.method) or a file path (path/to/file.py)."
OWNED_FORM: Final = "expected a file path such as 'src/pkg/mod.py' or a symbol id such as 'src/pkg/mod.py::Class.method'"
MY_HOLDS: Final = "Everything you currently hold."
NOTICES: Final = (
    "Changes by other agents to code your holds read. Check before finishing."
)
SYMBOLS: Final = "List the symbols in a file with their ids, kinds and line ranges. Pass a repository-relative or absolute file name."
DEPENDENTS: Final = "List direct users of a symbol and the kind of each reference. Exact links resolve to a specific compiler target. Name matches, enclosing members and fixture links are inexact. The compiler can omit inactive and generated code."
DEPENDENCIES: Final = "List direct dependencies. Exact links resolve to a specific compiler target. The compiler can omit inactive and generated code, even when the list is empty."
IMPACT: Final = "Follow symbol references back to dependents, confirmed tests and test candidates. The collection report describes the saved pytest invocation. Check keys also account for inputs such as data and configuration."
PREVIEW: Final = "Show which symbols changed against HEAD and need a hold. Pass a repository-relative or absolute file name."


type ToolItems[T] = Annotated[OrderedSequence[T], FrozenList[T]]


class AspectView(TypedDict, closed=True):
    symbol: str
    aspect: str


class HoldView(TypedDict, closed=True):
    id: int
    agent: str
    writes: FrozenList[AspectView]
    reads: FrozenList[AspectView]
    intent: WireIntent
    base: str | None
    expires_at: float
    warning: str | None


class ClaimView(TypedDict, closed=True):
    ok: bool
    pending: str | None
    granted: ToolItems[HoldView]
    conflicts: FrozenList[str]
    error: str | None
    tests: FrozenList[str]
    unlinked: str | None
    warning: str | None


class Refused(TypedDict, closed=True):
    error: str


class RetryView(TypedDict, closed=True):
    error: str | None


class Renewed(TypedDict, closed=True):
    renewed: int


class Released(TypedDict, closed=True):
    released: int


class SymbolView(TypedDict, closed=True):
    id: str
    kind: str
    lines: tuple[int, int]


class EdgeView(TypedDict, closed=True):
    src: str
    dst: str
    kind: str
    exact: bool


class Hop(TypedDict, closed=True):
    symbol: str
    hops: int


class TestView(TypedDict, closed=True):
    symbol: str
    cases: FrozenList[str]


class ImpactView(TypedDict, closed=True):
    affected: NotRequired[FrozenList[Hop]]
    tests: FrozenList[TestView]
    candidates: FrozenList[str]
    collection: InventoryReport


def _aspect_view(target: Target, *, aspect: Aspect) -> AspectView:
    return AspectView(symbol=str(target_subject(target)), aspect=aspect.value)


def hold_views(holds: Iterable[Held]) -> ToolItems[HoldView]:
    return FrozenList.of(
        HoldView(
            id=held.id,
            agent=held.agent,
            writes=FrozenList.of(
                _aspect_view(edit.target, aspect=edit.aspect)
                for edit in held.terms.edits
            ),
            reads=FrozenList.of(
                _aspect_view(reading.target, aspect=reading.aspect)
                for reading in held.terms.reads
            ),
            intent=wire_intent(held.terms.intent),
            base=held.base,
            expires_at=held.expires_at,
            warning=held.warning,
        )
        for held in holds
    )


def claim_view(result: ClaimResult) -> ClaimView:
    return ClaimView(
        ok=result.ok,
        pending=result.pending.activity if result.pending else None,
        granted=hold_views(result.granted),
        conflicts=FrozenList.of(map(describe, result.conflicts)),
        error=result.error,
        warning=result.warning,
        tests=FrozenList.of(map(str, result.tests)),
        unlinked=f"{result.unlinked}; holds see no package edges"
        if result.unlinked is not None
        else None,
    )


def symbol_views(symbols: OrderedSequence[Symbol]) -> ToolItems[SymbolView]:
    return FrozenList.of(
        SymbolView(
            id=str(symbol.id),
            kind=kind_of(symbol).value,
            lines=(symbol.span.start.line, symbol.span.end.line),
        )
        for symbol in declarations(symbols)
    )


def edge_views(edges: Iterable[Edge]) -> ToolItems[EdgeView]:
    return FrozenList.of(
        EdgeView(
            src=str(edge.src),
            dst=str(edge.dst),
            kind=edge.kind.value,
            exact=edge.evidence is Evidence.SCIP
            and edge.kind.identifies_target,
        )
        for edge in edges
    )


class ImpactDetail(Enum):
    ALL = False
    TESTS = True


def impact_view(impact: Impact, *, view: ImpactDetail) -> ImpactView:
    tests = FrozenList.of(
        TestView(symbol=str(test), cases=cases)
        for test, cases in impact.tests.items()
    )
    candidates = FrozenList.of(map(str, impact.candidates))
    if view is ImpactDetail.TESTS:
        return ImpactView(
            tests=tests, candidates=candidates, collection=impact.collection
        )
    return ImpactView(
        affected=FrozenList.of(
            Hop(symbol=str(sid), hops=hops)
            for sid, hops in nearest_first(impact.reach)
        ),
        tests=tests,
        candidates=candidates,
        collection=impact.collection,
    )


class Callers(Protocol):
    def caller(self, tool_use: ToolUseId) -> Caller | None: ...


class Paths(Protocol):
    def relative(self, path: PurePath) -> str | None: ...


class Coordination(Protocol):
    def claim(
        self,
        agent: Identity,
        *,
        request: ClaimRequest,
    ) -> ClaimResult: ...

    def renew(self, agent: AgentName) -> int: ...

    def release(
        self,
        agent: AgentName,
        *,
        symbols: Iterable[SymbolId],
    ) -> int: ...

    def held(self, agent: AgentName) -> OrderedSequence[Held]: ...

    def who_owns(
        self,
        owned: Owned,
    ) -> WorkspaceRead[OrderedSequence[Held]]: ...

    def notices(self, agent: AgentName) -> FrozenList[Notice]: ...


class Application(Coordination, Protocol):
    def index_status(self) -> Effect[IndexStatus, OSError]: ...

    def retry_index(self) -> IndexResult: ...

    @property
    def checkout(self) -> Paths: ...

    def symbols(self, path_text: str) -> FrozenList[Symbol]: ...

    def dependents(
        self,
        symbol: SymbolId,
        *,
        kinds: Iterable[EdgeKind] | None,
    ) -> FrozenList[Edge]: ...

    def dependencies(
        self,
        symbol: SymbolId,
        *,
        kinds: Iterable[EdgeKind] | None,
    ) -> FrozenList[Edge]: ...

    def impact(
        self,
        symbols: Iterable[SymbolId],
        *,
        depth: int | None,
        inventory: str,
    ) -> Impact: ...

    def diff(self, path_text: str) -> FrozenList[Change]: ...


@final
@record
class AspectItem:
    symbol: str
    aspect: Aspect

    def requested(self) -> SymbolAspect:
        return SymbolAspect(
            symbol=read_symbol_id(self.symbol), aspect=self.aspect
        )


@final
class ServerSettingsError(RuntimeError):
    def __init__(self, invalid: ValueError) -> None:
        super().__init__(f"the MCP server refused its settings: {invalid}")


@final
class MissingAgentError(ValueError):
    def __init__(self) -> None:
        super().__init__(NO_AGENT)


@catching(ValueError)
def _request_meta(context: Context) -> RequestParamsMeta | None:
    return context.request_context.meta


def _progress(context: Context | None) -> IndexProgress | None:
    if context is None:
        return None
    match _request_meta(context):
        case Err():
            return None
        case _:
            pass
    stages = count(1)

    @catching(OSError, BrokenResourceError, ClosedResourceError)
    def notify(message: str) -> None:
        from_thread.run(context.report_progress, next(stages), None, message)

    def send(message: str) -> None:
        match notify(message):
            case Err(error):
                raise CancelledError from error
            case _:
                pass

    return IndexProgress(send=send, check=from_thread.check_cancelled)


def _tool_use(context: Context | None) -> ToolUseId | None:
    if context is None:
        return None
    match _request_meta(context):
        case Ok(meta) if meta is not None and isinstance(
            tool_use := meta.get(TOOL_USE), str
        ):
            return ToolUseId(tool_use)
        case _:
            return None


def _symbol_ids(symbols: Iterable[str]) -> FrozenList[SymbolId]:
    return FrozenList.of(map(read_symbol_id, symbols))


@final
@stateful
class Acting:
    agent: Identity
    librarian: Application

    @property
    def name(self) -> AgentName:
        return name_of(self.agent)


@final
@record
class OutsideRepository:
    cwd: str
    error: str


def _outside(folder: Path) -> OutsideRepository:
    return OutsideRepository(
        cwd=str(folder),
        error=f"librarian works inside a git repository; {folder} is not in one",
    )


def _path(librarian: Application, *, requested: PurePath) -> str:
    return librarian.checkout.relative(requested) or str(requested)


_NO_ITEMS: Final = FrozenList[Never]()


@final
@stateful
class _RequestContext:
    owner: Tools

    def _caller(self, context: Context | None) -> Caller | None:
        match _tool_use(context):
            case None:
                return None
            case tool_use:
                return self.owner.callers.caller(tool_use)

    def _repository(
        self,
        caller: Caller | None,
    ) -> Application | OutsideRepository:
        folder = Path(caller.cwd) if caller is not None else self.owner.start
        folders = FrozenOrderedSet(folder, self.owner.start)
        repositories = map(self.owner.worktree, folders)
        match next(filter(None, repositories), None):
            case None:
                return _outside(folder)
            case found:
                return found

    def _session(self, caller: Caller | None) -> SessionId | None:
        found = caller.agent if caller is not None else self.owner.fallback
        return session_of(found) if found is not None else None

    def _agent(self, agent: str | None, *, caller: Caller | None) -> Identity:
        if agent:
            return Named(name=AgentName(agent), session=self._session(caller))
        match caller:
            case Caller(agent=found):
                return found
            case _ if self.owner.fallback is not None:
                return self.owner.fallback
            case _:
                raise MissingAgentError

    def answer[T](
        self,
        context: Context | None,
        *,
        answer: Callable[[Application], T],
    ) -> T | OutsideRepository:
        match self._repository(self._caller(context)):
            case OutsideRepository() as outside:
                return outside
            case librarian:
                return answer(librarian)

    def act[T](
        self,
        agent: str | None,
        *,
        context: Context | None,
        act: Callable[[Acting], T],
    ) -> T | OutsideRepository:
        caller = self._caller(context)
        match self._repository(caller):
            case OutsideRepository() as outside:
                return outside
            case librarian:
                return act(
                    Acting(
                        agent=self._agent(agent, caller=caller),
                        librarian=librarian,
                    )
                )


@final
@stateful
class IndexTools:
    request: _RequestContext

    def retry_index(
        self,
        *,
        context: Context | None = None,
    ) -> RetryView | OutsideRepository:
        def retry(librarian: Application) -> RetryView:
            match librarian.retry_index():
                case IndexPlan():
                    return RetryView(error=None)
                case failure:
                    return RetryView(error=str(failure))

        with observing(_progress(context)):
            return self.request.answer(context, answer=retry)

    def index_status(
        self,
        *,
        context: Context | None = None,
    ) -> IndexStatus | OutsideRepository:
        def status(librarian: Application) -> IndexStatus:
            return raised(librarian.index_status() > run)

        return self.request.answer(context, answer=status)


@final
@stateful
class Tools:
    callers: Callers
    fallback: Committer | None
    start: Path
    worktree: Callable[[Path], Application | None]

    @property
    def indexing(self) -> IndexTools:
        return IndexTools(request=self._context)

    @property
    def _context(self) -> _RequestContext:
        return _RequestContext(owner=self)

    def claim(
        self,
        writes: ToolItems[AspectItem] = _NO_ITEMS,
        *,
        reads: ToolItems[AspectItem] = _NO_ITEMS,
        intent: str = "",
        agent: str | None = None,
        context: Context | None = None,
    ) -> ClaimView | OutsideRepository:
        with observing(_progress(context)):
            return self._context.act(
                agent,
                context=context,
                act=partial(_claim, writes=writes, reads=reads, intent=intent),
            )

    def renew(
        self,
        agent: str | None = None,
        *,
        context: Context | None = None,
    ) -> Renewed | OutsideRepository:
        def renew_for(acting: Acting) -> Renewed:
            renewed = acting.librarian.renew(acting.name)
            return Renewed(renewed=renewed)

        return self._context.act(
            agent,
            context=context,
            act=renew_for,
        )

    def release(
        self,
        symbols: ToolItems[str] = _NO_ITEMS,
        *,
        agent: str | None = None,
        context: Context | None = None,
    ) -> Released | OutsideRepository:
        def release_for(acting: Acting) -> Released:
            released = acting.librarian.release(
                acting.name, symbols=_symbol_ids(symbols)
            )
            return Released(released=released)

        return self._context.act(
            agent,
            context=context,
            act=release_for,
        )

    def who_owns(
        self,
        target: str,
        *,
        context: Context | None = None,
    ) -> ToolItems[HoldView] | Refused | OutsideRepository:
        return self._context.answer(
            context, answer=partial(_who_owns, target=target)
        )

    def my_holds(
        self,
        agent: str | None = None,
        *,
        context: Context | None = None,
    ) -> ToolItems[HoldView] | OutsideRepository:
        def held_for(acting: Acting) -> ToolItems[HoldView]:
            return hold_views(acting.librarian.held(acting.name))

        return self._context.act(
            agent,
            context=context,
            act=held_for,
        )

    def notices(
        self,
        agent: str | None = None,
        *,
        context: Context | None = None,
    ) -> ToolItems[str] | OutsideRepository:
        def messages_for(acting: Acting) -> ToolItems[str]:
            return FrozenList.of(
                notice.message
                for notice in acting.librarian.notices(acting.name)
            )

        return self._context.act(
            agent,
            context=context,
            act=messages_for,
        )

    def symbols(
        self,
        path: Path,
        *,
        context: Context | None = None,
    ) -> ToolItems[SymbolView] | OutsideRepository:
        def symbols_for(librarian: Application) -> ToolItems[SymbolView]:
            requested = _path(librarian, requested=path)
            return symbol_views(librarian.symbols(requested))

        return self._context.answer(
            context,
            answer=symbols_for,
        )

    def dependents(
        self,
        symbol: str,
        *,
        kinds: ToolItems[EdgeKind] | None = None,
        context: Context | None = None,
    ) -> ToolItems[EdgeView] | OutsideRepository:
        def dependents_for(librarian: Application) -> ToolItems[EdgeView]:
            edges = librarian.dependents(read_symbol_id(symbol), kinds=kinds)
            return edge_views(edges)

        return self._context.answer(
            context,
            answer=dependents_for,
        )

    def dependencies(
        self,
        symbol: str,
        *,
        kinds: ToolItems[EdgeKind] | None = None,
        context: Context | None = None,
    ) -> ToolItems[EdgeView] | OutsideRepository:
        def dependencies_for(librarian: Application) -> ToolItems[EdgeView]:
            edges = librarian.dependencies(read_symbol_id(symbol), kinds=kinds)
            return edge_views(edges)

        return self._context.answer(
            context,
            answer=dependencies_for,
        )

    def impact(
        self,
        symbols: ToolItems[str],
        *,
        depth: int | None = None,
        tests_only: ImpactDetail = ImpactDetail.ALL,
        inventory: str = DEFAULT_INVENTORY,
        context: Context | None = None,
    ) -> ImpactView | OutsideRepository:
        def impact_for(librarian: Application) -> ImpactView:
            impact = librarian.impact(
                _symbol_ids(symbols), depth=depth, inventory=inventory
            )
            return impact_view(impact, view=tests_only)

        return self._context.answer(
            context,
            answer=impact_for,
        )

    def preview(
        self,
        path: Path,
        *,
        context: Context | None = None,
    ) -> ToolItems[str] | OutsideRepository:
        def preview_for(librarian: Application) -> ToolItems[str]:
            return FrozenList.of(
                change_line(change)
                for change in librarian.diff(_path(librarian, requested=path))
            )

        return self._context.answer(
            context,
            answer=preview_for,
        )


def _claim(
    acting: Acting,
    *,
    writes: Iterable[AspectItem],
    reads: Iterable[AspectItem],
    intent: str,
) -> ClaimView:
    request = ClaimRequest(
        writes=FrozenList.of(item.requested() for item in writes),
        reads=FrozenList.of(item.requested() for item in reads),
        intent=Stated(text=intent),
    )
    return claim_view(acting.librarian.claim(acting.agent, request=request))


def _who_owns(
    librarian: Application,
    *,
    target: str,
) -> ToolItems[HoldView] | Refused:
    file_name, separator, qualname = target.partition(ID_SEPARATOR)
    path = PurePath(file_name)
    match parse_owned(
        f"{_path(librarian, requested=path)}{separator}{qualname}"
    ):
        case InvalidSymbolId() | InvalidPath() as refused:
            return Refused(error=f"{refused}; {OWNED_FORM}")
        case owned:
            match librarian.who_owns(owned):
                case InvalidPath() | EnvironmentFailed() as refusal:
                    return Refused(error=str(refusal))
                case holds:
                    return hold_views(holds)


@catching(ValueError)
def _server() -> Server:
    return Server("librarian")


def build_server(
    callers: Callers,
    *,
    fallback: Committer | None,
    start: Path,
    worktree: Callable[[Path], Application | None],
) -> Server:
    match _server():
        case Err(error):
            raise ServerSettingsError(error) from error
        case ready:
            server = ready.value
    tools = Tools(
        callers=callers, fallback=fallback, start=start, worktree=worktree
    )
    server.add_tool(tools.claim, description=CLAIM)
    server.add_tool(tools.indexing.index_status, description=INDEX_STATUS)
    server.add_tool(tools.indexing.retry_index, description=RETRY_INDEX)
    server.add_tool(tools.renew, description=RENEW)
    server.add_tool(tools.release, description=RELEASE)
    server.add_tool(tools.who_owns, description=WHO_OWNS)
    server.add_tool(tools.my_holds, description=MY_HOLDS)
    server.add_tool(tools.notices, description=NOTICES)
    server.add_tool(tools.symbols, description=SYMBOLS)
    server.add_tool(tools.dependents, description=DEPENDENTS)
    server.add_tool(tools.dependencies, description=DEPENDENCIES)
    server.add_tool(tools.impact, description=IMPACT)
    server.add_tool(tools.preview, description=PREVIEW)
    return server
