from enum import Enum, auto
from functools import cached_property
from itertools import chain
from typing import Final, assert_never, final, override
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record, stateful
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.analyzers import analyzer_scope, subject_path
from librarian.core.closures import members, own
from librarian.core.collection import PYTEST_CONFIGS
from librarian.core.declarations import AlwaysRuns, Limit
from librarian.core.declared_reads import (
    Reach,
    always_runs,
    closed,
    closure_paths,
    declared_reaching,
    test_reads,
)
from librarian.core.digests import Mode
from librarian.core.edges import ALL_KINDS, Site
from librarian.core.hermetic import (
    MissingProfile,
    ProfileInputUnavailable,
    ProfileUnavailable,
    RunnerProfile,
    uncontrolled,
)
from librarian.core.holds import (
    NO_READ_VERSIONS,
    Aspect,
    Read,
    digested,
    unit_keyer,
    versioned_reads,
)
from librarian.core.indexers import expected_index_input
from librarian.core.keys import AnalysisScope
from librarian.core.probes import (
    LOCK_NAMES,
    ImportProbes,
    Probe,
    config_probe,
    lookup_digests,
    scanned,
)
from librarian.core.recordings import file_cases
from librarian.core.selection import (
    CONFTESTS,
    Closure,
    Defines,
    Exactly,
    Locked,
    One,
    Reached,
    Settings,
    Under,
    Union,
    UnknownName,
    Unparsed,
    Uses,
    all_symbols,
    conftests,
    enclosing,
    files_of,
    package_inits,
    probed_inits,
    select,
    symbols_of,
    unknown_names,
    unparsed_in,
)
from librarian.core.settings import ROOT_KEY, ConfigKey, Named
from librarian.core.symbols import Constant, SymbolId, TopLevel
from librarian.core.tree import (
    ROOT,
    Directory,
    File,
    NotADirectory,
    RepoPath,
    Untracked,
)
from librarian.core.units import (
    Check,
    Composed,
    Included,
    InFile,
    InPart,
    Interface,
    Local,
    Mutant,
    NamedTest,
    Projection,
    Recorded,
    RuleCode,
    RuleFile,
    RuleGroup,
    RuleTool,
    TestCase,
    Unit,
    Unsupported,
    Whole,
)
lazy from librarian.core.analyzers import AnalyzerSelection, ScopeAnalyzers
lazy from librarian.core.holds import ReadVersions, UnitKeyer
lazy from librarian.core.imports import UncertainImport
lazy from librarian.core.keys import AnalyzerInputs, Key, Snapshot
lazy from librarian.core.probes import Lookup
lazy from librarian.core.selection import Graph, Selection
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.tree import FileTree
lazy from librarian.core.units import Rule, Subject, Tool

SIGNATURES: Final = FrozenOrderedSet[Site](Site.SIGNATURE)
PYTEST_SECTION: Final = ROOT_KEY.child(Named(name=ConfigKey("tool"))).child(
    Named(name=ConfigKey("pytest"))
)
WHOLE_FILE: Final = ""


def _rule_reads(rule: Rule, *, tree: FileTree) -> OrderedSequence[Read]:
    match rule:
        case RuleFile(file=file):
            return FrozenList(
                Read(selection=Exactly(file=file), aspect=Aspect.BODY)
            )
        case RuleCode(symbol=symbol):
            own = One(symbol=symbol)
            uses = Uses(kinds=ALL_KINDS, of=own, within=all_symbols(tree))
            return FrozenList(
                Read(selection=own, aspect=Aspect.BODY),
                Read(selection=Closure(step=uses), aspect=Aspect.BODY),
            )
        case RuleTool():
            return FrozenList()
        case RuleGroup(rules=rules):
            return FrozenList.of(
                read for each in rules for read in _rule_reads(each, tree=tree)
            )
        case _:
            assert_never(rule)


def _check_reads(check: Check, *, tree: FileTree) -> FrozenList[Read]:
    return FrozenList(
        *_rule_reads(check.rule, tree=tree),
        *(
            Read(selection=settings, aspect=Aspect.BODY)
            for settings in check.config
        ),
    )


