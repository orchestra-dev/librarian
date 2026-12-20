from typing import assert_never, final
lazy from collections.abc import Iterable

from std.collections import FrozenList, FrozenOrderedDict
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core.analyzers import subject_path
from librarian.core.holds import digested, unit_keyer
from librarian.core.outcomes import Failed, NonDeterministic, Observed, Passed
from librarian.core.reaches import Unindexed, keyed_units
from librarian.core.units import Mutation
lazy from librarian.core.holds import Commit, Read, UnitKeyer
lazy from librarian.core.keys import Key, Pins, Snapshot
lazy from librarian.core.outcomes import Finding, Noted
lazy from librarian.core.probes import Lookup
lazy from librarian.core.reaches import Keyed, UnitKey, Unkeyable
lazy from librarian.core.units import Change, Unit


@final
@record
class MutantKeys:
    full: UnitKey
    kills: FrozenOrderedDict[Unit, Key]
    inputs: Key | None = None

    @property
    def noted(self) -> FrozenList[Key]:
        return FrozenList((
            *self.kills.values(),
            *((self.full,) if isinstance(self.full, str) else ()),
        ))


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
    listed = FrozenList(changes)
    return FrozenList(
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
    keys: MutantKeys, *, noted: OrderedMapping[Key, Noted | None]
) -> Kept | None:
    killer = _killer(keys.kills, noted=noted)
    match noted.get(keys.full) if isinstance(keys.full, str) else None:
        case NonDeterministic():
            return None
        case Observed(outcome=Failed(first=first)):
            if killer is not None or any(
                isinstance(noted.get(key), NonDeterministic)
                for key in keys.kills.values()
            ):
                return None
            return Survived(finding=first)
        case _:
            return Killed(by=killer) if killer is not None else None


def _noting(
    keys: MutantKeys, *, fate: Fate, commit: Commit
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
    fates: OrderedMapping[MutantKeys, Fate], *, commit: Commit
) -> OrderedMapping[Key, Observed]:
    return FrozenOrderedDict(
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
            if not (analyzers := keyed.analyzers.get(unit)):
                return Unindexed(path=subject_path(unit.subject))
            inputs = key_for(
                unit,
                reads=digested(reads, digests=keyed.digests),
                analyzers=analyzers,
            )
            return MutantKeys(
                full=full,
                inputs=inputs,
                kills=FrozenOrderedDict(
                    (
                        test,
                        key_for(
                            unit,
                            reads=FrozenList((inputs, key)),
                            analyzers=analyzers,
                        ),
                    )
                    for test in keyed.covered.get(unit, FrozenList[Unit]())
                    if isinstance(key := keyed.tested.get(test), str)
                ),
            )
        case failed:
            return failed


def mutant_keys(
    units: Iterable[Unit], *, snapshot: Snapshot
) -> OrderedMapping[Unit, MutantKeys | Unkeyable]:
    keyed = keyed_units(units, snapshot=snapshot)
    return keyed_mutants(keyed, units=keyed.keys, pins=snapshot.pins)


def keyed_mutants(
    keyed: Keyed, *, units: Iterable[Unit], pins: Pins
) -> OrderedMapping[Unit, MutantKeys | Unkeyable]:
    key_for = unit_keyer(pins)
    return FrozenOrderedDict(
        (
            unit,
            _mutant_keys(
                unit, full=full, found=found, keyed=keyed, key_for=key_for
            ),
        )
        for unit in units
        if (full := keyed.keys.get(unit)) is not None
        if (found := keyed.found.get(unit)) is not None
    )
