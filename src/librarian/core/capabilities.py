from enum import StrEnum, auto
from typing import Final, assert_never, final
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.consumers import related
from std.record import record
lazy from std.collections import OrderedSequence, OrderedSet

from librarian.core.analyzers import (
    named_analyzers,
    subject_path,
)
from librarian.core.collection import PYTEST_CONFIGS
from librarian.core.declarations import AlwaysRuns, Limit
from librarian.core.holds import Read
from librarian.core.imports import search_roots
from librarian.core.indexers import (
    ANALYZER_COMMANDS,
    compatible_index,
    index_setting,
)
from librarian.core.keys import (
    Indexed,
    IndexerMissing,
    NoIndex,
    index_behind,
    unindexed,
    without_names,
)
from librarian.core.reaches import ReadAnalysis, execution_required
from librarian.core.scip import IndexInfo, IndexMeta
from librarian.core.selection import CONFTESTS, node_path, select
from librarian.core.settings import LOCKFILES
from librarian.core.tree import CODE, File, Language, language_of
from librarian.core.units import (
    Composed,
    InFile,
    InPart,
    Mutant,
    NamedTest,
    Recorded,
    TestCase,
    Unstated,
    Whole,
)
lazy from librarian.core.cargo import CargoBuild
lazy from librarian.core.collection import PytestDiscovery
lazy from librarian.core.digests import FileDigest
lazy from librarian.core.edges import Edge
lazy from librarian.core.hermetic import RunnerProfile
lazy from librarian.core.indexers import Build, IndexPlan
lazy from librarian.core.keys import (
    IndexBehind,
    Invocation,
    Lock,
    Pins,
    Snapshot,
)
lazy from librarian.core.probes import Lookup
lazy from librarian.core.reaches import Keyed, ReadPlan, Unkeyable
lazy from librarian.core.scip import IndexerPin
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.tree import RepoPath
lazy from librarian.core.units import Check, Subject, Unit

SCRIPT_LANGUAGES: Final = FrozenOrderedSet.of(
    language for language in Language if language.script
)


class ReuseScope(StrEnum):
    RUN = auto()
    WORKSPACE = auto()
    PART = auto()
    FILE = auto()
    TEST = auto()
    MUTATION = auto()


type Analysis = Indexed | NoIndex | IndexBehind | IndexerMissing


@final
@record
class SourceEvidence:
    file: File
    definitions: FrozenOrderedSet[Symbol]
    resolved: FrozenOrderedSet[Edge] | None
    imports: FrozenOrderedSet[RepoPath] | None
    search_roots: FrozenOrderedSet[str] | None
    navigation: FrozenOrderedSet[Edge]


@final
@record
class BuildContext:
    pins: Pins
    plan: IndexPlan | None
    settings: FrozenOrderedDict[RepoPath, FileDigest]
    lock: Lock
    unidentified_commands: FrozenOrderedSet[Invocation]
    cargo: CargoBuild | None = None


@final
@record
class LanguageCapability:
    unit: Unit
    build: BuildContext
    analysis: Analysis
    sources: FrozenOrderedDict[RepoPath, SourceEvidence]
    reads: FrozenList[Read | Lookup] | Unkeyable
    unresolved_sources: FrozenOrderedSet[RepoPath]
    analyzers: FrozenOrderedDict[Invocation, IndexerPin]
    discovery: Discovery
    limits: FrozenOrderedSet[Limit]
    reuse: ReuseScope


@final
@record
class NoTestDiscovery:
    pass


type Discovery = PytestDiscovery | NoTestDiscovery


def index_evidence(
    snapshot: Snapshot,
    *,
    plan: IndexPlan | None,
    built: Build | None,
) -> Analysis:
    commands = plan.commands if plan is not None else None
    index = snapshot.pins.index
    if commands is not None and (
        refused := unindexed(index, planned=commands, last=built)
    ):
        return refused
    match built:
        case IndexMeta() if problem := _built_index_problem(
            built, snapshot=snapshot
        ):
            return problem
        case _:
            pass
    match index:
        case Indexed(commands=commands) if commands:
            return index
        case _:
            return NoIndex()


def _built_index_problem(
    built: IndexInfo,
    *,
    snapshot: Snapshot,
) -> IndexerMissing | IndexBehind | None:
    if (
        Indexed.by(built.commands) != snapshot.pins.index
        or built.indexers != snapshot.pins.indexers
        or not compatible_index(built)
    ):
        return IndexerMissing(commands=built.commands)
    return index_behind(built, files=snapshot.files)