def _under(
    found: Directory | Untracked | NotADirectory,
) -> FrozenList[Read] | Untracked | NotADirectory:
    match found:
        case Directory():
            return FrozenList(
                Read(selection=Under(directory=found), aspect=Aspect.BODY)
            )
        case _:
            return found


def _included(
    inputs: Included,
    *,
    snapshot: Snapshot,
) -> OrderedSequence[Read] | Untracked:
    tree = snapshot.tree
    files = FrozenOrderedSet.of(
        file
        for path in inputs.paths
        if (node := tree.nodes.get(path)) is not None
        for file in (
            (node,)
            if isinstance(node, File)
            else files_of(
                select(Under(directory=node), tree=tree, graph=snapshot.graph)
            )
        )
    )
    missing = next(
        (path for path in inputs.paths if path not in tree.nodes),
        None,
    )
    if missing is not None:
        return Untracked(path=missing)
    if absent := next(
        (file.path for file in files if file.path not in snapshot.files), None
    ):
        return Untracked(path=absent)
    return FrozenList.of(
        Read(selection=Exactly(file=file), aspect=Aspect.BODY) for file in files
    )


def _local(
    unit: Unit,
    *,
    local: Local,
    snapshot: Snapshot,
) -> OrderedSequence[Read] | Unsupported | Untracked | NotADirectory:
    match unit.subject:
        case InPart(part=part):
            match snapshot.tree.directory(part.path):
                case Directory():
                    pass
                case absent:
                    return absent
        case _:
            pass
    match local.inputs:
        case Included(paths=paths) as inputs if paths and isinstance(
            unit.subject, InPart | Whole
        ):
            return _included(inputs, snapshot=snapshot)
        case Projection(digest=digest) if digest and isinstance(
            unit.subject, InPart | Whole
        ):
            return FrozenList()
        case None:
            return _subject_reads(unit.subject, tree=snapshot.tree)
        case _:
            return Unsupported(reach=local, subject=unit.subject)


def _subject_reads(
    subject: Subject,
    *,
    tree: FileTree,
) -> FrozenList[Read] | Unsupported | Untracked | NotADirectory:
    match subject:
        case InFile(file=file):
            return FrozenList(
                Read(selection=Exactly(file=file), aspect=Aspect.BODY)
            )
        case Whole():
            return _under(tree.root)
        case InPart(part=part):
            return _under(tree.directory(part.path))
        case TestCase() | NamedTest() | Mutant():
            return Unsupported(reach=Local(), subject=subject)
        case _:
            assert_never(subject)


def _composed(
    reach: Composed,
    *,
    subject: Subject,
) -> FrozenList[Read] | Unsupported:
    match subject:
        case Mutant(symbol=symbol):
            return FrozenList(
                Read(selection=One(symbol=symbol), aspect=Aspect.BODY)
            )
        case Whole() | InPart() | InFile() | TestCase() | NamedTest():
            return Unsupported(reach=reach, subject=subject)
        case _:
            assert_never(subject)


def _interface(
    subject: Subject,
    *,
    tree: FileTree,
) -> FrozenList[Read | Lookup] | Unsupported:
    match subject:
        case InFile(file=file):
            own = Exactly(file=file)
            within = all_symbols(tree)
            used = Uses(kinds=ALL_KINDS, of=Defines(of=own), within=within)
            closed = Closure(
                step=Uses(
                    kinds=ALL_KINDS, of=used, within=within, sites=SIGNATURES
                )
            )
            return FrozenList(
                Read(selection=own, aspect=Aspect.BODY),
                Read(selection=Locked(of=own), aspect=Aspect.BODY),
                config_probe(file.path.parent, names=LOCK_NAMES),
                *(
                    Read(selection=selection, aspect=aspect)
                    for aspect in (Aspect.SIGNATURE, Aspect.MEMBERS)
                    for selection in (used, closed)
                ),
            )
        case Whole() | InPart() | TestCase() | NamedTest() | Mutant():
            return Unsupported(reach=Interface(), subject=subject)
        case _:
            assert_never(subject)


def _setup_symbols(path: RepoPath, *, graph: Graph) -> OrderedSequence[Symbol]:
    return FrozenList.of(
        each
        for each in graph.defines.get(path, ())
        if isinstance(each, TopLevel | Constant)
    )


