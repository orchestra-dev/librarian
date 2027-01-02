from typing import Final, assert_never, final
lazy from collections.abc import Iterable

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.declarations import AlwaysRuns, Limit
from librarian.core.holds import digested, unit_keyer
from librarian.core.outcomes import Failed, NonDeterministic, Observed, Passed
from librarian.core.units import Mutation
lazy from librarian.core.holds import Commit, Read, UnitKeyer
lazy from librarian.core.keys import Key, Pins
lazy from librarian.core.outcomes import Finding, Noted
lazy from librarian.core.probes import Lookup
lazy from librarian.core.reaches import Keyed, UnitKey, Unkeyable
lazy from librarian.core.units import Change, Unit

NO_REJECTIONS: Final[FrozenOrderedSet[Key]] = FrozenOrderedSet()


@final
@record
class MutantKeys:
    full: UnitKey
    kills: FrozenOrderedDict[Unit, Key]
    tests: FrozenOrderedDict[Unit, Key]
    inputs: Key | None = None

    @property
    def noted(self) -> FrozenList[Key]:
        return FrozenList(
            *self.kills.values(),
            *((self.full,) if isinstance(self.full, str) else ()),
        )


@final
@record
class Killed:
    by: Unit


@final
@record
class Survived:
    finding: Finding


@final
@record
class TimedOut:
    pass


type Kept = Killed | Survived
type Fate = Kept | TimedOut


def mutations(changes: Iterable[Change]) -> OrderedSequence[Mutation]:
    listed = FrozenList.of(changes)
    return FrozenList.of(
        Mutation(change=change, occurrence=listed[:index].count(change))
        for index, change in enumerate(listed)
    )


def _killing(noted: Noted | None) -> bool:
    match noted:
        case Observed(outcome=Passed()):
            return True
        case _:
            return False


def _killer(
    kills: OrderedMapping[Unit, Key],
    *,
    noted: OrderedMapping[Key, Noted | None],
) -> Unit | None:
    return next(
        (test for test, key in kills.items() if _killing(noted.get(key))),
        None,
    )


def kept(
    keys: MutantKeys,
    *,
    noted: OrderedMapping[Key, Noted | None],
    rejected: OrderedSet[Key] = NO_REJECTIONS,
) -> Kept | None:
    usable = FrozenOrderedDict.of_pairs(
        (test, key)
        for test, key in keys.kills.items()
        if (candidate := keys.tests.get(test)) is not None
        and candidate not in rejected
    )
    killer = _killer(usable, noted=noted)
    match noted.get(keys.full) if isinstance(keys.full, str) else None:
        case NonDeterministic():
            return None
        case Observed(outcome=Failed(first=first)):
            if (
                len(usable) != len(keys.kills)
                or killer is not None
                or any(
                    isinstance(noted.get(key), NonDeterministic)
                    for key in keys.kills.values()
                )
            ):
                return None
            return Survived(finding=first)
        case _:
            return Killed(by=killer) if killer is not None else None


def _noting(
    keys: MutantKeys,
    *,
    fate: Fate,
    commit: Commit,
) -> Iterable[tuple[Key, Observed]]:
    match fate:
        case Killed(by=by) if (key := keys.kills.get(by)) is not None:
            return ((key, Observed(outcome=Passed(), commit=commit)),)
        case Survived(finding=finding) if isinstance(keys.full, str):
            failed = Failed(first=finding, rest=FrozenList())
            return ((keys.full, Observed(outcome=failed, commit=commit)),)
        case Killed() | Survived() | TimedOut():
            return ()
        case _:
            assert_never(fate)


def noting(
    fates: OrderedMapping[MutantKeys, Fate],
    *,
    commit: Commit,
) -> OrderedMapping[Key, Observed]:
    return FrozenOrderedDict.of_pairs(
        pair
        for keys, fate in fates.items()
        for pair in _noting(keys, fate=fate, commit=commit)
    )


def _mutant_keys(
    unit: Unit,
    *,
    full: UnitKey,
    found: OrderedSequence[Read | Lookup] | Unkeyable,
    keyed: Keyed,
    key_for: UnitKeyer,
) -> MutantKeys | Unkeyable:
    match found:
        case OrderedSequence() as reads:
            analyzers = keyed.plan.analyzers(unit)
            if analyzers is None:
                return AlwaysRuns(
                    limits=FrozenOrderedSet(Limit.SOURCE_COVERAGE)
                )
            inputs = key_for(
                unit,
                reads=digested(reads, digests=keyed.digests),
                analyzers=analyzers,
            )
            tests = FrozenOrderedDict.of_pairs(
                (test, key)
                for test in keyed.plan.covered.get(unit, FrozenList[Unit]())
                if isinstance(key := keyed.tested.get(test), str)
            )
            return MutantKeys(
                full=full,
                tests=tests,
                inputs=inputs,
                kills=FrozenOrderedDict.of_pairs(
                    (
                        test,
                        key_for(
                            unit,
                            reads=FrozenList(inputs, key),
                            analyzers=analyzers,
                        ),
                    )
                    for test, key in tests.items()
                ),
            )
        case failed:
            return failed


def keyed_mutants(
    keyed: Keyed,
    *,
    units: Iterable[Unit],
    pins: Pins,
) -> OrderedMapping[Unit, MutantKeys | Unkeyable]:
    key_for = unit_keyer(pins)
    return FrozenOrderedDict.of_pairs(
        (
            unit,
            _mutant_keys(
                unit, full=full, found=found, keyed=keyed, key_for=key_for
            ),
        )
        for unit in units
        if (full := keyed.keys.get(unit)) is not None
        if (found := keyed.plan.found.get(unit)) is not None
    )