def _read_paths(read: Read, *, snapshot: Snapshot) -> OrderedSet[RepoPath]:
    return FrozenOrderedSet.of(
        node_path(node)
        for node in select(
            read.selection, tree=snapshot.tree, graph=snapshot.graph
        )
    )


def _covered(path: RepoPath, *, snapshot: Snapshot, analysis: Analysis) -> bool:
    return (
        isinstance(analysis, Indexed)
        and language_of(path) in CODE
        and language_of(path) is not Language.RUST
        and path in snapshot.indexed_sources
        and path not in snapshot.syntax_errors
        and any(
            (indexer := ANALYZER_COMMANDS.get(command.arguments)) is not None
            and indexer.matches(str(path))
            and indexer.pin in snapshot.pins.indexers
            for command in analysis.commands
        )
    )


def _source(
    file: File,
    *,
    snapshot: Snapshot,
    analysis: Analysis,
    guesses: OrderedSet[Edge],
) -> SourceEvidence:
    definitions = snapshot.graph.defines.get(file.path, FrozenOrderedSet())
    edges = FrozenOrderedSet.of(
        edge
        for definition in definitions
        for edge in snapshot.graph.uses.get(definition.id, ())
    )
    covered = _covered(file.path, snapshot=snapshot, analysis=analysis)
    name = str(file.path)
    return SourceEvidence(
        file=file,
        definitions=definitions,
        resolved=edges if covered else None,
        imports=snapshot.graph.files.imported(file.path) if covered else None,
        search_roots=FrozenOrderedSet.of(
            search_roots(
                name,
                layout=snapshot.graph.files.modules,
                python_roots=snapshot.graph.packages.python_roots,
            )
        )
        if covered and file.language is Language.PYTHON
        else None,
        navigation=FrozenOrderedSet.of(guesses) if covered else edges | guesses,
    )


def _sources(
    paths: OrderedSet[RepoPath],
    *,
    snapshot: Snapshot,
    analysis: Analysis,
) -> Iterator[tuple[RepoPath, SourceEvidence]]:
    guesses = (
        (edge.src.path, edge) for edge in snapshot.name_edges
    ) ^ related()
    empty = FrozenOrderedSet[Edge]()
    yield from (
        (
            path,
            _source(
                file,
                snapshot=snapshot,
                analysis=analysis,
                guesses=guesses.get(path, empty),
            ),
        )
        for path in paths
        if isinstance(file := snapshot.tree.file(path), File)
        and file.language in CODE
    )


def _build(
    snapshot: Snapshot,
    *,
    plan: IndexPlan | None,
    paths: OrderedSet[RepoPath],
    cargo: CargoBuild | None,
) -> BuildContext:
    return BuildContext(
        pins=snapshot.pins,
        plan=plan,
        lock=snapshot.lock,
        cargo=cargo,
        unidentified_commands=FrozenOrderedSet.of(
            command
            for command in _commands(snapshot.pins, plan=plan)
            if command.arguments not in ANALYZER_COMMANDS
        ),
        settings=FrozenOrderedDict.of_pairs(
            (path, digest)
            for path, digest in snapshot.files.items()
            if _build_setting(path, paths=paths)
        ),
    )


def _build_setting(path: RepoPath, *, paths: OrderedSet[RepoPath]) -> bool:
    return (
        index_setting(str(path))
        or path.name in PYTEST_CONFIGS | CONFTESTS
        or (path in paths and language_of(path) not in CODE)
    )


def _reads(plan: ReadPlan) -> FrozenList[Read | Lookup] | Unkeyable:
    refused = next(
        (
            value
            for value in plan.found.values()
            if not isinstance(value, FrozenList)
        ),
        None,
    )
    declared = iter(plan.declared.values())
    return refused or next(declared, None) or FrozenList.of(plan.reads())


def _scope(subject: Subject) -> ReuseScope:
    match subject:
        case Whole():
            return ReuseScope.WORKSPACE
        case InPart():
            return ReuseScope.PART
        case InFile():
            return ReuseScope.FILE
        case TestCase() | NamedTest():
            return ReuseScope.TEST
        case Mutant():
            return ReuseScope.MUTATION
        case _:
            assert_never(subject)


