from functools import cache
from pathlib import PurePosixPath
from typing import Final, assert_never, final
lazy from collections.abc import Callable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.declarations import Misdeclared, product_inputs
from librarian.core.declared_reads import closed, closure_paths
from librarian.core.grouping import group
from librarian.core.indexers import (
    ANALYZER_COMMANDS,
    ENVIRONMENT_INPUTS,
    INDEXERS,
    PYPROJECT,
    PYTHON_INDEXER,
    index_setting,
)
from librarian.core.keys import AnalyzerInputs, AnalyzerSetting, Indexed
from librarian.core.selection import (
    Closure,
    Exactly,
    Reached,
    Settings,
    Under,
    Uses,
    node_path,
    select,
)
from librarian.core.settings import Named, Setting
from librarian.core.symbols import SymbolId
from librarian.core.tree import ROOT, File
from librarian.core.units import (
    InFile,
    InPart,
    Local,
    Mutant,
    NamedTest,
    TestCase,
    Whole,
)
lazy from librarian.core.declarations import Product
lazy from librarian.core.declared_reads import Reach
lazy from librarian.core.digests import Digest, FileDigest
lazy from librarian.core.holds import Read
lazy from librarian.core.indexers import Indexer
lazy from librarian.core.keys import Invocation, Snapshot
lazy from librarian.core.scip import IndexerPin
lazy from librarian.core.selection import Selection
lazy from librarian.core.settings import KeyPath
lazy from librarian.core.tree import RepoPath
lazy from librarian.core.units import Subject, Unit

PYTHON_PROJECT_TOOLS: Final = FrozenOrderedSet((
    "pyright",
    "uv",
    "setuptools",
    "hatch",
    "poetry",
    "pdm",
    "maturin",
))


@final
@record
class AnalyzerSelection:
    graph_paths: FrozenOrderedSet[RepoPath]
    inputs: AnalyzerInputs


type ScopeAnalyzers = Callable[[Unit, OrderedSequence[Read]], AnalyzerSelection]
NO_ANALYZERS: Final = AnalyzerInputs(
    index=Indexed(commands=FrozenList()), indexers=FrozenList()
)


def subject_path(subject: Subject) -> RepoPath:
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


def _graph_read(selection: Selection) -> bool:
    return isinstance(selection, Uses | Closure | Reached)


def _path_selection(
    reach: Reach,
) -> Callable[[Selection], FrozenOrderedSet[RepoPath]]:
    snapshot = reach.snapshot

    @cache
    def paths(selection: Selection) -> FrozenOrderedSet[RepoPath]:
        match selection:
            case Reached(of=of):
                return FrozenOrderedSet(
                    closure_paths(closed(of, reach=reach), reach=reach)
                )
            case _:
                found = FrozenOrderedSet(
                    node_path(node)
                    for node in select(
                        selection, tree=snapshot.tree, graph=snapshot.graph
                    )
                )
        match selection:
            case Uses(of=of) | Closure(step=Uses(of=of)):
                return found | paths(of)
            case _:
                return found

    return paths


def _resolution(
    indexer: Indexer,
    *,
    snapshot: Snapshot,
    settings: OrderedSequence[tuple[RepoPath, FileDigest]],
) -> Iterator[AnalyzerSetting]:
    for path, digest in settings:
        if indexer.resolves(PurePosixPath(*path.parts)):
            yield AnalyzerSetting(target=path, digest=digest.content)
        elif indexer is PYTHON_INDEXER and path.name == PYPROJECT:
            yield from _python_project(
                path, snapshot=snapshot, content=digest.content
            )


def _project_setting(section: KeyPath) -> bool:
    match section.parts:
        case [Named(name="project" | "build-system" | "dependency-groups"), *_]:
            return True
        case [Named(name="tool"), Named(name=name), *_]:
            return name in PYTHON_PROJECT_TOOLS
        case _:
            return False


def _python_project(
    path: RepoPath, *, snapshot: Snapshot, content: Digest
) -> Iterator[AnalyzerSetting]:
    settings = snapshot.graph.configs.settings.get(path)
    file = snapshot.tree.file(path)
    if not settings or not isinstance(file, File):
        yield AnalyzerSetting(target=path, digest=content)
        return
    chosen = (
        AnalyzerSetting(target=Setting(file=file, path=section), digest=digest)
        for section, digest in settings.items()
        if _project_setting(section)
    )
    yield from sorted(chosen, key=_target_name)