def _config_read(file: File) -> Read:
    match file.path.parts:
        case [*_, "pyproject.toml"]:
            return Read(
                selection=Settings(of=Exactly(file=file), under=PYTEST_SECTION),
                aspect=Aspect.BODY,
            )
        case _:
            return Read(selection=Exactly(file=file), aspect=Aspect.BODY)


def _pytest_setup(file: File, *, snapshot: Snapshot) -> OrderedSequence[Read]:
    tree = snapshot.tree
    return FrozenList.of(
        _config_read(found)
        for path in enclosing(file.path, names=PYTEST_CONFIGS, tree=tree)
        if isinstance(found := tree.file(path), File)
    )


def _runner(file: File, *, snapshot: Snapshot) -> OrderedSequence[Read]:
    tree = snapshot.tree
    return FrozenList.of(
        Read(
            selection=Settings(of=Exactly(file=lock), under=key),
            aspect=Aspect.BODY,
        )
        for path, key in snapshot.graph.configs.runner_of(file.path)
        if isinstance(lock := tree.file(path), File)
    )


def _setup_probe(file: File, *, tree: FileTree) -> Probe:
    configs = config_probe(
        file.path.parent, names=PYTEST_CONFIGS | CONFTESTS | LOCK_NAMES
    )
    return Probe(
        paths=configs.paths
        | FrozenOrderedSet.of(probed_inits(file.path, tree=tree))
    )


def _test_reads(
    seed: Selection,
    *,
    file: File | None,
    reach: Reach,
) -> FrozenList[Read | Lookup]:
    snapshot = reach.snapshot
    tree, graph = snapshot.tree, snapshot.graph
    setup = (
        _setup_paths(file, tree=tree)
        if file is not None
        else FrozenOrderedSet[RepoPath]()
    )
    seeds = FrozenList(
        seed,
        *(
            One(symbol=each)
            for path in setup
            for each in _setup_symbols(path, graph=graph)
        ),
    )
    return FrozenList(
        *test_reads(seeds, reach=reach),
        *(
            (
                *_pytest_setup(file, snapshot=snapshot),
                *_runner(file, snapshot=snapshot),
                _setup_probe(file, tree=tree),
            )
            if file is not None
            else ()
        ),
    )


def _tested(
    subject: Subject,
    *,
    reach: Reach,
) -> FrozenList[Read | Lookup] | Unsupported:
    match subject:
        case TestCase(test=test):
            found = reach.snapshot.tree.file(test.id.path)
            return _test_reads(
                One(symbol=test),
                file=found if isinstance(found, File) else None,
                reach=reach,
            )
        case NamedTest(file=file):
            return _test_reads(
                Defines(of=Exactly(file=file)), file=file, reach=reach
            )
        case Whole() | InPart() | InFile() | Mutant():
            return Unsupported(reach=Recorded(), subject=subject)
        case _:
            assert_never(subject)


type Unreached = Unsupported | Untracked | NotADirectory


def _reached(
    unit: Unit,
    *,
    reach: Reach,
) -> OrderedSequence[Read | Lookup] | Unreached:
    snapshot = reach.snapshot
    match kind := unit.check.reach:
        case Local():
            return _local(unit, local=kind, snapshot=snapshot)
        case Interface():
            return _interface(unit.subject, tree=snapshot.tree)
        case Recorded():
            return _tested(unit.subject, reach=reach)
        case Composed():
            return _composed(kind, subject=unit.subject)
        case _:
            assert_never(kind)


def _directory(subject: Subject) -> RepoPath:
    match subject:
        case Whole():
            return ROOT
        case InPart(part=part):
            return part.path
        case InFile(file=file) | NamedTest(file=file):
            return file.path.parent
        case TestCase(test=symbol) | Mutant(symbol=symbol):
            return symbol.id.path.parent
        case _:
            assert_never(subject)


def _declared(tool: Tool, *, subject: Subject) -> FrozenList[Lookup]:
    directory = _directory(subject)
    configs = (
        (config_probe(directory, names=tool.configs),) if tool.configs else ()
    )
    return FrozenList(
        *configs, *(scanned(scan, directory=directory) for scan in tool.scans)
    )