def _discovery_check(unit: Unit) -> Check | None:
    match unit.check.reach:
        case Recorded():
            return unit.check
        case Composed(by=check) if isinstance(check.reach, Recorded):
            return check
        case _:
            return None


@final
@record
class _Coverage:
    analysis: Analysis
    paths: FrozenOrderedSet[RepoPath]
    missing: FrozenOrderedSet[RepoPath]

    def incomplete(self) -> bool:
        return bool(self.missing) or not isinstance(self.analysis, Indexed)


def _locked(path: RepoPath, *, snapshot: Snapshot) -> bool:
    return path.name in LOCKFILES and bool(
        snapshot.graph.configs.settings.get(path)
    )


def _coverage(
    needed: OrderedSet[RepoPath],
    *,
    snapshot: Snapshot,
    analysis: Analysis,
) -> _Coverage:
    sources = FrozenOrderedSet.of(
        path for path in needed if not _locked(path, snapshot=snapshot)
    )
    return _Coverage(
        analysis=analysis,
        paths=sources,
        missing=FrozenOrderedSet.of(
            path
            for path in sources
            if not _covered(path, snapshot=snapshot, analysis=analysis)
        ),
    )


def _limits(
    unit: Unit,
    *,
    commands: OrderedSequence[Invocation],
    coverage: _Coverage,
    enforced: Iterable[RunnerProfile],
    cargo: CargoBuild | None,
) -> FrozenOrderedSet[Limit]:
    discovery = _discovery_check(unit)
    languages = FrozenOrderedSet.of(map(language_of, coverage.paths))
    return FrozenOrderedSet(
        *((Limit.SOURCE_COVERAGE,) if coverage.incomplete() else ()),
        *(
            (Limit.ANALYZER_COMMAND,)
            if languages
            and any(
                command.arguments not in ANALYZER_COMMANDS
                for command in commands
            )
            else ()
        ),
        *((Limit.LANGUAGE_RESOLUTION,) if not languages <= CODE else ()),
        *_cargo_limits(unit, cargo=cargo, languages=languages),
        *(
            (Limit.SCRIPT_CONFIGURATION,)
            if not languages.isdisjoint(SCRIPT_LANGUAGES)
            else ()
        ),
        *(
            (Limit.TEST_DISCOVERY,)
            if discovery is not None and discovery.tool.name != "pytest"
            else ()
        ),
        *(
            (Limit.RUNNER_INPUTS,)
            if execution_required(
                unit.check, enforced=FrozenOrderedSet.of(enforced)
            )
            is not None
            else ()
        ),
        *((Limit.CHECK_INVOCATION,) if _unstated(unit) else ()),
    )


def _cargo_limits(
    unit: Unit,
    *,
    cargo: CargoBuild | None,
    languages: OrderedSet[Language],
) -> FrozenOrderedSet[Limit]:
    if unit.check.tool.name != "cargo" and Language.RUST not in languages:
        return FrozenOrderedSet()
    if cargo is not None:
        return FrozenOrderedSet(Limit.CARGO_BUILD_INPUTS)
    return FrozenOrderedSet(
        Limit.CARGO_CONFIGURATION,
        Limit.RUST_TOOLCHAIN_VERSION,
        Limit.CARGO_BUILD_INPUTS,
    )


@final
@record
class BuildEvidence:
    index: Build | None = None
    cargo: CargoBuild | None = None


NO_EVIDENCE: Final = BuildEvidence()