def _target_name(setting: AnalyzerSetting) -> str:
    return str(setting.target)


def named_analyzers(
    inputs: AnalyzerInputs,
) -> Iterator[tuple[Invocation, IndexerPin]]:
    pins = FrozenOrderedDict((pin.name, pin) for pin in inputs.indexers)
    commands = (
        inputs.index.commands if isinstance(inputs.index, Indexed) else ()
    )
    yield from (
        (command, pin)
        for command in commands
        if (indexer := ANALYZER_COMMANDS.get(command.arguments)) is not None
        and (pin := pins.get(indexer.pin.name)) is not None
    )


def _matches(indexer: Indexer, *, path: RepoPath) -> bool:
    return (
        indexer.matches(str(path))
        or indexer.resolves(PurePosixPath(*path.parts))
        or (indexer is PYTHON_INDEXER and path.name in ENVIRONMENT_INPUTS)
    )


def _graph_paths(
    unit: Unit,
    *,
    reads: OrderedSequence[Read],
    paths: Callable[[Selection], FrozenOrderedSet[RepoPath]],
) -> FrozenOrderedSet[RepoPath]:
    return FrozenOrderedSet((
        *(
            (subject_path(unit.subject),)
            if not isinstance(unit.check.reach, Local)
            else ()
        ),
        *(
            path
            for read in reads
            if _graph_read(read.selection)
            for path in paths(read.selection)
        ),
    ))


def _build_paths(
    reads: OrderedSequence[Read],
    *,
    paths: Callable[[Selection], FrozenOrderedSet[RepoPath]],
) -> Iterator[RepoPath]:
    yield from (
        path
        for read in reads
        if isinstance(read.selection, Exactly | Under | Settings)
        for path in paths(read.selection)
    )


def _settings_files(
    snapshot: Snapshot,
) -> FrozenList[tuple[RepoPath, FileDigest]]:
    return FrozenList(
        sorted(
            (
                entry
                for entry in snapshot.files.items()
                if index_setting(_path_name(entry))
            ),
            key=_path_name,
        )
    )


def _path_name(entry: tuple[RepoPath, FileDigest]) -> str:
    path, _ = entry
    return str(path)


type SelectAnalyzers = Callable[
    [OrderedSet[RepoPath], OrderedSet[RepoPath]], AnalyzerInputs
]


def _transitive_inputs(
    paths: OrderedSet[RepoPath],
    *,
    upstream: OrderedMapping[RepoPath, FrozenOrderedSet[RepoPath]],
) -> OrderedSet[RepoPath]:
    expanded = FrozenOrderedSet(paths) | FrozenOrderedSet(
        source for path in paths for source in upstream.get(path, ())
    )
    return (
        _transitive_inputs(expanded, upstream=upstream)
        if expanded != paths
        else paths
    )


def _product_consumers(product: Product) -> Iterator[RepoPath]:
    yield product.artifact
    yield from (
        target.path if isinstance(target, SymbolId) else target
        for target in product.consumers
    )
    yield from (setting.file.path for setting in product.verifies)


def _product_paths(
    product: Product, *, snapshot: Snapshot
) -> Iterator[tuple[RepoPath, RepoPath]]:
    consumers = FrozenOrderedSet(_product_consumers(product))
    sources = (
        source
        for name in product.inputs
        for source in product_inputs(
            name, tree=snapshot.tree, files=snapshot.files
        )
    )
    yield from (
        (consumer, source) for source in sources for consumer in consumers
    )


def _product_sources(
    snapshot: Snapshot,
) -> OrderedMapping[RepoPath, FrozenOrderedSet[RepoPath]]:
    products = snapshot.declarations.products
    if isinstance(products, Misdeclared):
        return FrozenOrderedDict()
    return group(
        pair
        for product in products
        for pair in _product_paths(product, snapshot=snapshot)
    )