def _probes(
    unit: Unit,
    *,
    reached: OrderedSequence[Read | Lookup],
) -> OrderedSet[Lookup]:
    match unit.check.reach:
        case Local(inputs=Included()):
            return FrozenOrderedSet.of(
                lookup
                for item in reached
                if isinstance(item, Read)
                and isinstance(item.selection, Exactly)
                for lookup in _declared(
                    unit.check.tool, subject=InFile(file=item.selection.file)
                )
            )
        case _:
            return FrozenOrderedSet.of(
                _declared(unit.check.tool, subject=unit.subject)
            )


def _projected(unit: Unit) -> bool:
    check = unit.check
    return (
        isinstance(unit.subject, Whole | InPart)
        and isinstance(check.reach, Local)
        and isinstance(check.reach.inputs, Projection)
        and isinstance(check.rule, RuleTool)
        and check.execution is None
        and all(isinstance(item.of, Exactly | Under) for item in check.config)
    )


def unit_reads(
    unit: Unit,
    *,
    reach: Reach,
) -> FrozenList[Read | Lookup] | Unreached:
    snapshot = reach.snapshot
    if snapshot.scope is AnalysisScope.PROJECTED and not _projected(unit):
        return Unsupported(reach=unit.check.reach, subject=unit.subject)
    match _reached(unit, reach=reach):
        case Unsupported() | Untracked() | NotADirectory() as unreached:
            return unreached
        case reached:
            return FrozenList(
                *_check_reads(unit.check, tree=snapshot.tree),
                *reached,
                *_probes(unit, reached=reached),
            )


def _setup_paths(file: File, *, tree: FileTree) -> FrozenOrderedSet[RepoPath]:
    return FrozenOrderedSet(
        *conftests(file, tree=tree), *package_inits(file.path, tree=tree)
    )


@final
@record
class _TestFile:
    file: File
    setup: FrozenOrderedSet[RepoPath]
    cases: FrozenOrderedDict[SymbolId, int] | None
    defined: int


@final
@stateful
class Keying:
    reach: Reach
    tests: FrozenList[_TestFile]
    toplevels: int


def _case_ids(file: File, *, snapshot: Snapshot) -> FrozenList[SymbolId] | None:
    names = file_cases(
        file.path,
        graph=snapshot.graph,
        collection=snapshot.collection.for_path(file.path),
    )
    return (
        FrozenList.of(name.test for name in names)
        if names is not None
        else None
    )


def _subjects(
    file: File,
    *,
    ids: Iterable[SymbolId] | None,
    snapshot: Snapshot,
) -> Iterator[NamedTest | TestCase]:
    if ids is None:
        yield NamedTest(file=file, name=WHOLE_FILE)
        return
    yield from (
        TestCase(test=found, case=None)
        for hit in ids
        if (found := snapshot.graph.by_id.get(hit)) is not None
    )


def test_subjects(
    file: File,
    *,
    snapshot: Snapshot,
) -> Iterator[NamedTest | TestCase]:
    return _subjects(
        file, ids=_case_ids(file, snapshot=snapshot), snapshot=snapshot
    )


def _test_file(file: File, *, reach: Reach) -> _TestFile:
    graph = reach.snapshot.graph
    names = _case_ids(file, snapshot=reach.snapshot)
    return _TestFile(
        file=file,
        setup=_setup_paths(file, tree=reach.snapshot.tree),
        cases=FrozenOrderedDict.of_pairs(
            (name, own(FrozenList(name), closures=reach.forward))
            for name in names
        )
        if names is not None
        else None,
        defined=own(
            FrozenList.of(each.id for each in graph.defines.get(file.path, ())),
            closures=reach.forward,
        ),
    )


def keying(reach: Reach) -> Keying:
    snapshot = reach.snapshot
    forward = reach.forward
    tests = FrozenList.of(
        _test_file(node, reach=reach)
        for node in snapshot.tree.nodes.values()
        if isinstance(node, File) and snapshot.collection.includes(node)
    )
    setup = FrozenOrderedSet.of(path for test in tests for path in test.setup)
    return Keying(
        reach=reach,
        tests=tests,
        toplevels=reach.modules
        | own(
            FrozenList.of(
                each.id
                for path in setup
                for each in _setup_symbols(path, graph=snapshot.graph)
            ),
            closures=forward,
        ),
    )


