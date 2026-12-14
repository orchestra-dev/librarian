from typing import Final, assert_never, final
lazy from collections.abc import Mapping, Sequence

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedSet

from librarian.core.edges import Site
from librarian.core.holds import (
    Aspect,
    Read,
    digested,
    read_digests,
    unit_key,
    unit_keys_for_tests,
)
from librarian.core.mutants import MutantKeys
from librarian.core.recordings import file_cases, pytest_file
from librarian.core.selection import (
    Closure,
    Defines,
    Exactly,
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
    package_inits,
    reaching,
    unknown_names,
    unparsed_in,
)
from librarian.core.settings import ROOT_KEY, ConfigKey, Named
from librarian.core.symbols import TOPLEVEL, SymbolId
from librarian.core.tree import (
    Directory,
    File,
    NotADirectory,
    Segment,
    Untracked,
)
from librarian.core.units import (
    Check,
    Composed,
    InFile,
    InPart,
    Interface,
    Local,
    Mutant,
    NamedTest,
    Recorded,
    RuleCode,
    RuleFile,
    RuleTool,
    TestCase,
    Unit,
    Unsupported,
    Whole,
)
lazy from librarian.core.keys import Key, KeySession
lazy from librarian.core.selection import Graph, Selection
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.tree import FileTree, RepoPath
lazy from librarian.core.units import Rule, Subject

SIGNATURES: Final = FrozenOrderedSet((Site.SIGNATURE,))
PYTEST_SECTION: Final = ROOT_KEY.child(Named(name=ConfigKey("tool"))).child(
    Named(name=ConfigKey("pytest"))
)
PYTEST_CONFIGS: Final = FrozenOrderedSet((
    Segment("pyproject.toml"),
    Segment("pytest.ini"),
    Segment("tox.ini"),
    Segment("setup.cfg"),
))
WHOLE_FILE: Final = ""


def _rule_reads(rule: Rule, *, tree: FileTree) -> FrozenList[Read]:
    match rule:
        case RuleFile(file=file):
            return FrozenList((
                Read(selection=Exactly(file=file), aspect=Aspect.BODY),
            ))
        case RuleCode(symbol=symbol):
            own = One(symbol=symbol)
            uses = Uses(of=own, within=all_symbols(tree))
            return FrozenList((
                Read(selection=own, aspect=Aspect.BODY),
                Read(selection=Closure(step=uses), aspect=Aspect.BODY),
            ))
        case RuleTool():
            return FrozenList()
        case _:
            assert_never(rule)


def _check_reads(check: Check, *, tree: FileTree) -> FrozenList[Read]:
    return FrozenList((
        *_rule_reads(check.rule, tree=tree),
        *(
            Read(selection=settings, aspect=Aspect.BODY)
            for settings in check.config
        ),
    ))


def _under(
    found: Directory | Untracked | NotADirectory,
) -> FrozenList[Read] | Untracked | NotADirectory:
    match found:
        case Directory():
            return FrozenList((
                Read(selection=Under(directory=found), aspect=Aspect.BODY),
            ))
        case _:
            return found


def _local(
    subject: Subject, *, tree: FileTree
) -> FrozenList[Read] | Unsupported | Untracked | NotADirectory:
    match subject:
        case InFile(file=file):
            return FrozenList((
                Read(selection=Exactly(file=file), aspect=Aspect.BODY),
            ))
        case Whole():
            return _under(tree.root)
        case InPart(part=part):
            return _under(tree.directory(part.path))
        case TestCase() | NamedTest() | Mutant():
            return Unsupported(reach=Local(), subject=subject)
        case _:
            assert_never(subject)


def _composed(
    reach: Composed, *, subject: Subject
) -> FrozenList[Read] | Unsupported:
    match subject:
        case Mutant(symbol=symbol):
            return FrozenList((
                Read(selection=One(symbol=symbol), aspect=Aspect.BODY),
            ))
        case Whole() | InPart() | InFile() | TestCase() | NamedTest():
            return Unsupported(reach=reach, subject=subject)
        case _:
            assert_never(subject)


def _interface(
    subject: Subject, *, tree: FileTree
) -> FrozenList[Read] | Unsupported:
    match subject:
        case InFile(file=file):
            own = Exactly(file=file)
            within = all_symbols(tree)
            used = Uses(of=Defines(of=own), within=within)
            uses = Union(
                parts=FrozenList((
                    used,
                    Closure(
                        step=Uses(of=used, within=within, sites=SIGNATURES)
                    ),
                ))
            )
            return FrozenList((
                Read(selection=own, aspect=Aspect.BODY),
                Read(selection=uses, aspect=Aspect.SIGNATURE),
                Read(selection=uses, aspect=Aspect.MEMBERS),
            ))
        case Whole() | InPart() | TestCase() | NamedTest() | Mutant():
            return Unsupported(reach=Interface(), subject=subject)
        case _:
            assert_never(subject)


