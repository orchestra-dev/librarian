from itertools import chain
from typing import assert_never
lazy from collections.abc import Mapping, Sequence

from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.holds import Aspect, Read, digested, keyed, read_digests
from librarian.core.recordings import case_name, reads_for_case
from librarian.core.selection import (
    Closure,
    Defines,
    Exactly,
    One,
    Uses,
    all_symbols,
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
    Unsupported,
    Whole,
)
lazy from librarian.core.keys import Key, KeySession
lazy from librarian.core.recordings import CaseName, CaseRan, Recording
lazy from librarian.core.selection import Graph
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
    subject: Subject, *, ran: CaseRan | None, session: KeySession
) -> FrozenList[Read] | Unsupported:
    match subject:
        case TestCase(test=test):
            return reads_for_case(test, ran=ran, session=session)
        case Whole() | InPart() | InFile() | Mutant():
            return Unsupported(reach=Recorded(), subject=subject)
        case _:
            assert_never(subject)


def _reached(
    unit: Unit, *, ran: CaseRan | None, session: KeySession
) -> FrozenList[Read] | Unsupported:
    match reach := unit.check.reach:
        case Local():
            return _local(unit.subject)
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
        case _:
            return None


def unit_reads(
    unit: Unit, *, ran: CaseRan | None, session: KeySession
) -> FrozenList[Read] | Unsupported:
    match _reached(unit, ran=ran, session=session):
        case Unsupported() as unsupported:
            return unsupported
        case reached:
            return FrozenList((
                *_check_reads(unit.check, tree=session.tree),
                *reached,
            ))


def _covering(
    unit: Unit, *, recordings: Mapping[RepoPath, Recording], graph: Graph
) -> FrozenList[Unit]:
    match unit:
        case Unit(
            check=Check(reach=Composed(by=by)), subject=Mutant(symbol=symbol)
        ):
            return FrozenList(
                Unit(check=by, subject=TestCase(test=test, case=case.case))
                for recording in recordings.values()
                for case in recording.running(symbol.id)
                if (test := graph.by_id.get(case.test)) is not None
            )
        case _:
            return FrozenList()


def covering(
    units: Sequence[Unit],
    *,
    recordings: Mapping[RepoPath, Recording],
    graph: Graph,
) -> FrozenOrderedDict[Unit, FrozenList[Unit]]:
    return FrozenOrderedDict(
        (unit, tests)
        for unit in units
        if (tests := _covering(unit, recordings=recordings, graph=graph))
    )


def unit_keys(
    reads: Mapping[Unit, Sequence[Read]],
    *,
    covered: Mapping[Unit, Sequence[Unit]],
    session: KeySession,
) -> FrozenOrderedDict[Unit, Key]:
    digests = read_digests(
        FrozenList(read for each in reads.values() for read in each),
        session=session,
    )
    own = FrozenOrderedDict(
        (unit, digested(each, digests=digests)) for unit, each in reads.items()
    )
    tested = FrozenOrderedDict(
        (unit, keyed(unit, reads=each, provenance=session.provenance))
        for unit, each in own.items()
        if unit not in covered
    )
    composed = FrozenOrderedDict(
        (
            unit,
            keyed(
                unit,
                reads=FrozenList((
                    *each,
                    *(
                        key
                        for test in covered.get(unit, ())
                        if (key := tested.get(test)) is not None
                    ),
                )),
                provenance=session.provenance,
            ),
        )
        for unit, each in own.items()
        if unit in covered
    )
    return FrozenOrderedDict(chain(tested.items(), composed.items()))