class TestScope(Enum):
    REACHED_ONLY = auto()
    WHOLE_FILE = auto()


def _reached_tests(
    test: _TestFile,
    *,
    reached: int,
    include: TestScope,
    reach: Reach,
) -> OrderedSequence[TestCase | NamedTest]:
    match test.cases:
        case None:
            if include is TestScope.REACHED_ONLY and not test.defined & reached:
                return FrozenList()
            hits = None
        case cases:
            hits = (
                each
                for each, bit in cases.items()
                if include is TestScope.WHOLE_FILE or bit & reached
            )
    return FrozenList.of(
        _subjects(test.file, ids=hits, snapshot=reach.snapshot)
    )


def candidates(
    symbol: Symbol,
    *,
    keying: Keying,
) -> OrderedSequence[TestCase | NamedTest]:
    reach = keying.reach
    reached = declared_reaching(symbol.id, reach=reach)
    setup = FrozenOrderedSet.of(
        each.path
        for each in members(reached & keying.toplevels, closures=reach.backward)
    )
    return FrozenList.of(
        subject
        for test in keying.tests
        for subject in _reached_tests(
            test,
            reached=reached,
            include=TestScope.REACHED_ONLY
            if setup.isdisjoint(test.setup)
            else TestScope.WHOLE_FILE,
            reach=reach,
        )
    )


@final
@record
class Unindexed:
    path: RepoPath

    @override
    def __str__(self) -> str:
        return f"no index resolves the symbols of {self.path}"


type Unkeyable = (
    Unreached
    | UnknownName
    | Unparsed
    | Unindexed
    | AlwaysRuns
    | UncertainImport
)
type UnitKey = Key | Unkeyable


def _profile_file(path: RepoPath, *, snapshot: Snapshot) -> File | None:
    found = snapshot.tree.file(path)
    digest = snapshot.files.get(path)
    match found:
        case File() if (digest is not None) and (
            digest.mode is not Mode.SYMLINK
        ):
            return found
        case _:
            pass
    return None


def _profile_reads(
    check: Check,
    *,
    snapshot: Snapshot,
) -> OrderedSequence[Read] | AlwaysRuns:
    files = FrozenOrderedDict.of_pairs(
        (path, _profile_file(path, snapshot=snapshot))
        for path in FrozenOrderedSet.of(check.profile_files())
    )
    if missing := next(
        (path for path, file in files.items() if file is None), None
    ):
        return AlwaysRuns(execution=ProfileInputUnavailable(path=missing))
    return FrozenList.of(
        Read(selection=Exactly(file=file), aspect=Aspect.BODY)
        for file in files.values()
        if file is not None
    )


def _unknown(reads: Iterable[Read], *, graph: Graph) -> UnknownName | None:
    unknown = (
        missing
        for read in reads
        for missing in unknown_names(read.selection, graph=graph)
    )
    return next(unknown, None)


def _unparsed_in(read: Read, *, reach: Reach) -> Unparsed | None:
    snapshot = reach.snapshot
    errors = snapshot.syntax_errors
    match read.selection:
        case Reached(of=of) if errors:
            paths = closure_paths(closed(of, reach=reach), reach=reach)
            return next(
                (Unparsed(path=path) for path in paths if path in errors), None
            )
        case _:
            return unparsed_in(
                read.selection,
                errors=errors,
                tree=snapshot.tree,
                graph=snapshot.graph,
            )


def _unparsed(reads: Iterable[Read], *, reach: Reach) -> Unparsed | None:
    unparsed = (_unparsed_in(read, reach=reach) for read in reads)
    return next((found for found in unparsed if found is not None), None)


def _stepped(selection: Selection) -> OrderedSequence[Selection]:
    match selection:
        case Uses(of=of):
            return FrozenList(of, *_stepped(of))
        case Closure(step=Uses() as step):
            return _stepped(step)
        case Union(parts=parts):
            return FrozenList.of(
                each for part in parts for each in _stepped(part)
            )
        case _:
            return FrozenList()