def _indexed_selection(
    index: Indexed, *, snapshot: Snapshot
) -> SelectAnalyzers:
    commands = index.commands
    pins = snapshot.pins.indexers
    known = FrozenOrderedDict[Invocation, Indexer](
        (command, indexer)
        for command in commands
        if (indexer := ANALYZER_COMMANDS.get(command.arguments)) is not None
    )
    unidentified = any(command not in known for command in commands)
    uncertain_build = isinstance(snapshot.declarations.products, Misdeclared)
    resolution_specs = (
        INDEXERS if unidentified else FrozenOrderedSet(known.values())
    )
    settings = _settings_files(snapshot) if resolution_specs else FrozenList()
    resolution = FrozenOrderedDict(
        (
            indexer.pin.name,
            FrozenList(
                _resolution(indexer, snapshot=snapshot, settings=settings)
            ),
        )
        for indexer in resolution_specs
    )
    versions = FrozenOrderedSet(pin.name for pin in pins)
    all_commands = FrozenOrderedSet(commands)

    @cache
    def matching(path: RepoPath) -> OrderedSet[Invocation]:
        return FrozenOrderedSet(
            command
            for command, indexer in known.items()
            if _matches(indexer, path=path)
        )

    @cache
    def inputs(selected: OrderedSet[Invocation]) -> AnalyzerInputs:
        names = FrozenOrderedSet(
            indexer.pin.name
            for command in selected
            if (indexer := known.get(command)) is not None
        )
        scoped = FrozenList(
            pin for pin in pins if pin.name in names or unidentified
        )
        return AnalyzerInputs(
            index=Indexed(
                commands=FrozenList(
                    command for command in commands if command in selected
                )
            ),
            indexers=FrozenList(sorted(scoped, key=str)),
            settings=FrozenList(
                setting
                for name in sorted(resolution if unidentified else names)
                for setting in resolution.get(name, ())
            ),
        )

    @cache
    def covered(path: RepoPath) -> bool:
        return (
            path in snapshot.indexed_sources
            and path not in snapshot.syntax_errors
            and any(
                indexer.pin.name in versions
                for command in matching(path)
                if (indexer := known.get(command)) is not None
            )
        )

    def selected(
        graph: OrderedSet[RepoPath], build: OrderedSet[RepoPath]
    ) -> AnalyzerInputs:
        if (
            unidentified
            or uncertain_build
            or any(not covered(path) for path in graph)
            or any(not matching(path) for path in build)
        ):
            return inputs(all_commands)
        return inputs(
            FrozenOrderedSet(
                command for path in graph | build for command in matching(path)
            )
        )

    return selected


def analyzer_scope(reach: Reach) -> ScopeAnalyzers:
    snapshot = reach.snapshot
    pins = snapshot.pins
    paths = _path_selection(reach)
    products = _product_sources(snapshot)
    choose = (
        _indexed_selection(pins.index, snapshot=snapshot)
        if isinstance(pins.index, Indexed)
        else None
    )
    unindexed = AnalyzerInputs(index=pins.index, indexers=pins.indexers)

    @cache
    def product_support(path: RepoPath) -> OrderedSet[RepoPath]:
        seeds = FrozenOrderedSet((path,))
        return _transitive_inputs(seeds, upstream=products) - seeds

    def scope(unit: Unit, reads: OrderedSequence[Read]) -> AnalyzerSelection:
        graph = _graph_paths(unit, reads=reads, paths=paths)
        build = (
            FrozenOrderedSet(_build_paths(reads, paths=paths))
            if graph or products
            else FrozenOrderedSet()
        )
        upstream = (
            FrozenOrderedSet(
                source
                for path in graph | build
                for source in product_support(path)
            )
            if products
            else FrozenOrderedSet()
        )
        if not graph and not upstream:
            return AnalyzerSelection(graph_paths=graph, inputs=NO_ANALYZERS)
        profile = FrozenOrderedSet(unit.check.profile_files())
        relevant = FrozenOrderedSet(
            path
            for path in build
            if path not in profile or index_setting(str(path))
        )
        return AnalyzerSelection(
            graph_paths=graph,
            inputs=choose(graph, relevant | upstream)
            if choose is not None
            else unindexed,
        )

    return scope
