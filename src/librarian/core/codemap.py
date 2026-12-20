from enum import Enum, StrEnum, auto
from itertools import accumulate, chain, islice
from shlex import join
from typing import NewType, final, override
lazy from collections.abc import Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
    grouped,
)
from std.record import record
lazy from std.collections import OrderedSet

from librarian.core.diff import BodyChanged, SignatureChanged, change_label
from librarian.core.edges import Evidence, of_kinds
from librarian.core.graph import nearest_first
from librarian.core.inventory import (
    NO_COLLECTION,
    InventoryReport,
    InventoryStatus,
)
from librarian.core.symbols import File, kind_of
from librarian.core.tree import ROOT, RepoPath
lazy from librarian.core.diff import Change
lazy from librarian.core.edges import Edge
lazy from librarian.core.graph import Impact
lazy from librarian.core.symbols import Symbol, SymbolId


@final
@record
class CodeMap:
    base: str | None
    symbols: FrozenList[Symbol]
    edges: FrozenList[Edge]
    changes: FrozenList[Change]
    impact: Impact
    unmapped: FrozenList[str] = FrozenList()
    test_units: FrozenOrderedDict[SymbolId, FrozenList[str]] = (
        FrozenOrderedDict()
    )
    candidates: FrozenOrderedSet[SymbolId] = FrozenOrderedSet()


@final
@record
class NoMergeBase:
    revision: str

    @override
    def __str__(self) -> str:
        return f"HEAD shares no history with {self.revision!r}"


MapGroupId = NewType("MapGroupId", str)
MapSymbolId = NewType("MapSymbolId", str)
MapFile = NewType("MapFile", str)


class MapRole(StrEnum):
    CODE = auto()
    CONFIRMED_TEST = auto()
    TEST_CANDIDATE = auto()


class MapLink(Enum):
    EXACT = auto()
    NAMED = auto()


@final
@record
class MapGroup:
    id: MapGroupId
    name: str
    parent: MapGroupId | None


@final
@record
class MapSymbol:
    id: MapSymbolId
    name: str
    file: MapFile
    kind: str
    role: MapRole

    cases: FrozenList[str] = FrozenList()


@final
@record
class MapEdge:
    src: str
    dst: str
    kind: str
    link: MapLink

    @property
    def exact(self) -> bool:
        return self.link is MapLink.EXACT


@final
@record
class MapChange:
    symbol: str
    kind: str


@final
@record
class MapHop:
    symbol: str
    hops: int


@final
@record
class MapData:
    base: str | None
    groups: FrozenList[MapGroup]
    symbols: FrozenList[MapSymbol]
    edges: FrozenList[MapEdge]
    changes: FrozenList[MapChange]
    dependents: FrozenList[MapHop]
    tests: FrozenList[str]
    unmapped: FrozenList[str] = FrozenList()
    candidates: FrozenList[str] = FrozenList()
    collection: InventoryReport = NO_COLLECTION


def _group(path: RepoPath) -> MapGroup:
    parent = MapGroupId(str(path.parent)) if path.parent != ROOT else None
    return MapGroup(
        id=MapGroupId(str(path)), name=path.name or "", parent=parent
    )


def groups(files: OrderedSet[RepoPath]) -> FrozenList[MapGroup]:
    directories = FrozenOrderedSet(
        directory
        for file in files
        for directory in islice(
            accumulate(file.parent.parts, RepoPath.child, initial=ROOT), 1, None
        )
    )
    return FrozenList(map(_group, chain(sorted(directories, key=str), files)))


def _file_order(symbol: Symbol) -> tuple[str, str]:
    return str(symbol.id.path), str(symbol.id.qualname)


def code_symbols(symbols: Iterable[Symbol]) -> FrozenList[Symbol]:
    code = (symbol for symbol in symbols if not isinstance(symbol, File))
    return FrozenList(sorted(code, key=_file_order))


def _source(edge: Edge) -> SymbolId:
    return edge.src


def code_edges(
    symbols: Iterable[Symbol],
    *,
    edges: Iterable[Edge],
) -> Iterator[Edge]:
    outgoing = grouped(edges, by=_source)
    return (
        edge
        for symbol in symbols
        if (found := outgoing.get(symbol.id)) is not None
        for edge in of_kinds(found, kinds=None)
    )


def _role(symbol: SymbolId, *, codemap: CodeMap) -> MapRole:
    if symbol in codemap.test_units:
        return MapRole.CONFIRMED_TEST
    return (
        MapRole.TEST_CANDIDATE if symbol in codemap.candidates else MapRole.CODE
    )


def _symbols(codemap: CodeMap) -> Iterator[MapSymbol]:
    return (
        MapSymbol(
            id=MapSymbolId(str(symbol.id)),
            name=str(symbol.id.qualname),
            file=MapFile(str(symbol.id.path)),
            kind=kind_of(symbol).value,
            role=_role(symbol.id, codemap=codemap),
            cases=codemap.test_units.get(symbol.id, FrozenList()),
        )
        for symbol in codemap.symbols
    )


def _drawn(edge: Edge, *, present: OrderedSet[SymbolId]) -> bool:
    return edge.src != edge.dst and edge.src in present and edge.dst in present


