from typing import Final, assert_never
lazy from collections.abc import Iterable, Mapping, Sequence

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.edges import Site
from librarian.core.holds import Aspect, Read, digested, read_digests, unit_key
from librarian.core.recordings import (
    case_name,
    named_case,
    named_test,
    reads_for_case,
    reads_for_named,
)
from librarian.core.selection import (
    Closure,
    Defines,
    Exactly,
    One,
    Under,
    Union,
    UnknownName,
    Unparsed,
    Uses,
    all_symbols,
    unknown_names,
    unparsed_in,
)
from librarian.core.tree import Directory, NotADirectory, Untracked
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
    UnknownTest,
    Unsupported,
    Whole,
)
lazy from librarian.core.keys import Key, KeySession
lazy from librarian.core.recordings import (
    CaseName,
    CaseRan,
    CaseRecording,
    Recording,
)
lazy from librarian.core.selection import Graph
lazy from librarian.core.symbols import SymbolId
lazy from librarian.core.tree import FileTree, RepoPath
lazy from librarian.core.units import Rule, Subject

SIGNATURES: Final = FrozenOrderedSet((Site.SIGNATURE,))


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


def _recorded(
    subject: Subject, *, ran: CaseRan | None, session: KeySession
) -> FrozenList[Read] | Unsupported:
    match subject:
        case TestCase(test=test):
            return reads_for_case(test, ran=ran, session=session)
        case NamedTest(file=file):
            return reads_for_named(file, ran=ran, session=session)
        case Whole() | InPart() | InFile() | Mutant():
            return Unsupported(reach=Recorded(), subject=subject)
        case _:
            assert_never(subject)


type Unreached = Unsupported | Untracked | NotADirectory


def _reached(
    unit: Unit, *, ran: CaseRan | None, session: KeySession
) -> FrozenList[Read] | Unreached:
    match reach := unit.check.reach:
        case Local():
            return _local(unit.subject, tree=session.tree)
        case Interface():
            return _interface(unit.subject, tree=session.tree)
        case Recorded():
            return _recorded(unit.subject, ran=ran, session=session)
        case Composed():
            return _composed(reach, subject=unit.subject)
        case _:
            assert_never(reach)


def recorded_case(unit: Unit, *, graph: Graph) -> CaseName | None:
    match unit:
        case Unit(
            check=Check(reach=Recorded()),
            subject=TestCase(test=test, case=case),
        ):
            return case_name(test, case=case, graph=graph)
        case Unit(
            check=Check(reach=Recorded()),
            subject=NamedTest(file=file, name=name),
        ):
            return named_case(file, name=name, graph=graph)
        case _:
            return None


def unit_reads(
    unit: Unit, *, ran: CaseRan | None, session: KeySession
) -> FrozenList[Read] | Unreached:
    match _reached(unit, ran=ran, session=session):
        case Unsupported() | Untracked() | NotADirectory() as unreached:
            return unreached
        case reached:
            return FrozenList((
                *_check_reads(unit.check, tree=session.tree),
                *reached,
            ))


def _covered(unit: Unit) -> SymbolId | None:
    match unit.check.reach, unit.subject:
        case Composed(), Mutant(symbol=symbol):
            return symbol.id
        case _:
            return None


def covered_symbols(units: Sequence[Unit]) -> FrozenOrderedSet[SymbolId]:
    return FrozenOrderedSet(
        symbol for unit in units if (symbol := _covered(unit)) is not None
    )


def _tested(
    case: CaseRecording, *, session: KeySession
) -> TestCase | NamedTest | UnknownTest:
    match named_test(case, tree=session.tree):
        case None:
            pass
        case named:
            return named
    match session.graph.by_id.get(case.test):
        case None:
            return UnknownTest(test=case.test)
        case test:
            return TestCase(test=test, case=case.case)


def _covering(
    unit: Unit, *, recordings: Mapping[RepoPath, Recording], session: KeySession
) -> FrozenList[Unit | UnknownTest]:
    match unit:
        case Unit(
            check=Check(reach=Composed(by=by)), subject=Mutant(symbol=symbol)
        ):
            tested = (
                _tested(case, session=session)
                for recording in recordings.values()
                for case in recording.running(symbol.id)
            )
            return FrozenList(
                each
                if isinstance(each, UnknownTest)
                else Unit(check=by, subject=each)
                for each in tested
            )
        case _:
            return FrozenList()


type Unkeyable = Unreached | UnknownName | Unparsed | UnknownTest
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
    unit: Unit, *, ran: Mapping[CaseName, CaseRan], session: KeySession
) -> FrozenList[Read] | Unreached | UnknownName | Unparsed:
    name = recorded_case(unit, graph=session.graph)
    found = ran.get(name) if name is not None else None
    match unit_reads(unit, ran=found, session=session):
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


def _covered_by(
    units: Iterable[Unit],
    *,
    recordings: Mapping[RepoPath, Recording],
    session: KeySession,
) -> FrozenOrderedDict[Unit, FrozenList[Unit | UnknownTest]]:
    return FrozenOrderedDict(
        (unit, _covering(unit, recordings=recordings, session=session))
        for unit in FrozenOrderedSet(units)
    )


def _covering_keys(
    covering: Sequence[Unit | UnknownTest], *, tested: Mapping[Unit, UnitKey]
) -> FrozenList[UnitKey]:
    return FrozenList(
        key
        for each in covering
        if (key := each if isinstance(each, UnknownTest) else tested.get(each))
        is not None
    )


def _tests(
    covered: Mapping[Unit, Sequence[Unit | UnknownTest]],
) -> FrozenOrderedSet[Unit]:
    return FrozenOrderedSet(
        test
        for each in covered.values()
        for test in each
        if isinstance(test, Unit)
    )


def wanted_recordings(
    units: Sequence[Unit],
    *,
    recordings: Mapping[RepoPath, Recording],
    session: KeySession,
) -> FrozenOrderedSet[CaseName]:
    covered = _covered_by(units, recordings=recordings, session=session)
    return FrozenOrderedSet(
        name
        for unit in FrozenOrderedSet((*units, *_tests(covered)))
        if (name := recorded_case(unit, graph=session.graph)) is not None
    )


def unit_keys(
    units: Sequence[Unit],
    *,
    recordings: Mapping[RepoPath, Recording],
    ran: Mapping[CaseName, CaseRan],
    session: KeySession,
) -> FrozenOrderedDict[Unit, UnitKey]:
    wanted = FrozenOrderedSet(units)
    covered = _covered_by(wanted, recordings=recordings, session=session)
    tests = _tests(covered)
    found = FrozenOrderedDict(
        (unit, _reads(unit, ran=ran, session=session))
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
    return FrozenOrderedDict(
        (
            unit,
            _keyed(
                unit,
                found=reads,
                covering=_covering_keys(
                    covered.get(unit, FrozenList()), tested=tested
                ),
                digests=digests,
                session=session,
            ),
        )
        for unit, reads in found.items()
        if unit in wanted
    )
