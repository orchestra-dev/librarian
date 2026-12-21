from enum import Enum
from functools import partial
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

from pydantic import (
    BeforeValidator,
    PlainSerializer,
    TypeAdapter,
    ValidationError,
)
from std.collections import (
    FrozenList,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.record import record, stateful
from std.result import Err, Ok, catching
lazy from mcp.server.mcpserver import Context, MCPServer
lazy from mcp_types import RequestParamsMeta

from librarian.core.agents import Named, ToolUseId, name_of, session_of
from librarian.core.claims import (
    ClaimResult,
    Edit,
    Reading,
    Terms,
    UnknownSymbol,
    describe,
    parse_owned,
    target_subject,
)
from librarian.core.diff import change_line
from librarian.core.edges import Evidence
from librarian.core.graph import nearest_first
from librarian.core.holds import Aspect, Stated
from librarian.core.inventory import DEFAULT_INVENTORY
from librarian.core.symbols import (
    ID_SEPARATOR,
    InvalidSymbolId,
    declarations,
    kind_of,
)
from librarian.core.tree import InvalidPath
from librarian.core.writes import Caller
from librarian.shell.wire import (
    InputItems,
    Listed,
    WireIntent,
    read_symbol_id,
    wire_intent,
)
lazy from librarian.core.agents import Committer, Identity, SessionId
lazy from librarian.core.check import Decision
lazy from librarian.core.claims import Held, Owned, Target
lazy from librarian.core.codemap import CodeMap, NoMergeBase
lazy from librarian.core.diff import Change
lazy from librarian.core.edges import Edge, EdgeKind
lazy from librarian.core.graph import Impact
lazy from librarian.core.holds import AgentName
lazy from librarian.core.indexers import IndexPlan
lazy from librarian.core.inventory import InventoryReport
lazy from librarian.core.notices import Notice
lazy from librarian.core.symbols import Symbol, SymbolId
lazy from librarian.shell.application import Notification

TOOL_USE: Final = "claudecode/toolUseId"
NO_AGENT: Final = "pass agent, set LIBRARIAN_AGENT or run under Claude Code"

CLAIM: Final = 'Claim what you will edit before editing it. All of it is granted or none. writes: [{"symbol": "path/to/file.py::Class.method", "aspect": "body|signature|members"}]. Use "body" to change internals, "signature" to change or remove a contract, "members" on a scope ("path::" or a class) to add symbols to it. Librarian reads the signatures of what your writes use. List in reads any other symbol you rely on, with the aspect you rely on: [{"symbol": "path/to/file.py::price", "aspect": "signature|body"}]. Read a function you call as "signature": a change to its internals then does not notify you. Read "body" only when you rely on how it works, and "path::" for a whole file. Name a config setting by its key path in its file, such as "pyproject.toml::tool.ruff"; it has one aspect, its value, and a write to it clashes with any write or read of a setting above or below it. State your intent: other agents see it on conflict.'
RENEW: Final = "Extend the holds you claimed. Call every few minutes while you work. Holds the write hook took for your edits are not extended: they expire on their own."
RELEASE: Final = (
    "Release your holds on the given symbols, or all of them when you finish."
)
WHO_OWNS: Final = "Which holds write or read a symbol, or any symbol in a file, by whom and why. Pass a symbol id (path/to/file.py::Class.method) or a file path (path/to/file.py)."
OWNED_FORM: Final = "expected a file path such as 'src/pkg/mod.py' or a symbol id such as 'src/pkg/mod.py::Class.method'"
MY_HOLDS: Final = "Everything you currently hold."
NOTICES: Final = (
    "Changes by other agents to code your holds read. Check before finishing."
)
SYMBOLS: Final = (
    "List the symbols in a file with their ids, kinds and line ranges."
)
DEPENDENTS: Final = "List direct users of a symbol and the kind of each reference. The exact flag marks SCIP edges. Other edges include name matches and fixture links."
DEPENDENCIES: Final = (
    "List the symbols this symbol uses directly and the kind of each reference."
)
IMPACT: Final = "Follow symbol references back to dependents, confirmed tests and test candidates. The collection report describes the saved pytest invocation. Check keys also account for inputs such as data and configuration."
PREVIEW: Final = (
    "Symbol-level diff of a file against HEAD: what you would need to hold."
)


class AspectView(TypedDict, closed=True):
    symbol: str
    aspect: str


class HoldView(TypedDict, closed=True):
    id: int
    agent: str
    writes: Listed[AspectView]
    reads: Listed[AspectView]
    intent: WireIntent
    base: str | None
    expires_at: float


class ClaimView(TypedDict, closed=True):
    ok: bool
    granted: Listed[HoldView]
    conflicts: Listed[str]
    error: str | None
    tests: Listed[str]
    unlinked: str | None


class Refused(TypedDict, closed=True):
    error: str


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
    cases: Listed[str]


class ImpactView(TypedDict, closed=True):
    affected: NotRequired[Listed[Hop]]
    tests: Listed[TestView]
    candidates: Listed[str]
    collection: InventoryReport


def _aspect_view(target: Target, *, aspect: Aspect) -> AspectView:
    return AspectView(symbol=str(target_subject(target)), aspect=aspect.value)


def hold_views(holds: Iterable[Held]) -> Listed[HoldView]:
    return FrozenList(
        HoldView(
            id=held.id,
            agent=held.agent,
            writes=FrozenList(
                _aspect_view(edit.target, aspect=edit.aspect)
                for edit in held.terms.edits
            ),
            reads=FrozenList(
                _aspect_view(reading.target, aspect=reading.aspect)
                for reading in held.terms.reads
            ),
            intent=wire_intent(held.terms.intent),
            base=held.base,
            expires_at=held.expires_at,
        )
        for held in holds
    )


def claim_view(result: ClaimResult) -> ClaimView:
    return ClaimView(
        ok=result.ok,
        granted=hold_views(result.granted),
        conflicts=FrozenList(map(describe, result.conflicts)),
        error=result.error,
        tests=FrozenList(map(str, result.tests)),
        unlinked=f"{result.unlinked}; holds see no package edges"
        if result.unlinked is not None
        else None,
    )


def symbol_views(symbols: OrderedSequence[Symbol]) -> Listed[SymbolView]:
    return FrozenList(
        SymbolView(
            id=str(symbol.id),
            kind=kind_of(symbol).value,
            lines=(symbol.span.start.line, symbol.span.end.line),
        )
        for symbol in declarations(symbols)
    )


def edge_views(edges: Iterable[Edge]) -> Listed[EdgeView]:
    return FrozenList(
        EdgeView(
            src=str(edge.src),
            dst=str(edge.dst),
            kind=edge.kind.value,
            exact=edge.evidence is Evidence.SCIP,
        )
        for edge in edges
    )


class ImpactDetail(Enum):
    ALL = False
    TESTS = True


def impact_view(impact: Impact, *, view: ImpactDetail) -> ImpactView:
    tests = FrozenList(
        TestView(symbol=str(test), cases=cases)
        for test, cases in impact.tests.items()
    )
    candidates = FrozenList(map(str, impact.candidates))
    if view is ImpactDetail.TESTS:
        return ImpactView(
            tests=tests, candidates=candidates, collection=impact.collection
        )
    return ImpactView(
        affected=FrozenList(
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


class Application(Protocol):
    def build_index(self) -> IndexPlan: ...

    @property
    def checkout(self) -> Paths: ...

    def resolve(
        self, symbols: Iterable[SymbolId]
    ) -> OrderedMapping[SymbolId, Target] | UnknownSymbol | InvalidPath: ...

    def claim(self, agent: Identity, *, terms: Terms) -> ClaimResult: ...

    def renew(self, agent: AgentName) -> int: ...

    def release(
        self, agent: AgentName, *, symbols: Iterable[SymbolId]
    ) -> int: ...

    def held(self, agent: AgentName) -> OrderedSequence[Held]: ...

    def who_owns(self, owned: Owned) -> OrderedSequence[Held]: ...

    def notices(self, agent: AgentName) -> FrozenList[Notice]: ...

    def symbols(self, path: str) -> FrozenList[Symbol]: ...

    def dependents(
        self, symbol: SymbolId, *, kinds: Iterable[EdgeKind] | None
    ) -> FrozenList[Edge]: ...

    def dependencies(
        self, symbol: SymbolId, *, kinds: Iterable[EdgeKind] | None
    ) -> FrozenList[Edge]: ...

    def impact(
        self, symbols: Iterable[SymbolId], *, depth: int | None, inventory: str
    ) -> Impact: ...

    def diff(self, path: str) -> FrozenList[Change]: ...

    def gate(
        self, committer: Identity, *, notify: Notification
    ) -> Decision: ...

    def codemap(
        self, base: str | None, *, inventory: str
    ) -> CodeMap | NoMergeBase: ...


@final
@record
class AspectItem:
    symbol: str
    aspect: Aspect


@final
class ServerSettingsError(RuntimeError):
    def __init__(self, invalid: ValidationError) -> None:
        super().__init__(f"the MCP server refused its settings: {invalid}")


@final
class MissingAgentError(ValueError):
    def __init__(self) -> None:
        super().__init__(NO_AGENT)


@catching(ValueError)
def _request_meta(context: Context) -> RequestParamsMeta | None:
    return context.request_context.meta


def _tool_use(context: Context | None) -> ToolUseId | None:
    if context is None:
        return None
    found = _request_meta(context)
    if not isinstance(found, Ok) or found.value is None:
        return None
    match found.value.get(TOOL_USE):
        case str() as tool_use:
            return ToolUseId(tool_use)
        case _:
            return None


@final
@stateful
class Acting:
    agent: Identity
    librarian: Application

    @property
    def name(self) -> AgentName:
        return name_of(self.agent)

    def resolve(
        self, symbols: Iterable[str]
    ) -> OrderedMapping[SymbolId, Target] | UnknownSymbol | InvalidPath:
        return self.librarian.resolve(FrozenList(map(read_symbol_id, symbols)))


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


def _path(librarian: Application, *, path: str) -> str:
    requested = PurePath(path)
    return librarian.checkout.relative(requested) or str(requested)


_BOOLEAN: Final = TypeAdapter(bool)
_NO_ITEMS: Final = FrozenList[Never]()


def _detail(value: object) -> ImpactDetail:
    if isinstance(value, ImpactDetail):
        return value
    return (
        ImpactDetail.TESTS
        if _BOOLEAN.validate_python(value)
        else ImpactDetail.ALL
    )


def _tests_only(view: ImpactDetail) -> bool:
    return view is ImpactDetail.TESTS


type TestsOnly = Annotated[
    ImpactDetail,
    BeforeValidator(_detail, json_schema_input_type=bool),
    PlainSerializer(_tests_only, return_type=bool),
]


@final
@stateful
class Tools:
    callers: Callers
    fallback: Committer | None
    start: Path
    worktree: Callable[[Path], Application | None]

    def _caller(self, context: Context | None) -> Caller | None:
        match _tool_use(context):
            case None:
                return None
            case tool_use:
                return self.callers.caller(tool_use)

    def _repository(
        self, caller: Caller | None
    ) -> Application | OutsideRepository:
        folder = Path(caller.cwd) if caller is not None else self.start
        folders = FrozenOrderedSet((folder, self.start))
        match next(filter(None, map(self.worktree, folders)), None):
            case None:
                return _outside(folder)
            case found:
                return found

    def _session(self, caller: Caller | None) -> SessionId | None:
        found = caller.agent if caller is not None else self.fallback
        return session_of(found) if found is not None else None

    def _agent(self, agent: str | None, *, caller: Caller | None) -> Identity:
        if agent:
            return Named(name=AgentName(agent), session=self._session(caller))
        match caller:
            case Caller(agent=found):
                return found
            case _ if self.fallback is not None:
                return self.fallback
            case _:
                raise MissingAgentError

    def _answer[T](
        self, context: Context | None, *, answer: Callable[[Application], T]
    ) -> T | OutsideRepository:
        match self._repository(self._caller(context)):
            case OutsideRepository() as outside:
                return outside
            case librarian:
                return answer(librarian)

    def _act[T](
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

    def claim(
        self,
        writes: InputItems[AspectItem] = _NO_ITEMS,
        *,
        reads: InputItems[AspectItem] = _NO_ITEMS,
        intent: str = "",
        agent: str | None = None,
        context: Context | None = None,
    ) -> ClaimView | OutsideRepository:
        return self._act(
            agent,
            context=context,
            act=partial(_claim, writes=writes, reads=reads, intent=intent),
        )

    def renew(
        self, agent: str | None = None, *, context: Context | None = None
    ) -> Renewed | OutsideRepository:
        def renew_for(acting: Acting) -> Renewed:
            return Renewed(renewed=acting.librarian.renew(acting.name))

        return self._act(
            agent,
            context=context,
            act=renew_for,
        )

    def release(
        self,
        symbols: InputItems[str] = _NO_ITEMS,
        *,
        agent: str | None = None,
        context: Context | None = None,
    ) -> Released | OutsideRepository:
        def release_for(acting: Acting) -> Released:
            return Released(
                released=acting.librarian.release(
                    acting.name,
                    symbols=FrozenList(map(read_symbol_id, symbols)),
                )
            )

        return self._act(
            agent,
            context=context,
            act=release_for,
        )

    def who_owns(
        self, target: str, *, context: Context | None = None
    ) -> Listed[HoldView] | Refused | OutsideRepository:
        return self._answer(context, answer=partial(_who_owns, target=target))

    def my_holds(
        self, agent: str | None = None, *, context: Context | None = None
    ) -> Listed[HoldView] | OutsideRepository:
        def held_for(acting: Acting) -> Listed[HoldView]:
            return hold_views(acting.librarian.held(acting.name))

        return self._act(
            agent,
            context=context,
            act=held_for,
        )

    def notices(
        self, agent: str | None = None, *, context: Context | None = None
    ) -> Listed[str] | OutsideRepository:
        def messages_for(acting: Acting) -> Listed[str]:
            return FrozenList(
                notice.message
                for notice in acting.librarian.notices(acting.name)
            )

        return self._act(
            agent,
            context=context,
            act=messages_for,
        )

    def symbols(
        self, path: str, *, context: Context | None = None
    ) -> Listed[SymbolView] | OutsideRepository:
        def symbols_for(librarian: Application) -> Listed[SymbolView]:
            return symbol_views(librarian.symbols(_path(librarian, path=path)))

        return self._answer(
            context,
            answer=symbols_for,
        )

    def dependents(
        self,
        symbol: str,
        *,
        kinds: InputItems[EdgeKind] | None = None,
        context: Context | None = None,
    ) -> Listed[EdgeView] | OutsideRepository:
        def dependents_for(librarian: Application) -> Listed[EdgeView]:
            return edge_views(
                librarian.dependents(read_symbol_id(symbol), kinds=kinds)
            )

        return self._answer(
            context,
            answer=dependents_for,
        )

    def dependencies(
        self,
        symbol: str,
        *,
        kinds: InputItems[EdgeKind] | None = None,
        context: Context | None = None,
    ) -> Listed[EdgeView] | OutsideRepository:
        def dependencies_for(librarian: Application) -> Listed[EdgeView]:
            return edge_views(
                librarian.dependencies(read_symbol_id(symbol), kinds=kinds)
            )

        return self._answer(
            context,
            answer=dependencies_for,
        )

    def impact(
        self,
        symbols: InputItems[str],
        *,
        depth: int | None = None,
        tests_only: TestsOnly = ImpactDetail.ALL,
        inventory: str = DEFAULT_INVENTORY,
        context: Context | None = None,
    ) -> ImpactView | OutsideRepository:
        def impact_for(librarian: Application) -> ImpactView:
            return impact_view(
                librarian.impact(
                    FrozenList(map(read_symbol_id, symbols)),
                    depth=depth,
                    inventory=inventory,
                ),
                view=_detail(tests_only),
            )

        return self._answer(
            context,
            answer=impact_for,
        )

    def preview(
        self, path: str, *, context: Context | None = None
    ) -> Listed[str] | OutsideRepository:
        def preview_for(librarian: Application) -> Listed[str]:
            return FrozenList(
                change_line(change)
                for change in librarian.diff(_path(librarian, path=path))
            )

        return self._answer(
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
    match acting.resolve(FrozenList(item.symbol for item in (*writes, *reads))):
        case UnknownSymbol() | InvalidPath() as refused:
            return claim_view(
                ClaimResult(
                    granted=FrozenList(),
                    conflicts=FrozenList(),
                    error=str(refused),
                )
            )
        case targets:
            terms = Terms(
                edits=FrozenOrderedSet(
                    Edit(target=target, aspect=item.aspect)
                    for item in writes
                    if (target := targets.get(read_symbol_id(item.symbol)))
                    is not None
                ),
                reads=FrozenList(
                    Reading(target=target, aspect=item.aspect)
                    for item in reads
                    if (target := targets.get(read_symbol_id(item.symbol)))
                    is not None
                ),
                intent=Stated(text=intent),
            )
            return claim_view(acting.librarian.claim(acting.agent, terms=terms))


def _who_owns(
    librarian: Application, *, target: str
) -> Listed[HoldView] | Refused:
    path, separator, qualname = target.partition(ID_SEPARATOR)
    match parse_owned(f"{_path(librarian, path=path)}{separator}{qualname}"):
        case InvalidSymbolId() | InvalidPath() as refused:
            return Refused(error=f"{refused}; {OWNED_FORM}")
        case owned:
            return hold_views(librarian.who_owns(owned))


@catching(ValidationError)
def _server() -> MCPServer:
    return MCPServer("librarian")


def build_server(
    callers: Callers,
    *,
    fallback: Committer | None,
    start: Path,
    worktree: Callable[[Path], Application | None],
) -> MCPServer:
    ready = _server()
    if isinstance(ready, Err):
        raise ServerSettingsError(ready.error) from ready.error
    server = ready.value
    tools = Tools(
        callers=callers, fallback=fallback, start=start, worktree=worktree
    )
    server.add_tool(tools.claim, description=CLAIM)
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
