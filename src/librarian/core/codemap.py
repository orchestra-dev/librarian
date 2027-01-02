from enum import StrEnum, auto
from functools import cache
from hashlib import sha256
from itertools import accumulate, chain, islice
from shlex import join
from typing import Final, NewType, assert_never, final, override
lazy from collections.abc import Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)
from std.record import amend, record, to
lazy from std.collections import OrderedMapping, OrderedSet

from librarian.core import outcomes
from librarian.core.declarations import BuildAction
from librarian.core.dependency_graph import (
    Execution,
    KeyInput,
    LookupLink,
    check_edges,
    locations,
)
from librarian.core.diff import BodyChanged, SignatureChanged, change_label
from librarian.core.edges import Edge
from librarian.core.explanations import (
    CandidateEvidence,
    KillEvidence,
    MutationEvidence,
)
from librarian.core.graph import Impact, nearest_first
from librarian.core.holds import PositionFact, ReadFact
from librarian.core.inventory import (
    NO_COLLECTION,
    InventoryReport,
    InventoryStatus,
)
from librarian.core.mutants import Killed, Survived
from librarian.core.outcomes import NonDeterministic, Observed, Passed
from librarian.core.packages import NO_PACKAGES
from librarian.core.symbols import File, kind_of
from librarian.core.tree import ROOT, RepoPath
from librarian.core.units import (
    InFile,
    InPart,
    Mutant,
    Mutation,
    NamedTest,
    TestCase,
    Unit,
    Whole,
)
lazy from librarian.core.dependency_graph import (
    Dependency,
    DependencyGraph,
    Node,
)
lazy from librarian.core.diff import Change
lazy from librarian.core.explanations import (
    CheckExplanation,
    Explaining,
    SupportChanges,
)
lazy from librarian.core.measures import Counts
lazy from librarian.core.mutants import Kept
lazy from librarian.core.packages import PackageGraph
lazy from librarian.core.scip import IndexerPin
lazy from librarian.core.symbols import Symbol, SymbolId
lazy from librarian.core.units import Check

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
        case InPart(part=part):
            named = str(part.path)
        case NamedTest(file=file, name=name):
            named = f"{file.path}::{name}" if name else str(file.path)
        case Mutant(
            symbol=symbol,
            mutation=Mutation(change=change, occurrence=occurrence),
        ):
            named = f"{symbol.id} · {change.replaced} → {change.replacement} (#{occurrence + 1})"
        case Mutant(symbol=symbol):
            named = str(symbol.id)
        case Whole():
            named = "repository"
        case _:
            assert_never(unit.subject)
    return f"{unit.check.tool.name} · {named}"


def _reuse_reason(
    current: CheckExplanation,
    previous: CheckExplanation | None,
) -> str:
    if previous is not None and current.key == previous.key:
        return "Reuse recorded pass · the key stayed the same"
    return "Reuse recorded pass · this key matches an earlier run"


def _mutation_result(mutation: MutationEvidence) -> str:
    match mutation.kept:
        case Killed(by=test):
            return f"mutation killed by {_check_name(test)}"
        case Survived():
            return (
                f"mutation survived all {len(mutation.candidates)} candidates"
            )
        case None:
            if any(
                test.rejection is not None
                for test in mutation.candidates.values()
            ):
                return "the file audit rejected a candidate"
            return "no consistent mutation result for these candidates"


def _origin(explanation: CheckExplanation) -> str:
    match explanation.mutation:
        case MutationEvidence(kept=Killed(by=test), candidates=candidates):
            match candidates.get(test):
                case CandidateEvidence(
                    kill=KillEvidence(outcome=Observed(commit=commit))
                ):
                    return str(commit)
                case _:
                    return ""
        case MutationEvidence(kept=None):
            return ""
        case _:
            return (
                str(explanation.outcome.commit)
                if isinstance(explanation.outcome, Observed)
                else ""
            )