def language_capability(
    unit: Unit,
    *,
    snapshot: Snapshot,
    plan: IndexPlan | None = None,
    evidence: BuildEvidence = NO_EVIDENCE,
    enforced: Iterable[RunnerProfile] = (),
) -> LanguageCapability:
    analysis = index_evidence(snapshot, plan=plan, built=evidence.index)
    cargo_build = _cargo_build(
        unit,
        cargo=evidence.cargo,
        analysis=analysis,
        built=evidence.index,
        snapshot=snapshot,
    )
    verified = without_names(snapshot)
    planner = ReadAnalysis(verified)
    inputs = planner.plan(FrozenOrderedSet(unit))
    reads = _reads(inputs)
    subject = subject_path(unit.subject)
    selections = (
        FrozenList.of(read for read in reads if isinstance(read, Read))
        if isinstance(reads, FrozenList)
        else FrozenList()
    )
    paths = FrozenOrderedSet(
        subject,
        *((cargo_build.crate.root,) if cargo_build is not None else ()),
        *(
            path
            for read in selections
            for path in _read_paths(read, snapshot=verified)
        ),
    )
    coverage = _coverage(
        _support_paths(unit, plan=inputs),
        snapshot=verified,
        analysis=analysis,
    )
    sources = FrozenOrderedDict.of_pairs(
        _sources(paths | coverage.paths, snapshot=verified, analysis=analysis)
    )
    commands = _commands(snapshot.pins, plan=plan)
    limits = _limits(
        unit,
        commands=commands,
        coverage=coverage,
        enforced=enforced,
        cargo=cargo_build,
    )
    discovery = _discovery_check(unit)
    return LanguageCapability(
        unit=unit,
        build=_build(snapshot, plan=plan, paths=paths, cargo=cargo_build),
        analysis=analysis,
        sources=sources,
        reads=reads,
        unresolved_sources=coverage.missing,
        analyzers=FrozenOrderedDict.of_pairs(
            pair
            for scope in inputs.scopes.values()
            for pair in named_analyzers(scope.inputs)
        ),
        discovery=snapshot.collection
        if discovery is not None and discovery.tool.name == "pytest"
        else NoTestDiscovery(),
        limits=limits | reads.limits
        if isinstance(reads, AlwaysRuns)
        else limits,
        reuse=_scope(unit.subject)
        if isinstance(reads, FrozenList) and not limits
        else ReuseScope.RUN,
    )


def _cargo_build(
    unit: Unit,
    *,
    cargo: CargoBuild | None,
    analysis: Analysis,
    built: Build | None,
    snapshot: Snapshot,
) -> CargoBuild | None:
    match (cargo, analysis, built):
        case (
            CargoBuild() as evidence,
            Indexed(commands=commands),
            IndexMeta(data=str() as digest),
        ) if (
            unit.check.tool.name == "cargo"
            and evidence.invocation == unit.check.invocation
            and evidence.analyzer in commands
            and evidence.index_digest == digest
            and evidence.package_tree
            == snapshot.trees.get(evidence.crate.manifest.parent)
        ):
            return evidence
        case _:
            return None


def restrictions(
    keyed: Keyed,
    *,
    snapshot: Snapshot,
    plan: IndexPlan | None,
    enforced: OrderedSet[RunnerProfile],
) -> FrozenOrderedDict[Unit, AlwaysRuns]:
    blocked = FrozenOrderedDict.of_pairs(
        (unit, reason)
        for unit in keyed.keys
        if (reason := execution_required(unit.check, enforced=enforced))
        is not None
    )
    if len(blocked) == len(keyed.keys):
        return blocked
    analysis = index_evidence(snapshot, plan=plan, built=None)
    commands = _commands(snapshot.pins, plan=plan)
    candidates = (
        unit
        for unit in keyed.keys
        if unit not in blocked
        and isinstance(keyed.plan.found.get(unit), FrozenList)
    )
    support = (
        (unit, _support_paths(unit, plan=keyed.plan)) for unit in candidates
    )
    return (
        keyed.plan.declared
        | blocked
        | FrozenOrderedDict.of_pairs(
            (unit, AlwaysRuns(limits=limits))
            for unit, paths in support
            if (
                limits := _limits(
                    unit,
                    commands=commands,
                    enforced=enforced,
                    cargo=None,
                    coverage=_coverage(
                        paths,
                        snapshot=snapshot,
                        analysis=analysis,
                    ),
                )
            )
        )
    )


def _support_paths(unit: Unit, *, plan: ReadPlan) -> OrderedSet[RepoPath]:
    return FrozenOrderedSet.of(
        path
        for target in (unit, *plan.covered.get(unit, ()))
        if (scope := plan.scopes.get(target)) is not None
        for path in scope.graph_paths
    )


def _commands(
    pins: Pins,
    *,
    plan: IndexPlan | None,
) -> OrderedSequence[Invocation]:
    if plan is not None:
        return Indexed.by(plan.commands).commands
    return (
        pins.index.commands if isinstance(pins.index, Indexed) else FrozenList()
    )


def _unstated(unit: Unit) -> bool:
    reach = unit.check.reach
    return isinstance(unit.check.invocation, Unstated) or (
        isinstance(reach, Composed)
        and isinstance(reach.by.invocation, Unstated)
    )
