from typing import Final, assert_never, final
lazy from collections.abc import Mapping, Sequence

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.core.holds import Aspect, Read, digested, read_digests, unit_key
from librarian.core.recordings import reads_for_case, reads_for_test
from librarian.core.selection import (
    Closure,
    Defines,
    Exactly,
    One,
    UnknownName,
    Uses,
    all_symbols,
    unknown_names,
)
from librarian.core.units import (
    Check,
    Composed,
    InFile,
    InPart,
    Interface,
    Local,
    Mutant,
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
lazy from librarian.core.affects import RecordedTest
lazy from librarian.core.keys import Key, KeySession
lazy from librarian.core.recordings import Recording
lazy from librarian.core.selection import Graph
lazy from librarian.core.symbols import SymbolId
lazy from librarian.core.tree import FileTree, RepoPath
lazy from librarian.core.units import Rule, Subject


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


def _local(subject: Subject) -> FrozenList[Read] | Unsupported:
    match subject:
        case InFile(file=file):
            return FrozenList((
                Read(selection=Exactly(file=file), aspect=Aspect.BODY),
            ))
        case Whole() | InPart() | TestCase() | Mutant():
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
        case Whole() | InPart() | InFile() | TestCase():
            return Unsupported(reach=reach, subject=subject)
        case _:
            assert_never(subject)


def _interface(
    subject: Subject, *, tree: FileTree
) -> FrozenList[Read] | Unsupported:
    match subject:
        case InFile(file=file):
            own = Exactly(file=file)
            uses = Closure(
                step=Uses(of=Defines(of=own), within=all_symbols(tree))
            )
            return FrozenList((
                Read(selection=own, aspect=Aspect.BODY),
                Read(selection=uses, aspect=Aspect.SIGNATURE),
                Read(selection=uses, aspect=Aspect.MEMBERS),
            ))
        case Whole() | InPart() | TestCase() | Mutant():
            return Unsupported(reach=Interface(), subject=subject)
        case _:
            assert_never(subject)


def _recorded(
    subject: Subject,
    *,
    recordings: Mapping[RepoPath, Recording],
    session: KeySession,
) -> FrozenList[Read] | Unsupported:
    match subject:
        case InFile(file=file):
            return reads_for_test(
                file, recording=recordings.get(file.path), session=session
            )
        case TestCase(test=test, case=case):
            return reads_for_case(
                test,
                case=case,
                recording=recordings.get(test.id.path),
                session=session,
            )
        case Whole() | InPart() | Mutant():
            return Unsupported(reach=Recorded(), subject=subject)
        case _:
            assert_never(subject)


def _reached(
    unit: Unit, *, recordings: Mapping[RepoPath, Recording], session: KeySession
) -> FrozenList[Read] | Unsupported:
    match reach := unit.check.reach:
        case Local():
            return _local(unit.subject)
        case Interface():
            return _interface(unit.subject, tree=session.tree)
        case Recorded():
            return _recorded(
                unit.subject, recordings=recordings, session=session
            )
        case Composed():
            return _composed(reach, subject=unit.subject)
        case _:
            assert_never(reach)


def unit_reads(
    unit: Unit, *, recordings: Mapping[RepoPath, Recording], session: KeySession
) -> FrozenList[Read] | Unsupported:
    match _reached(unit, recordings=recordings, session=session):
        case Unsupported() as unsupported:
            return unsupported
        case reached:
            return FrozenList((
                *_check_reads(unit.check, tree=session.tree),
                *reached,
            ))


_NONE: Final = FrozenOrderedSet["SymbolId"]()


@final
@record
class Wanted:
    tests: FrozenOrderedSet[RepoPath]
    ran: FrozenOrderedSet[SymbolId]


def _wanted(unit: Unit) -> Wanted:
    match unit.check.reach, unit.subject:
        case Recorded(), InFile(file=file):
            return Wanted(tests=FrozenOrderedSet((file.path,)), ran=_NONE)
        case Recorded(), TestCase(test=test):
            return Wanted(tests=FrozenOrderedSet((test.id.path,)), ran=_NONE)
        case Composed(), Mutant(symbol=symbol):
            return Wanted(
                tests=FrozenOrderedSet(), ran=FrozenOrderedSet((symbol.id,))
            )
        case _:
            return Wanted(tests=FrozenOrderedSet(), ran=_NONE)


def wanted_recordings(units: Sequence[Unit]) -> Wanted:
    found = FrozenList(map(_wanted, units))
    return Wanted(
        tests=FrozenOrderedSet(path for each in found for path in each.tests),
        ran=FrozenOrderedSet(symbol for each in found for symbol in each.ran),
    )


def recording_paths(
    wanted: Wanted, *, recorded: Sequence[RecordedTest]
) -> FrozenOrderedSet[RepoPath]:
    return FrozenOrderedSet((
        *wanted.tests,
        *(
            each.test
            for each in recorded
            if not wanted.ran.isdisjoint(each.ran)
        ),
    ))


def _covering(
    unit: Unit, *, recordings: Mapping[RepoPath, Recording], graph: Graph
) -> FrozenList[Unit | UnknownTest]:
    match unit:
        case Unit(
            check=Check(reach=Composed(by=by)), subject=Mutant(symbol=symbol)
        ):
            return FrozenList(
                Unit(check=by, subject=TestCase(test=test, case=case.case))
                if (test := graph.by_id.get(case.test)) is not None
                else UnknownTest(test=case.test)
                for recording in recordings.values()
                for case in recording.running(symbol.id)
            )
        case _:
            return FrozenList()


type Unkeyable = Unsupported | UnknownName | UnknownTest
type UnitKey = Key | Unkeyable


def _unknown(reads: Sequence[Read], *, graph: Graph) -> UnknownName | None:
    unknown = (
        missing
        for read in reads
        for missing in unknown_names(read.selection, graph=graph)
    )
    return next(unknown, None)


def _reads(
    unit: Unit, *, recordings: Mapping[RepoPath, Recording], session: KeySession
) -> FrozenList[Read] | Unsupported | UnknownName:
    match unit_reads(unit, recordings=recordings, session=session):
        case Unsupported() as unsupported:
            return unsupported
        case reads:
            missing = _unknown(reads, graph=session.graph)
            return missing if missing is not None else reads


def _keyed(
    unit: Unit,
    *,
    found: FrozenList[Read] | Unsupported | UnknownName,
    covering: Sequence[UnitKey],
    digests: Mapping[Read, Key],
    session: KeySession,
) -> UnitKey:
    match found:
        case Unsupported() | UnknownName() as failed:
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


def unit_keys(
    units: Sequence[Unit],
    *,
    recordings: Mapping[RepoPath, Recording],
    session: KeySession,
) -> FrozenOrderedDict[Unit, UnitKey]:
    wanted = FrozenOrderedSet(units)
    covered = FrozenOrderedDict(
        (unit, _covering(unit, recordings=recordings, graph=session.graph))
        for unit in wanted
    )
    tests = FrozenOrderedSet(
        test
        for each in covered.values()
        for test in each
        if isinstance(test, Unit)
    )
    found = FrozenOrderedDict(
        (unit, _reads(unit, recordings=recordings, session=session))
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
                test,
                found=found[test],
                covering=(),
                digests=digests,
                session=session,
            ),
        )
        for test in tests
    )
    return FrozenOrderedDict(
        (
            unit,
            _keyed(
                unit,
                found=found[unit],
                covering=FrozenList(
                    tested[each] if isinstance(each, Unit) else each
                    for each in covered[unit]
                ),
                digests=digests,
                session=session,
            ),
        )
        for unit in wanted
    )