def _previous_result(previous: CheckExplanation | None) -> str:
    if previous is None:
        return "No previous check supplied"
    if previous.mutation is not None:
        origin = _origin(previous)
        recorded = f" at {origin}" if origin else ""
        return (
            f"Previous result · {_mutation_result(previous.mutation)}{recorded}"
        )
    match previous.outcome:
        case Observed(outcome=Passed(), commit=commit):
            return f"Previous pass recorded at {commit}"
        case Observed(commit=commit):
            return f"Previous failure recorded at {commit}"
        case NonDeterministic():
            return "Previous observations disagree"
        case _:
            return "No previous result recorded"


def _restriction(current: CheckExplanation) -> str:
    match current.key:
        case str():
            pass
        case _:
            return f"Run check · {current.key}"
    if current.rejection is not None:
        return "Run check · the pytest file audit rejected this key"
    if current.execution is not None:
        return f"Run check · {current.execution}"
    return ""


def _reason(
    current: CheckExplanation,
    *,
    reusable: Observed | Kept | None,
    previous: CheckExplanation | None,
) -> str:
    refusal = _restriction(current)
    match current.mutation:
        case None:
            return refusal or _ordinary_reason(
                current, reusable=reusable, previous=previous
            )
        case mutation:
            result = _mutation_result(mutation)
            if refusal:
                return f"{refusal} · {result}"
            if mutation.kept is None:
                return f"Run check · {result}"
            if mutation.kept == reusable:
                return f"Reuse recorded result · {result}"
            return f"Run check · the runner has not confirmed reuse · {result}"


def _ordinary_reason(
    current: CheckExplanation,
    *,
    reusable: Observed | Kept | None,
    previous: CheckExplanation | None,
) -> str:
    match current.outcome:
        case Observed(outcome=Passed()) as match:
            if (
                current.unit.check.tool.name == "pytest"
                and match.evidence is not outcomes.Evidence.PYTEST_READS
            ):
                return "Run check · this pytest pass lacks a file audit"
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


def _analyzer_versions(
    explanation: CheckExplanation,
) -> OrderedMapping[str, IndexerPin]:
    candidates = (
        explanation.mutation.candidates.values()
        if explanation.mutation is not None
        else ()
    )
    return FrozenOrderedDict.of_pairs(
        (pin.name, pin)
        for pin in chain(
            explanation.pins.indexers,
            (
                pin
                for candidate in candidates
                if candidate.analyzers is not None
                for pin in candidate.analyzers.indexers
            ),
        )
    )


def _pin_changes(
    before: CheckExplanation,
    after: CheckExplanation,
) -> Iterator[str]:
    left, right = _analyzer_versions(before), _analyzer_versions(after)
    for name in FrozenOrderedSet(*left, *right):
        previous, current = left.get(name), right.get(name)
        if previous != current:
            yield f"Analyzer {previous or 'unused'} → {current or 'unused'}"
    old, new = before.pins, after.pins
    if old.index != new.index:
        yield "Analyzer invocation changed"
    if old.key_format != new.key_format:
        yield f"Key format {old.key_format} → {new.key_format}"
    if old.librarian != new.librarian:
        yield f"Librarian {old.librarian} → {new.librarian}"
    if old.python != new.python or old.interpreter != new.interpreter:
        yield "Python runtime changed"


def _check_changes(before: Check, after: Check) -> Iterator[str]:
    left, right = before.tool, after.tool
    if (left.name, left.version) != (right.name, right.version):
        yield f"Check tool {left.name}@{left.version} → {right.name}@{right.version}"
    if before.invocation != after.invocation:
        yield "Check invocation changed"
    if before.execution != after.execution:
        yield "Execution profile changed"
    if before.rule != after.rule:
        yield "Check rule changed"
    if before.reach != after.reach:
        yield "Check dependencies changed"


def _context_changes(
    previous: CheckExplanation | None,
    current: CheckExplanation,
) -> Iterator[str]:
    if previous is None or previous.key == current.key:
        return
    yield from _pin_changes(previous, current)
    yield from _check_changes(previous.unit.check, current.unit.check)


