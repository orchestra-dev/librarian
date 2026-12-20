from enum import StrEnum, auto
from itertools import product
from typing import Final, assert_never, final
lazy from collections.abc import Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedSequence, OrderedSet

from librarian.core.collection import PYTEST_CONFIGS
from librarian.core.declared_reads import Reach
from librarian.core.edges import Evidence
from librarian.core.holds import Read
from librarian.core.imports import search_roots
from librarian.core.indexers import (
    INDEXERS,
    TsconfigPresence,
    UvLockPresence,
    command_for,
    index_setting,
    rust_source_version,
)
from librarian.core.keys import (
    Indexed,
    IndexerMissing,
    NoIndex,
    index_behind,
    unindexed,
    without_names,
)
from librarian.core.reaches import checked_reads, covering_units, keying
from librarian.core.scip import IndexMeta, IndexRevision
from librarian.core.selection import CONFTESTS, Closure, Reached, Uses, select
from librarian.core.settings import Setting
from librarian.core.tree import CODE, ROOT, File, Language, language_of
from librarian.core.units import (
    Composed,
    InFile,
    InPart,
    Local,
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
lazy from librarian.core.indexers import Build, IndexerPin, IndexPlan
lazy from librarian.core.keys import (
    IndexBehind,
    Invocation,
    Lock,
    Pins,
    Snapshot,
)
lazy from librarian.core.probes import Lookup
lazy from librarian.core.reaches import Unkeyable
lazy from librarian.core.selection import Node
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.tree import RepoPath
lazy from librarian.core.units import Check, Subject, Unit

ANALYZER_COMMANDS: Final = FrozenOrderedDict(
    (invocation, indexer)
    for indexer, tsconfig, uv_lock in product(
        INDEXERS, TsconfigPresence, UvLockPresence
    )
    for invocation in Indexed.by((
        command_for(indexer, has_tsconfig=tsconfig, has_uv_lock=uv_lock),
    )).commands
)
CARGO_SETTINGS: Final = FrozenOrderedSet((
    "rust-toolchain",
    "rust-toolchain.toml",
    ".cargo/config",
    ".cargo/config.toml",
))
SCRIPT_LANGUAGES: Final = FrozenOrderedSet((
    Language.TYPESCRIPT,
    Language.JAVASCRIPT,
))


class Limit(StrEnum):
    SOURCE_COVERAGE = auto()
    ANALYZER_COMMAND = auto()
    TEST_DISCOVERY = auto()
    LANGUAGE_RESOLUTION = auto()
    CARGO_CONFIGURATION = auto()
    CARGO_BUILD_INPUTS = auto()
    RUST_TOOLCHAIN_VERSION = auto()
    SCRIPT_CONFIGURATION = auto()
    CHECK_INVOCATION = auto()
    RUNNER_INPUTS = auto()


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


def _analysis(
    snapshot: Snapshot, *, plan: IndexPlan | None, built: Build | None
) -> Analysis:
    commands = plan.commands if plan is not None else None
    index = snapshot.pins.index
    if commands is not None and (
        refused := unindexed(index, planned=commands, last=built)
    ):
        return refused
    if isinstance(built, IndexMeta) and (
        problem := _built_index_problem(built, snapshot=snapshot)
    ):
        return problem
    match index:
        case Indexed(commands=commands) if commands:
            return index
        case _:
            return NoIndex()


def _built_index_problem(
    built: IndexMeta, *, snapshot: Snapshot
) -> IndexerMissing | IndexBehind | None:
    if (
        Indexed.by(built.commands) != snapshot.pins.index
        or built.rust_source_version != rust_source_version(built.commands)
    ):
        return IndexerMissing(commands=built.commands)
    return index_behind(built, files=snapshot.files)


def _subject_path(subject: Subject) -> RepoPath:
    match subject:
        case InFile(file=file) | NamedTest(file=file):
            return file.path
        case TestCase(test=symbol) | Mutant(symbol=symbol):
            return symbol.id.path
        case InPart(part=part):
            return part.path
        case Whole():
            return ROOT
        case _:
            assert_never(subject)


def _read_paths(read: Read, *, snapshot: Snapshot) -> OrderedSet[RepoPath]:
    return FrozenOrderedSet(
        _node_path(node)
        for node in select(
            read.selection, tree=snapshot.tree, graph=snapshot.graph
        )
    )


def _source(
    file: File, *, snapshot: Snapshot, analysis: Analysis
) -> SourceEvidence:
    definitions = snapshot.graph.defines.get(file.path, FrozenOrderedSet())
    edges = FrozenOrderedSet(
        edge
        for definition in definitions
        for edge in snapshot.graph.uses.get(definition.id, ())
    )
    covered = (
        isinstance(analysis, Indexed)
        and file.language is not Language.RUST
        and file.path in snapshot.indexed_sources
        and file.path not in snapshot.syntax_errors
        and any(
            (indexer := ANALYZER_COMMANDS.get(command)) is not None
            and indexer.matches(str(file.path))
            for command in analysis.commands
        )
    )
    return SourceEvidence(
        file=file,
        definitions=definitions,
        resolved=FrozenOrderedSet(
            edge for edge in edges if edge.evidence is not Evidence.NAME
        )
        if covered
        else None,
        imports=snapshot.graph.files.imported(file.path) if covered else None,
        search_roots=FrozenOrderedSet(
            search_roots(str(file.path), layout=snapshot.graph.files.modules)
        )
        if covered and file.language is Language.PYTHON
        else None,
        navigation=FrozenOrderedSet(
            edge for edge in edges if edge.evidence is Evidence.NAME
        )
        if covered
        else edges,
    )


def _sources(
    paths: OrderedSet[RepoPath], *, snapshot: Snapshot, analysis: Analysis
) -> Iterator[tuple[RepoPath, SourceEvidence]]:
    yield from (
        (path, _source(file, snapshot=snapshot, analysis=analysis))
        for path in paths
        if isinstance(file := snapshot.tree.file(path), File)
        and file.language in CODE
    )


def _graph_read(read: Read) -> bool:
    return isinstance(read.selection, Uses | Closure | Reached)


def _analyzers(
    commands: OrderedSequence[Invocation], *, paths: OrderedSet[RepoPath]
) -> Iterator[tuple[Invocation, IndexerPin]]:
    yield from (
        (command, indexer.pin)
        for command in commands
        if (indexer := ANALYZER_COMMANDS.get(command)) is not None
        and any(indexer.matches(str(path)) for path in paths)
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
        unidentified_commands=FrozenOrderedSet(
            command
            for command in _commands(snapshot.pins, plan=plan)
            if command not in ANALYZER_COMMANDS
        ),
        settings=FrozenOrderedDict(
            (path, digest)
            for path, digest in snapshot.files.items()
            if _build_setting(path, paths=paths)
        ),
    )


def _build_setting(path: RepoPath, *, paths: OrderedSet[RepoPath]) -> bool:
    return (
        index_setting(str(path))
        or path.name in PYTEST_CONFIGS | CONFTESTS
        or str(path) in CARGO_SETTINGS
        or path.name == "Cargo.toml"
        or (path in paths and language_of(path) not in CODE)
    )


def _reads(
    unit: Unit, *, reach: Reach
) -> FrozenList[Read | Lookup] | Unkeyable:
    found = checked_reads(unit, reach=reach)
    if not isinstance(found, FrozenList) or not isinstance(
        unit.check.reach, Composed
    ):
        return found
    tests = FrozenList(
        checked_reads(test, reach=reach)
        for test in covering_units(unit, keying=keying(reach.snapshot))
    )
    refused = next(
        (test for test in tests if not isinstance(test, FrozenList)), None
    )
    return (
        refused
        if refused is not None
        else FrozenList((
            *found,
            *(
                read
                for test in tests
                if isinstance(test, FrozenList)
                for read in test
            ),
        ))
    )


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


def _limits(
    unit: Unit,
    *,
    commands: OrderedSequence[Invocation],
    missing: OrderedSet[RepoPath],
    languages: OrderedSet[Language],
    cargo: CargoBuild | None,
) -> FrozenOrderedSet[Limit]:
    discovery = _discovery_check(unit)
    return FrozenOrderedSet((
        *((Limit.SOURCE_COVERAGE,) if missing else ()),
        *(
            (Limit.ANALYZER_COMMAND,)
            if languages
            and any(command not in ANALYZER_COMMANDS for command in commands)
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
            if isinstance(unit.check.reach, Recorded | Composed)
            else ()
        ),
        *((Limit.CHECK_INVOCATION,) if _unstated(unit) else ()),
    ))


def _cargo_limits(
    unit: Unit, *, cargo: CargoBuild | None, languages: OrderedSet[Language]
) -> FrozenOrderedSet[Limit]:
    if unit.check.tool.name != "cargo" and Language.RUST not in languages:
        return FrozenOrderedSet()
    if cargo is not None:
        return FrozenOrderedSet((Limit.CARGO_BUILD_INPUTS,))
    return FrozenOrderedSet((
        Limit.CARGO_CONFIGURATION,
        Limit.RUST_TOOLCHAIN_VERSION,
        Limit.CARGO_BUILD_INPUTS,
    ))


def language_capability(
    unit: Unit,
    *,
    snapshot: Snapshot,
    plan: IndexPlan | None = None,
    built: Build | None = None,
    cargo: CargoBuild | None = None,
) -> LanguageCapability:
    analysis = _analysis(snapshot, plan=plan, built=built)
    cargo_build = _cargo_build(
        unit, cargo=cargo, analysis=analysis, built=built, snapshot=snapshot
    )
    verified = without_names(snapshot)
    reads = _reads(unit, reach=Reach(verified))
    subject = _subject_path(unit.subject)
    selections = (
        FrozenList(read for read in reads if isinstance(read, Read))
        if isinstance(reads, FrozenList)
        else FrozenList()
    )
    paths = FrozenOrderedSet((
        subject,
        *((cargo_build.crate.root,) if cargo_build is not None else ()),
        *(
            path
            for read in selections
            for path in _read_paths(read, snapshot=verified)
        ),
    ))
    sources = FrozenOrderedDict(
        _sources(paths, snapshot=snapshot, analysis=analysis)
    )
    graph_paths = _graph_paths(unit, reads=selections, snapshot=verified)
    languages = FrozenOrderedSet(map(language_of, graph_paths))
    commands = _commands(snapshot.pins, plan=plan)
    missing = FrozenOrderedSet(
        path
        for path in graph_paths
        if (source := sources.get(path)) is None or source.resolved is None
    )
    limits = _limits(
        unit,
        commands=commands,
        missing=missing,
        languages=languages,
        cargo=cargo_build,
    )
    discovery = _discovery_check(unit)
    return LanguageCapability(
        unit=unit,
        build=_build(snapshot, plan=plan, paths=paths, cargo=cargo_build),
        analysis=analysis,
        sources=sources,
        reads=reads,
        unresolved_sources=missing,
        analyzers=FrozenOrderedDict(_analyzers(commands, paths=graph_paths)),
        discovery=snapshot.collection
        if discovery is not None and discovery.tool.name == "pytest"
        else NoTestDiscovery(),
        limits=limits,
        reuse=_scope(unit.subject)
        if isinstance(analysis, Indexed)
        and isinstance(reads, FrozenList)
        and not limits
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
            IndexMeta(revision=IndexRevision(data=digest)),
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


def _graph_paths(
    unit: Unit,
    *,
    reads: OrderedSequence[Read],
    snapshot: Snapshot,
) -> OrderedSet[RepoPath]:
    subject = (
        ()
        if isinstance(unit.check.reach, Local)
        else (_subject_path(unit.subject),)
    )
    return FrozenOrderedSet((
        *subject,
        *(
            path
            for read in reads
            if _graph_read(read)
            for path in _graph_read_paths(read, snapshot=snapshot)
        ),
    ))


def _graph_read_paths(
    read: Read, *, snapshot: Snapshot
) -> OrderedSet[RepoPath]:
    match read.selection:
        case Uses(of=of) | Closure(step=Uses(of=of)) | Reached(of=of):
            return _read_paths(read, snapshot=snapshot) | _read_paths(
                Read(selection=of, aspect=read.aspect), snapshot=snapshot
            )
        case _:
            return _read_paths(read, snapshot=snapshot)


def _node_path(node: Node) -> RepoPath:
    match node:
        case File(path=path) | Setting(file=File(path=path)):
            return path
        case _:
            return node.id.path


def _commands(
    pins: Pins, *, plan: IndexPlan | None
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