def _stepped_paths(
    selection: Selection,
    *,
    reach: Reach,
) -> OrderedSet[RepoPath]:
    snapshot = reach.snapshot
    match selection:
        case Reached(of=of):
            return closure_paths(closed(of, reach=reach), reach=reach)
        case _:
            return FrozenOrderedSet.of(
                symbol.id.path
                for each in _stepped(selection)
                for symbol in symbols_of(
                    select(each, tree=snapshot.tree, graph=snapshot.graph)
                )
            )


def _unindexed(reads: Iterable[Read], *, reach: Reach) -> Unindexed | None:
    found = (
        Unindexed(path=path)
        for read in reads
        for path in _stepped_paths(read.selection, reach=reach)
        if not expected_index_input(str(path))
        and path not in reach.snapshot.indexed_sources
    )
    return next(found, None)


def _missing_input(
    target: RepoPath | SymbolId,
    *,
    snapshot: Snapshot,
) -> Untracked | Unparsed | AlwaysRuns | None:
    path = target.path if isinstance(target, SymbolId) else target
    match snapshot.tree.file(path):
        case File() if path in snapshot.files:
            pass
        case _:
            return Untracked(path=path)
    match target:
        case SymbolId() if target not in snapshot.graph.by_id:
            if path in snapshot.syntax_errors:
                return Unparsed(path=path)
            return AlwaysRuns(limits=FrozenOrderedSet(Limit.MISSING_DEFINITION))
        case _:
            pass
    return None


def _required(unit: Unit) -> Iterator[RepoPath | SymbolId]:
    match unit.subject:
        case TestCase(test=symbol) | Mutant(symbol=symbol):
            yield symbol.id
        case InFile(file=file) | NamedTest(file=file):
            yield file.path
        case Whole() | InPart():
            pass
        case _:
            assert_never(unit.subject)
    yield from _rule_inputs(unit.check.rule)


def _rule_inputs(rule: Rule) -> Iterator[RepoPath | SymbolId]:
    match rule:
        case RuleFile(file=file):
            yield file.path
        case RuleCode(symbol=symbol):
            yield symbol.id
        case RuleGroup(rules=rules):
            yield from (
                target for item in rules for target in _rule_inputs(item)
            )
        case RuleTool():
            return
        case _:
            assert_never(rule)


def _unavailable(
    unit: Unit,
    *,
    snapshot: Snapshot,
) -> Untracked | Unparsed | AlwaysRuns | None:
    return next(
        (
            reason
            for target in _required(unit)
            if (reason := _missing_input(target, snapshot=snapshot)) is not None
        ),
        None,
    )


def _uncertain(
    unit: Unit,
    *,
    reads: Iterable[Read | Lookup],
    snapshot: Snapshot,
) -> UncertainImport | None:
    if not snapshot.uncertain_imports:
        return None
    roots = snapshot.collection.for_path(subject_path(unit.subject)).pythonpath
    importers = chain.from_iterable(
        read.importers for read in reads if isinstance(read, ImportProbes)
    )
    return next(
        (
            conflict
            for symbol in importers
            for conflict in snapshot.uncertain_imports.get(symbol, ())
            if not conflict.resolved_by(roots)
        ),
        None,
    )


def _checked_reads(
    unit: Unit,
    *,
    reach: Reach,
) -> FrozenList[Read | Lookup] | Unkeyable:
    snapshot = reach.snapshot
    profile = _profile_reads(unit.check, snapshot=snapshot)
    match profile:
        case AlwaysRuns():
            return profile
        case _:
            pass
    match unit_reads(unit, reach=reach):
        case Unsupported() | Untracked() | NotADirectory() as unreached:
            return unreached
        case found:
            selected = FrozenList(*found, *profile)
            reads = FrozenList.of(
                each for each in selected if isinstance(each, Read)
            )
            missing = (
                _unavailable(unit, snapshot=snapshot)
                or _unknown(reads, graph=snapshot.graph)
                or _unparsed(reads, reach=reach)
                or _unindexed(reads, reach=reach)
                or _uncertain(unit, reads=found, snapshot=snapshot)
            )
            return missing if missing is not None else selected


@final
@record
class _KeyInputs:
    digests: FrozenOrderedDict[Read | Lookup, Key]
    scopes: FrozenOrderedDict[Unit, AnalyzerSelection]