def drawn_edges(
    symbols: OrderedSequence[Symbol],
    *,
    edges: OrderedSequence[Edge],
) -> OrderedSet[Edge]:
    present = FrozenOrderedSet(symbol.id for symbol in symbols)
    return FrozenOrderedSet(
        edge for edge in edges if _drawn(edge, present=present)
    )


def _by_distance(impact: Impact) -> FrozenList[tuple[SymbolId, int]]:
    return nearest_first(impact.reach)


def map_edges(edges: OrderedSet[Edge]) -> Iterator[MapEdge]:
    return (
        MapEdge(
            src=str(edge.src),
            dst=str(edge.dst),
            kind=edge.kind.value,
            link=MapLink.EXACT
            if edge.evidence is Evidence.SCIP
            else MapLink.NAMED,
        )
        for edge in edges
    )


def _dependents(impact: Impact) -> Iterator[MapHop]:
    return (
        MapHop(symbol=str(sid), hops=hops) for sid, hops in _by_distance(impact)
    )


def map_data(codemap: CodeMap) -> MapData:
    symbols = codemap.symbols
    files = FrozenOrderedSet(symbol.id.path for symbol in symbols)
    return MapData(
        base=codemap.base,
        groups=groups(files),
        symbols=FrozenList(_symbols(codemap)),
        edges=FrozenList(map_edges(drawn_edges(symbols, edges=codemap.edges))),
        changes=FrozenList(
            MapChange(symbol=str(change.symbol_id), kind=change_label(change))
            for change in codemap.changes
        ),
        dependents=FrozenList(_dependents(codemap.impact)),
        tests=FrozenList(str(test) for test in codemap.impact.tests),
        unmapped=codemap.unmapped,
        candidates=FrozenList(map(str, codemap.impact.candidates)),
        collection=codemap.impact.collection,
    )


def title(base: str | None) -> str:
    match base:
        case None:
            return "Codebase map"
        case revision:
            return f"Codebase map: changes since {revision}"


def _code(text: str) -> str:
    return f"`{' '.join(text.replace('`', '').splitlines())}`"


def _section(title: str, *, entries: Iterable[str]) -> str:
    listed = "".join(f"- {entry}\n" for entry in entries) or "None.\n"
    return f"\n### {title}\n\n{listed}"


def _changed(change: Change) -> str:
    match change:
        case SignatureChanged():
            return f"{_code(str(change.symbol_id))}: signature changed"
        case BodyChanged():
            return f"{_code(str(change.symbol_id))}: body changed"
        case _:
            return f"{_code(str(change.symbol_id))}: {change_label(change)}"


def _hop(symbol_id: SymbolId, *, hops: int) -> str:
    return f"{_code(str(symbol_id))} at distance {hops}"


def _counts(codemap: CodeMap) -> str:
    symbols = codemap.symbols
    files = FrozenOrderedSet(symbol.id.path for symbol in symbols)
    edges = drawn_edges(symbols, edges=codemap.edges)
    return (
        f"{len(symbols)} symbols in {len(files)} files, {len(edges)} edges.\n"
    )


def _unmapped(paths: OrderedSequence[str]) -> str:
    if not paths:
        return ""
    files = _section(
        "Changed files outside the symbol graph",
        entries=FrozenList(map(_code, paths)),
    )
    return (
        files
        + "\nThese files can change check keys even when no symbol changes.\n"
    )


def _impact(codemap: CodeMap) -> str:
    impact = codemap.impact
    reach = _by_distance(impact)
    return "".join((
        _section(
            "Changed symbols",
            entries=FrozenList(map(_changed, codemap.changes)),
        ),
        _section(
            "Dependents",
            entries=FrozenList(
                _hop(symbol_id, hops=hops) for symbol_id, hops in reach
            ),
        ),
        _section(
            "Confirmed tests linked to changed symbols",
            entries=FrozenList(
                f"{_code(str(test))} ({len(cases)} cases)"
                for test, cases in impact.tests.items()
            ),
        ),
        _section(
            "Test candidates linked to changed symbols",
            entries=FrozenList(_code(str(test)) for test in impact.candidates),
        ),
        _unmapped(codemap.unmapped),
    ))


def _collection(report: InventoryReport) -> str:
    status = f"\nPytest collection {report.status.value}."
    counts = (
        f" {report.case_count} cases, {report.function_count} function units, {report.unmapped_count} unmapped cases."
        if report.status in {InventoryStatus.COMPLETE, InventoryStatus.PARTIAL}
        else ""
    )
    invocation = report.invocation
    if not invocation.directory:
        return f"{status}{counts}\n"
    command = _code(join(("pytest", *invocation.arguments)))
    directory = _code(invocation.directory)
    version = _code(invocation.version)
    return (
        f"{status}{counts}\n\n{command} from {directory} (pytest {version}).\n"
    )


def summary(codemap: CodeMap) -> str:
    header = f"## {title(codemap.base)}\n\n{_counts(codemap)}"
    collected = header + _collection(codemap.impact.collection)
    match codemap.base:
        case None:
            return collected
        case _:
            return collected + _impact(codemap)