def _changed_inputs(changes: SupportChanges) -> Iterator[str]:
    yield from (
        _changed_input(fact) for fact in chain(changes.reads, changes.lookups)
    )
    yield from (
        f"{setting} · analyzer setting" for setting in changes.analyzer_settings
    )
    for references in changes.references.values():
        if references.starts.before != references.starts.after:
            yield "The dependency walk starts at different definitions"
        yield from (
            f"{owner} · resolved references" for owner in references.targets
        )


def map_check(
    current: CheckExplanation,
    *,
    reusable: Observed | Kept | None,
    previous: CheckExplanation | None,
    changes: SupportChanges | None,
) -> MapCheck:
    if changes is None:
        inputs = None
    else:
        changed = chain(
            _context_changes(previous, current), _changed_inputs(changes)
        )
        inputs = FrozenOrderedSet.of(changed)
    return MapCheck(
        id=_unit_id(current.unit),
        name=_check_name(current.unit),
        reason=_reason(current, reusable=reusable, previous=previous),
        origin=_origin(current),
        key=current.key if isinstance(current.key, str) else "",
        previous_key=previous.key
        if previous is not None and isinstance(previous.key, str)
        else "",
        previous_result=_previous_result(previous),
        changed_inputs=FrozenList.of(inputs) if inputs is not None else None,
    )


def _previous_id(unit: Unit) -> MapCheckId:
    return MapCheckId(f"Previous {_unit_id(unit)}")


def removed_check(previous: CheckExplanation) -> MapCheck:
    return MapCheck(
        id=_previous_id(previous.unit),
        name=_check_name(previous.unit),
        reason="Check removed · no current unit to run",
        origin="",
        key="",
        previous_key=previous.key if isinstance(previous.key, str) else "",
        previous_result=_previous_result(previous),
        changed_inputs=None,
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
            match edge.relationship:
                case LookupLink():
                    return f"{edge.relationship.presence.value} · Key input {digest}"
                case _:
                    pass
            return f"Key input {digest}"
        case Execution(commit=commit, case=case):
            return f"Observed at {commit} {case or ''}"
        case source:
            return source.value


def _project(
    edges: Iterable[Dependency],
    *,
    checks: OrderedMapping[Unit, MapCheckId],
) -> Iterator[MapRelationship]:
    @cache
    def label(node: Node) -> str:
        match node:
            case Unit() as unit:
                return checks.get(unit) or _check_name(unit)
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
        for edge in edges
    )


def relationships(graph: DependencyGraph) -> Iterator[MapRelationship]:
    checks = FrozenOrderedDict.of_pairs(
        (unit, _unit_id(unit)) for unit in graph.keyed.keys
    )
    yield from _project(graph.edges, checks=checks)


def review_relationships(
    graph: DependencyGraph,
    *,
    before: Explaining,
    paired: OrderedMapping[Unit, Unit | None],
) -> Iterator[MapRelationship]:
    current = FrozenList.of(relationships(graph))
    yield from current
    if not paired:
        return
    checks = FrozenOrderedDict.of_pairs(
        (unit, _unit_id(after) if after is not None else _previous_id(unit))
        for unit, after in paired.items()
    )
    present = FrozenOrderedSet.of(
        (edge.consumer, edge.input, edge.kind, edge.aspect) for edge in current
    )
    earlier = FrozenOrderedSet.of(check_edges(before))
    edges = chain(earlier, locations(edge.input for edge in earlier))
    yield from (
        amend(edge, to(MapRelationship, kind=f"previous_{edge.kind}"))
        for edge in _project(edges, checks=checks)
        if (edge.consumer, edge.input, edge.kind, edge.aspect) not in present
    )


@final
@record
class CodeMap:
    base: str | None
    symbols: FrozenList[Symbol]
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
    verification: FrozenList[str] = FrozenList(RUNNER_UNAVAILABLE)
    checks: FrozenList[MapCheck] = FrozenList()
    files: FrozenList[RepoPath] = FrozenList()
    packages: PackageGraph = NO_PACKAGES
    counts: FrozenOrderedDict[str, Counts] = FrozenOrderedDict()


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
class MapChange:
    symbol: str
    kind: str