def _keyed(
    unit: Unit,
    *,
    found: OrderedSequence[Read | Lookup] | Unkeyable,
    covering: OrderedSequence[UnitKey],
    inputs: _KeyInputs,
    key_for: UnitKeyer,
) -> UnitKey:
    match found:
        case OrderedSequence() as reads:
            blocked = next(
                (each for each in covering if not isinstance(each, str)), None
            )
            if blocked is not None:
                return blocked
            if not (scope := inputs.scopes.get(unit)):
                return AlwaysRuns(
                    limits=FrozenOrderedSet(Limit.SOURCE_COVERAGE)
                )
            return key_for(
                unit,
                analyzers=scope.inputs,
                reads=FrozenList(
                    *digested(reads, digests=inputs.digests),
                    *(each for each in covering if isinstance(each, str)),
                ),
            )
        case refused:
            return refused


@final
@record
class ReadPlan:
    declared: FrozenOrderedDict[Unit, AlwaysRuns]
    found: FrozenOrderedDict[Unit, FrozenList[Read | Lookup] | Unkeyable]
    covered: FrozenOrderedDict[Unit, FrozenList[Unit]]
    scopes: FrozenOrderedDict[Unit, AnalyzerSelection]

    def eligible(
        self,
        fingerprints: OrderedMapping[Unit, UnitKey],
    ) -> FrozenOrderedDict[Unit, UnitKey]:
        static = FrozenOrderedDict.of(fingerprints)
        if not self.declared:
            return static
        withheld = FrozenOrderedDict.of_pairs(
            (unit, reason)
            for unit, reason in self.declared.items()
            if isinstance(fingerprints.get(unit), str)
        )
        return static | withheld

    def reads(self) -> Iterator[Read | Lookup]:
        yield from (
            read
            for inputs in self.found.values()
            if isinstance(inputs, FrozenList)
            for read in inputs
        )

    def analyzers(self, unit: Unit) -> AnalyzerInputs | None:
        scope = self.scopes.get(unit)
        return scope.inputs if scope is not None else None


@final
@record
class Keyed:
    plan: ReadPlan
    digests: FrozenOrderedDict[Read | Lookup, Key]
    tested: FrozenOrderedDict[Unit, UnitKey]
    fingerprints: FrozenOrderedDict[Unit, UnitKey]
    keys: FrozenOrderedDict[Unit, UnitKey]


def _analyzer_scopes(
    found: OrderedMapping[Unit, FrozenList[Read | Lookup] | Unkeyable],
    *,
    scope: ScopeAnalyzers,
) -> Iterator[tuple[Unit, AnalyzerSelection]]:
    yield from (
        (
            unit,
            scope(
                unit,
                FrozenList.of(read for read in reads if isinstance(read, Read)),
            ),
        )
        for unit, reads in found.items()
        if isinstance(reads, FrozenList)
    )


def _covering(
    wanted: OrderedSet[Unit],
    *,
    reach: Reach,
) -> Iterator[tuple[Unit, FrozenList[Unit]]]:
    if not (
        composed := FrozenList.of(
            (unit, kind.by, subject.symbol)
            for unit in wanted
            if isinstance(kind := unit.check.reach, Composed)
            if isinstance(subject := unit.subject, Mutant)
        )
    ):
        return
    tests = keying(reach)
    yield from (
        (
            unit,
            FrozenList.of(
                Unit(check=by, subject=each)
                for each in candidates(symbol, keying=tests)
            ),
        )
        for unit, by, symbol in composed
    )


@final
@record
class _ReadBatch:
    reads: FrozenList[Read | Lookup]
    digests: FrozenOrderedDict[Read | Lookup, Key]
    versions: ReadVersions


