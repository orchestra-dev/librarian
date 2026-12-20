from enum import Enum, StrEnum, auto
from functools import cache
from hashlib import sha256
from itertools import accumulate, chain, islice
from shlex import join
from typing import Final, NewType, final, override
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

from librarian.core.declarations import BuildAction
from librarian.core.dependency_graph import Execution, KeyInput
from librarian.core.diff import BodyChanged, SignatureChanged, change_label
from librarian.core.edges import Edge, Evidence, of_kinds
from librarian.core.graph import nearest_first
from librarian.core.holds import PositionFact, ReadFact
from librarian.core.inventory import (
    NO_COLLECTION,
    InventoryReport,
    InventoryStatus,
)
from librarian.core.outcomes import NonDeterministic, Observed, Passed
from librarian.core.packages import NO_PACKAGES
from librarian.core.symbols import File, kind_of
from librarian.core.tree import ROOT, RepoPath
from librarian.core.units import InFile, TestCase, Unit
lazy from librarian.core.dependency_graph import (
    Dependency,
    DependencyGraph,
    Node,
)
lazy from librarian.core.diff import Change
lazy from librarian.core.explanations import CheckExplanation, SupportChanges
lazy from librarian.core.graph import Impact
lazy from librarian.core.packages import PackageGraph
lazy from librarian.core.symbols import Symbol, SymbolId

COLLECT_AGAIN: Final = (
    "Save current pytest cases with "
    "`python -m pytest -p librarian.shell.interfaces.inventory --collect-only` "
    "in the project's pytest environment."
)
RUNNER_UNAVAILABLE: Final = (
    "Runner evidence unavailable. Open a snapshot through the check runner "
    "and supply its actual check units to report historical results."
)


MapFile = NewType("MapFile", str)
MapCheckId = NewType("MapCheckId", str)


@final
@record
class MapCheck:
    id: MapCheckId
    name: str
    reason: str
    origin: str
    key: str
    previous_key: str
    previous_result: str
    changed_inputs: FrozenList[str] | None


def _unit_id(unit: Unit) -> MapCheckId:
    return MapCheckId(f"Check {sha256(repr(unit).encode()).hexdigest()}")


def _check_name(unit: Unit) -> str:
    match unit.subject:
        case InFile(file=file):
            named = str(file.path)
        case TestCase(test=test, case=case):
            named = f"{test.id}[{case}]" if case is not None else str(test.id)
        case subject:
            named = type(subject).__name__
    return f"{unit.check.tool.name} · {named}"


def _reuse_reason(
    current: CheckExplanation, previous: CheckExplanation | None
) -> str:
    if previous is not None and current.key == previous.key:
        return "Reuse recorded pass · the key stayed the same"
    return "Reuse recorded pass · this key matches an earlier run"


def _previous_result(previous: CheckExplanation | None) -> str:
    if previous is None:
        return "No previous check supplied"
    match previous.outcome:
        case Observed(outcome=Passed(), commit=commit):
            return f"Previous pass recorded at {commit}"
        case Observed(commit=commit):
            return f"Previous failure recorded at {commit}"
        case NonDeterministic():
            return "Previous observations disagree"
        case _:
            return "No previous result recorded"


def _reason(
    current: CheckExplanation,
    *,
    reusable: Observed | None,
    previous: CheckExplanation | None,
) -> str:
    match current.key:
        case str():
            pass
        case _:
            return f"Run check · {current.key}"
    match current.outcome:
        case Observed(outcome=Passed()) as match:
            return (
                _reuse_reason(current, previous)
                if match == reusable
                else "Run check · the runner has not confirmed reuse of this pass"
            )
        case Observed():
            return "Run check · a matching failure is recorded"
        case NonDeterministic():
            return "Run check · matching observations disagree"
        case _:
            if previous is not None and previous.key != current.key:
                return "Run check · inputs changed and this key has no recorded result"
            return "Run check · no result recorded for this key"


def _changed_input(fact: ReadFact | PositionFact | RepoPath) -> str:
    match fact:
        case ReadFact(target=target, aspect=aspect):
            return f"{target} · {aspect.value}"
        case PositionFact(symbol=symbol):
            return f"{symbol} · position"
        case path:
            return f"{path} · lookup"


def map_check(
    current: CheckExplanation,
    *,
    reusable: Observed | None,
    previous: CheckExplanation | None,
    changes: SupportChanges | None,
) -> MapCheck:
    return MapCheck(
        id=_unit_id(current.unit),
        name=_check_name(current.unit),
        reason=_reason(current, reusable=reusable, previous=previous),
        origin=str(current.outcome.commit)
        if isinstance(current.outcome, Observed)
        else "",
        key=current.key if isinstance(current.key, str) else "",
        previous_key=previous.key
        if previous is not None and isinstance(previous.key, str)
        else "",
        previous_result=_previous_result(previous),
        changed_inputs=FrozenList(
            _changed_input(fact)
            for fact in chain(changes.reads, changes.lookups)
        )
        if changes is not None
        else None,
    )


