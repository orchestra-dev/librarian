from itertools import chain
from typing import assert_never, final
lazy from collections.abc import Iterable, Mapping, Sequence

from std.collections import FrozenList, FrozenOrderedDict
from std.record import record

from librarian.core.holds import Aspect, Read, digested, keyed, read_digests
from librarian.core.recordings import reads_for_test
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
lazy from librarian.core.recordings import Recording
lazy from librarian.core.tree import File, FileTree
lazy from librarian.core.units import Rule, Subject


@final
@record
class Tested:
    unit: Unit
    test: File
    recording: Recording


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


def _reached(unit: Unit, *, tree: FileTree) -> FrozenList[Read] | Unsupported:
    match reach := unit.check.reach:
        case Local():
            return _local(unit.subject)
        case Interface():
            return _interface(unit.subject, tree=tree)
        case Composed():
            return _composed(reach, subject=unit.subject)
        case Recorded():
            return Unsupported(reach=reach, subject=unit.subject)
        case _:
            assert_never(reach)


def unit_reads(unit: Unit, *, tree: FileTree) -> FrozenList[Read] | Unsupported:
    match _reached(unit, tree=tree):
        case Unsupported() as unsupported:
            return unsupported
        case reached:
            return FrozenList((*_check_reads(unit.check, tree=tree), *reached))


def _tested(
    unit: Unit, *, recordings: Mapping[File, Recording]
) -> FrozenList[Tested]:
    match unit:
        case Unit(
            check=Check(reach=Composed(by=by)), subject=Mutant(symbol=symbol)
        ):
            return FrozenList(
                Tested(
                    unit=Unit(check=by, subject=InFile(file=test)),
                    test=test,
                    recording=recording,
                )
                for test, recording in recordings.items()
                if symbol.id in recording.symbols
            )
        case _:
            return FrozenList()


def covering(
    units: Iterable[Unit], *, recordings: Mapping[File, Recording]
) -> FrozenOrderedDict[Unit, FrozenList[Tested]]:
    return FrozenOrderedDict(
        (unit, tested)
        for unit in units
        if (tested := _tested(unit, recordings=recordings))
    )


def unit_keys(
    reads: Mapping[Unit, Sequence[Read]],
    *,
    covered: Mapping[Unit, Sequence[Tested]],
    session: KeySession,
) -> FrozenOrderedDict[Unit, Key]:
    tests = FrozenOrderedDict(
        (
            each.unit,
            reads_for_test(
                each.test, recording=each.recording, session=session
            ),
        )
        for tested in covered.values()
        for each in tested
    )
    digests = read_digests(
        FrozenList(
            read
            for each in chain(reads.values(), tests.values())
            for read in each
        ),
        session=session,
    )
    tested = FrozenOrderedDict(
        (
            unit,
            keyed(
                unit,
                reads=digested(each, digests=digests),
                provenance=session.provenance,
            ),
        )
        for unit, each in tests.items()
    )
    return FrozenOrderedDict(
        (
            unit,
            keyed(
                unit,
                reads=FrozenList((
                    *digested(each, digests=digests),
                    *(
                        key
                        for test in covered.get(unit, ())
                        if (key := tested.get(test.unit)) is not None
                    ),
                )),
                provenance=session.provenance,
            ),
        )
        for unit, each in reads.items()
    )