@final
class ReadAnalysis:
    def __init__(
        self,
        snapshot: Snapshot,
        *,
        previous: ReadVersions = NO_READ_VERSIONS,
    ) -> None:
        self.reach = Reach(snapshot)
        self._last = _ReadBatch(
            reads=FrozenList(), digests=FrozenOrderedDict(), versions=previous
        )

    def refreshed(self, snapshot: Snapshot) -> ReadAnalysis:
        before = self.reach.snapshot
        if snapshot is before or (
            snapshot.tree is before.tree
            and snapshot.graph is before.graph
            and snapshot.files is before.files
            and snapshot == before
        ):
            return self
        return ReadAnalysis(snapshot, previous=self._last.versions)

    @cached_property
    def _scope(self) -> ScopeAnalyzers:
        return analyzer_scope(self.reach)

    def plan(self, wanted: OrderedSet[Unit]) -> ReadPlan:
        reach = self.reach
        covered = FrozenOrderedDict.of_pairs(_covering(wanted, reach=reach))
        tests = chain.from_iterable(covered.values())
        found = FrozenOrderedDict.of_pairs(
            (unit, _checked_reads(unit, reach=reach))
            for unit in FrozenOrderedSet(*wanted, *tests)
        )
        declared = FrozenOrderedDict.of_pairs(
            (unit, reason)
            for unit in found
            if (
                reason := always_runs(
                    unit.subject, declarations=reach.snapshot.declarations
                )
            )
            is not None
        )
        parents = FrozenOrderedDict.of_pairs(
            (unit, reason)
            for unit, children in covered.items()
            for child in children
            if (reason := declared.get(child)) is not None
        )
        return ReadPlan(
            declared=declared | parents,
            found=found,
            covered=covered,
            scopes=FrozenOrderedDict.of_pairs(
                _analyzer_scopes(found, scope=self._scope)
            ),
        )

    def _digests(self, plan: ReadPlan) -> FrozenOrderedDict[Read | Lookup, Key]:
        unique = FrozenOrderedSet.of(plan.reads())
        reads = FrozenList.of(unique)
        last = self._last
        if last.reads == reads:
            return last.digests
        snapshot = self.reach.snapshot
        versioned = versioned_reads(
            (read for read in reads if isinstance(read, Read)),
            snapshot=snapshot,
            previous=last.versions,
        )
        lookups = lookup_digests(
            (read for read in reads if not isinstance(read, Read)),
            snapshot=snapshot,
        )
        digests = FrozenOrderedDict[Read | Lookup, Key](
            *versioned.digests.items(), *lookups.items()
        )
        self._last = _ReadBatch(
            reads=reads, digests=digests, versions=versioned.versions
        )
        return digests

    def key(self, units: Iterable[Unit]) -> Keyed:
        wanted = FrozenOrderedSet.of(units)
        plan = self.plan(wanted)
        key_for = unit_keyer(self.reach.snapshot.pins)
        inputs = _KeyInputs(digests=self._digests(plan), scopes=plan.scopes)
        flattened_values = chain.from_iterable(plan.covered.values())
        tests = FrozenOrderedSet.of(flattened_values)
        tested = FrozenOrderedDict.of_pairs(
            (
                test,
                _keyed(
                    test,
                    found=reads,
                    covering=FrozenList(),
                    inputs=inputs,
                    key_for=key_for,
                ),
            )
            for test, reads in plan.found.items()
            if test in tests
        )
        fingerprints = FrozenOrderedDict.of_pairs(
            (
                unit,
                _keyed(
                    unit,
                    found=reads,
                    covering=FrozenList.of(
                        key
                        for each in plan.covered.get(unit, FrozenList())
                        if (key := tested.get(each)) is not None
                    ),
                    inputs=inputs,
                    key_for=key_for,
                ),
            )
            for unit, reads in plan.found.items()
            if unit in wanted
        )
        return Keyed(
            plan=plan,
            digests=inputs.digests,
            tested=plan.eligible(tested),
            fingerprints=fingerprints,
            keys=plan.eligible(fingerprints),
        )


def execution_required(
    check: Check,
    *,
    enforced: OrderedSet[RunnerProfile],
) -> AlwaysRuns | None:
    if check.execution is None:
        return AlwaysRuns(execution=MissingProfile())
    if blocked := uncontrolled(check.execution):
        return AlwaysRuns(execution=blocked)
    match check.execution:
        case RunnerProfile() if check.execution not in enforced:
            return AlwaysRuns(
                execution=ProfileUnavailable(recipe=check.execution.recipe)
            )
        case _:
            pass
    match check.reach:
        case Composed():
            return execution_required(check.reach.by, enforced=enforced)
        case _:
            pass
    return None