@final
@record
class MapRelationship:
    consumer: str
    input: str
    kind: str
    aspect: str
    evidence: str
    resolution: str


def _evidence(edge: Dependency) -> str:
    match edge.evidence:
        case Edge(evidence=evidence, kind=kind):
            return f"{evidence.value} · {kind.value}"
        case KeyInput(digest=digest):
            return f"Key input {digest}"
        case Execution(commit=commit, case=case):
            return f"Observed at {commit} {case or ''}"
        case source:
            return source.value


def relationships(graph: DependencyGraph) -> Iterator[MapRelationship]:
    @cache
    def label(node: Node) -> str:
        match node:
            case Unit() as unit:
                return _unit_id(unit)
            case BuildAction(name=name):
                return f"Build {name}"
            case _:
                return str(node)

    yield from (
        MapRelationship(
            consumer=label(edge.consumer),
            input=label(edge.input),
            kind=edge.kind.value,
            aspect=edge.aspect.value if edge.aspect is not None else "",
            evidence=_evidence(edge),
            resolution=edge.resolution.value,
        )
        for edge in graph.edges
    )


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
    relationships: FrozenList[MapRelationship] = FrozenList()
    limitations: FrozenList[str] = FrozenList()
    changed_files: FrozenList[MapFile] = FrozenList()
    verification: FrozenList[str] = FrozenList((RUNNER_UNAVAILABLE,))
    checks: FrozenList[MapCheck] = FrozenList()
    files: FrozenList[RepoPath] = FrozenList()
    packages: PackageGraph = NO_PACKAGES


@final
@record
class NoMergeBase:
    revision: str

    @override
    def __str__(self) -> str:
        return f"HEAD shares no history with {self.revision!r}"


MapGroupId = NewType("MapGroupId", str)
MapSymbolId = NewType("MapSymbolId", str)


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
class MapPackage:
    name: str
    root: str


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
    relationships: FrozenList[MapRelationship] = FrozenList()
    limitations: FrozenList[str] = FrozenList()
    changed_files: FrozenList[MapFile] = FrozenList()
    verification: FrozenList[str] = FrozenList((RUNNER_UNAVAILABLE,))
    checks: FrozenList[MapCheck] = FrozenList()
    packages: FrozenList[MapPackage] = FrozenList()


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
    files = FrozenOrderedSet((
        *codemap.files,
        *(symbol.id.path for symbol in symbols),
    ))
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
        relationships=codemap.relationships,
        limitations=codemap.limitations,
        changed_files=codemap.changed_files,
        verification=codemap.verification,
        checks=codemap.checks,
        packages=FrozenList(
            MapPackage(name=package.name, root=str(package.root.path))
            for package in codemap.packages.packages.values()
        ),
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
        f" Cases {report.case_count} · Function units {report.function_count} · Unmapped {report.unmapped_count}."
        if report.status in {InventoryStatus.COMPLETE, InventoryStatus.PARTIAL}
        else ""
    )
    invocation = report.invocation
    if not invocation.directory:
        return f"{status}{counts}\n"
    selection = _code(join(invocation.arguments))
    directory = _code(invocation.directory)
    version = _code(invocation.version)
    return f"{status}{counts}\n\nSelection from {directory} (pytest {version}) · {selection}\n"


KEY_PREFIX: Final = 12
INPUT_EXAMPLES: Final = 3


def _check_evidence(check: MapCheck) -> Iterator[str]:
    yield check.name
    yield check.reason
    yield check.origin
    yield check.previous_result
    if check.previous_key and check.previous_key != check.key:
        yield f"Previous key {check.previous_key[:KEY_PREFIX]}"
    if check.key:
        yield f"Key {check.key[:KEY_PREFIX]}"
    match check.changed_inputs:
        case None:
            yield "Input comparison unavailable"
        case changed:
            yield from islice(changed, INPUT_EXAMPLES)
            if len(changed) > INPUT_EXAMPLES:
                yield f"{len(changed) - INPUT_EXAMPLES} more changed inputs in the HTML map"


def summary(codemap: CodeMap) -> str:
    header = f"## {title(codemap.base)}\n\n{_counts(codemap)}"
    report = codemap.impact.collection
    collected = (
        header
        + _collection(report)
        + (
            f"\n{COLLECT_AGAIN}\n"
            if report.status is not InventoryStatus.COMPLETE
            else ""
        )
        + "".join(f"\n{message}\n" for message in codemap.verification)
        + "".join(f"\n{_code(limit)}\n" for limit in codemap.limitations)
        + (
            _section(
                "Check evidence",
                entries=(
                    " · ".join(
                        _code(field)
                        for field in _check_evidence(check)
                        if field
                    )
                    for check in codemap.checks
                ),
            )
            if codemap.checks
            else ""
        )
    )
    match codemap.base:
        case None:
            return collected
        case _:
            return collected + _impact(codemap)
