from typing import assert_never
lazy from collections.abc import Mapping, Sequence

from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.holds import Aspect, Read, digested, keyed, read_digests
from librarian.core.recordings import reads_for_case, reads_for_test
from librarian.core.selection import (
    Closure,
    Defines,
    Exactly,
    One,
    Uses,
    all_symbols,
)
from librarian.core.units import (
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
    Unsupported,
    Whole,
)
lazy from librarian.core.keys import Key, KeySession
lazy from librarian.core.recordings import Recording
lazy from librarian.core.tree import FileTree, RepoPath
lazy from librarian.core.units import Check, Rule, Subject, Unit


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
            return Unsupported(reach=reach, subject=unit.subject)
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


def unit_keys(
    reads: Mapping[Unit, Sequence[Read]], *, session: KeySession
) -> FrozenOrderedDict[Unit, Key]:
    digests = read_digests(
        FrozenList(read for each in reads.values() for read in each),
        session=session,
    )
    return FrozenOrderedDict(
        (
            unit,
            keyed(
                unit,
                reads=digested(each, digests=digests),
                provenance=session.provenance,
            ),
        )
        for unit, each in reads.items()
    )