@final
@record
class MapData:
    groups: FrozenList[MapGroup]
    symbols: FrozenList[MapSymbol]
    changes: FrozenList[MapChange]
    tests: FrozenList[str]
    unmapped: FrozenList[str] = FrozenList()
    candidates: FrozenList[str] = FrozenList()
    collection: InventoryReport = NO_COLLECTION
    relationships: FrozenList[MapRelationship] = FrozenList()
    limitations: FrozenList[str] = FrozenList()
    changed_files: FrozenList[MapFile] = FrozenList()
    verification: FrozenList[str] = FrozenList(RUNNER_UNAVAILABLE)
    checks: FrozenList[MapCheck] = FrozenList()
    packages: FrozenList[MapPackage] = FrozenList()


def _group(path: RepoPath) -> MapGroup:
    parent = MapGroupId(str(path.parent)) if path.parent != ROOT else None
    return MapGroup(
        id=MapGroupId(str(path)), name=path.name or "", parent=parent
    )


def groups(files: OrderedSet[RepoPath]) -> FrozenList[MapGroup]:
    directories = FrozenOrderedSet.of(
        directory
        for file in files
        for directory in islice(
            accumulate(file.parent.parts, RepoPath.child, initial=ROOT), 1, None
        )
    )
    combined = chain(sorted(directories, key=str), files)
    mapped_group = map(_group, combined)
    return FrozenList.of(mapped_group)


def _file_order(symbol: Symbol) -> tuple[str, str]:
    return str(symbol.id.path), str(symbol.id.qualname)


def code_symbols(symbols: Iterable[Symbol]) -> FrozenList[Symbol]:
    code = (symbol for symbol in symbols if not isinstance(symbol, File))
    return FrozenList.of(sorted(code, key=_file_order))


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


def map_data(codemap: CodeMap) -> MapData:
    symbols = codemap.symbols
    files = FrozenOrderedSet(
        *codemap.files, *(symbol.id.path for symbol in symbols)
    )
    return MapData(
        groups=groups(files),
        symbols=FrozenList.of(_symbols(codemap)),
        changes=FrozenList.of(
            MapChange(symbol=str(change.symbol_id), kind=change_label(change))
            for change in codemap.changes
        ),
        tests=FrozenList.of(str(test) for test in codemap.impact.tests),
        unmapped=codemap.unmapped,
        candidates=FrozenList.of(map(str, codemap.impact.candidates)),
        collection=codemap.impact.collection,
        relationships=codemap.relationships,
        limitations=codemap.limitations,
        changed_files=codemap.changed_files,
        verification=codemap.verification,
        checks=codemap.checks,
        packages=FrozenList.of(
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
    files = FrozenOrderedSet.of(symbol.id.path for symbol in symbols)
    return (
        f"Definitions {len(symbols)} · Source files {len(files)} · "
        f"Relationships {len(codemap.relationships)}.\n"
    )


def _unmapped(path_names: OrderedSequence[str]) -> str:
    if not path_names:
        return ""
    entries = FrozenList.of(map(_code, path_names))
    files = _section(
        "Changed files outside the symbol graph",
        entries=entries,
    )
    return (
        files
        + "\nThese files can change check keys even when no symbol changes.\n"
    )


def _impact(codemap: CodeMap) -> str:
    impact = codemap.impact
    reach = nearest_first(impact.reach)
    entries = FrozenList.of(map(_changed, codemap.changes))
    return "".join((
        _section(
            "Changed symbols",
            entries=entries,
        ),
        _section(
            "Dependents",
            entries=FrozenList.of(
                _hop(symbol_id, hops=hops) for symbol_id, hops in reach
            ),
        ),
        _section(
            "Confirmed tests linked to changed symbols",
            entries=FrozenList.of(
                f"{_code(str(test))} ({len(cases)} cases)"
                for test, cases in impact.tests.items()
            ),
        ),
        _section(
            "Test candidates linked to changed symbols",
            entries=FrozenList.of(
                _code(str(test)) for test in impact.candidates
            ),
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