def _toplevel(path: RepoPath, *, graph: Graph) -> FrozenList[One]:
    return FrozenList(
        One(symbol=found)
        for found in (graph.by_id.get(SymbolId(path=path, qualname=TOPLEVEL)),)
        if found is not None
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


def _pytest_setup(file: File, *, session: KeySession) -> FrozenList[Read]:
    tree = session.tree
    return FrozenList(
        _config_read(found)
        for path in enclosing(file.path, names=PYTEST_CONFIGS, tree=tree)
        if isinstance(found := tree.file(path), File)
    )


def _test_reads(
    seed: Selection, *, file: File | None, session: KeySession
) -> FrozenList[Read]:
    tree, graph = session.tree, session.graph
    setup = (
        _setup_paths(file, tree=tree)
        if file is not None
        else FrozenOrderedSet[RepoPath]()
    )
    seeds = FrozenList((
        seed,
        *(each for path in setup for each in _toplevel(path, graph=graph)),
    ))
    return FrozenList((
        Read(selection=Reached(of=Union(parts=seeds)), aspect=Aspect.BODY),
        *(
            _pytest_setup(file, session=session)
            if file is not None
            else FrozenList[Read]()
        ),
    ))


def _tested(
    subject: Subject, *, session: KeySession
) -> FrozenList[Read] | Unsupported:
    match subject:
        case TestCase(test=test):
            found = session.tree.file(test.id.path)
            return _test_reads(
                One(symbol=test),
                file=found if isinstance(found, File) else None,
                session=session,
            )
        case NamedTest(file=file):
            return _test_reads(
                Defines(of=Exactly(file=file)), file=file, session=session
            )
        case Whole() | InPart() | InFile() | Mutant():
            return Unsupported(reach=Recorded(), subject=subject)
        case _:
            assert_never(subject)


type Unreached = Unsupported | Untracked | NotADirectory


def _reached(
    unit: Unit, *, session: KeySession
) -> FrozenList[Read] | Unreached:
    match reach := unit.check.reach:
        case Local():
            return _local(unit.subject, tree=session.tree)
        case Interface():
            return _interface(unit.subject, tree=session.tree)
        case Recorded():
            return _tested(unit.subject, session=session)
        case Composed():
            return _composed(reach, subject=unit.subject)
        case _:
            assert_never(reach)


def unit_reads(
    unit: Unit, *, session: KeySession
) -> FrozenList[Read] | Unreached:
    match _reached(unit, session=session):
        case Unsupported() | Untracked() | NotADirectory() as unreached:
            return unreached
        case reached:
            return FrozenList((
                *_check_reads(unit.check, tree=session.tree),
                *reached,
            ))


def _setup_paths(file: File, *, tree: FileTree) -> FrozenOrderedSet[RepoPath]:
    return FrozenOrderedSet((
        *conftests(file, tree=tree),
        *package_inits(file.path, tree=tree),
    ))


def _reached_tests(
    file: File, *, reached: OrderedSet[SymbolId], everything: bool, graph: Graph
) -> FrozenList[TestCase | NamedTest]:
    match file_cases(file.path, graph=graph):
        case None:
            defined = graph.defines.get(file.path, ())
            hit = everything or any(each.id in reached for each in defined)
            return FrozenList(
                (NamedTest(file=file, name=WHOLE_FILE),) if hit else ()
            )
        case names:
            hits = (
                name.test
                for name in names
                if everything or name.test in reached
            )
            return FrozenList(
                TestCase(test=test, case=None)
                for hit in hits
                if (test := graph.by_id.get(hit)) is not None
            )


def candidates(
    symbol: Symbol, *, session: KeySession
) -> FrozenList[TestCase | NamedTest]:
    tree, graph = session.tree, session.graph
    reached = reaching(symbol.id, graph=graph)
    setup = FrozenOrderedSet(
        each.path for each in reached if each.qualname == TOPLEVEL
    )
    return FrozenList(
        subject
        for node in tree.nodes.values()
        if isinstance(node, File) and pytest_file(node)
        for subject in _reached_tests(
            node,
            reached=reached,
            everything=not setup.isdisjoint(_setup_paths(node, tree=tree)),
            graph=graph,
        )
    )


def _covering(unit: Unit, *, session: KeySession) -> FrozenList[Unit]:
    match unit:
        case Unit(
            check=Check(reach=Composed(by=by)), subject=Mutant(symbol=symbol)
        ):
            return FrozenList(
                Unit(check=by, subject=each)
                for each in candidates(symbol, session=session)
            )
        case _:
            return FrozenList()


type Unkeyable = Unreached | UnknownName | Unparsed
type UnitKey = Key | Unkeyable


def _unknown(reads: Sequence[Read], *, graph: Graph) -> UnknownName | None:
    unknown = (
        missing
        for read in reads
        for missing in unknown_names(read.selection, graph=graph)
    )
    return next(unknown, None)


def _unparsed(reads: Sequence[Read], *, session: KeySession) -> Unparsed | None:
    unparsed = (
        unparsed_in(
            read.selection,
            errors=session.syntax_errors,
            tree=session.tree,
            graph=session.graph,
        )
        for read in reads
    )
    return next((found for found in unparsed if found is not None), None)


def _reads(
    unit: Unit, *, session: KeySession
) -> FrozenList[Read] | Unreached | UnknownName | Unparsed:
    match unit_reads(unit, session=session):
        case Unsupported() | Untracked() | NotADirectory() as unreached:
            return unreached
        case reads:
            missing = _unknown(reads, graph=session.graph) or _unparsed(
                reads, session=session
            )
            return missing if missing is not None else reads


def _keyed(
    unit: Unit,
    *,
    found: Sequence[Read] | Unreached | UnknownName | Unparsed,
    covering: Sequence[UnitKey],
    digests: Mapping[Read, Key],
    session: KeySession,
) -> UnitKey:
    match found:
        case (
            Unsupported()
            | Untracked()
            | NotADirectory()
            | UnknownName()
            | Unparsed() as failed
        ):
            return failed
        case reads:
            blocked = next(
                (each for each in covering if not isinstance(each, str)), None
            )
            if blocked is not None:
                return blocked
            return unit_key(
                unit,
                reads=FrozenList((
                    *digested(reads, digests=digests),
                    *(each for each in covering if isinstance(each, str)),
                )),
                provenance=session.provenance,
            )


@final
@record
class _Keyed:
    found: FrozenOrderedDict[Unit, FrozenList[Read] | Unkeyable]
    covered: FrozenOrderedDict[Unit, FrozenList[Unit]]
    tested: FrozenOrderedDict[Unit, UnitKey]
    keys: FrozenOrderedDict[Unit, UnitKey]


def _keyed_units(units: Sequence[Unit], *, session: KeySession) -> _Keyed:
    wanted = FrozenOrderedSet(units)
    covered = FrozenOrderedDict(
        (unit, _covering(unit, session=session)) for unit in wanted
    )
    tests = FrozenOrderedSet(test for each in covered.values() for test in each)
    found = FrozenOrderedDict(
        (unit, _reads(unit, session=session))
        for unit in FrozenOrderedSet((*wanted, *tests))
    )
    digests = read_digests(
        FrozenList(
            read
            for each in found.values()
            if isinstance(each, FrozenList)
            for read in each
        ),
        session=session,
    )
    tested = FrozenOrderedDict(
        (
            test,
            _keyed(
                test, found=reads, covering=(), digests=digests, session=session
            ),
        )
        for test, reads in found.items()
        if test in tests
    )
    return _Keyed(
        found=found,
        covered=covered,
        tested=tested,
        keys=FrozenOrderedDict(
            (
                unit,
                _keyed(
                    unit,
                    found=reads,
                    covering=FrozenList(
                        key
                        for each in covered.get(unit, FrozenList())
                        if (key := tested.get(each)) is not None
                    ),
                    digests=digests,
                    session=session,
                ),
            )
            for unit, reads in found.items()
            if unit in wanted
        ),
    )


def unit_keys(
    units: Sequence[Unit], *, session: KeySession
) -> FrozenOrderedDict[Unit, UnitKey]:
    return _keyed_units(units, session=session).keys


def _mutant_keys(
    unit: Unit, *, keyed: _Keyed, session: KeySession
) -> MutantKeys | Unkeyable:
    match keyed.found[unit]:
        case FrozenList():
            tests = FrozenOrderedDict(
                (test, key)
                for test in keyed.covered[unit]
                if isinstance(key := keyed.tested[test], str)
            )
            kills = unit_keys_for_tests(
                unit, reads=tests.values(), provenance=session.provenance
            )
            return MutantKeys(
                full=keyed.keys[unit],
                kills=FrozenOrderedDict(
                    (test, kills[key]) for test, key in tests.items()
                ),
            )
        case failed:
            return failed


def mutant_keys(
    units: Sequence[Unit], *, session: KeySession
) -> FrozenOrderedDict[Unit, MutantKeys | Unkeyable]:
    keyed = _keyed_units(units, session=session)
    return FrozenOrderedDict(
        (unit, _mutant_keys(unit, keyed=keyed, session=session))
        for unit in keyed.keys
    )
