from typing import assert_never, final
lazy from collections.abc import Iterable, Mapping, Sequence

from std.collections import FrozenList, FrozenOrderedDict
from std.record import record

from librarian.core.holds import digested, unit_keyer
from librarian.core.outcomes import Failed, Observed, Passed
from librarian.core.reaches import keyed_units
from librarian.core.units import Mutation
lazy from librarian.core.holds import Commit, UnitKeyer
lazy from librarian.core.keys import Key, Snapshot
lazy from librarian.core.outcomes import Finding, Noted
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


def mutations(changes: Sequence[Change]) -> FrozenList[Mutation]:
    return FrozenList(
        Mutation(change=change, occurrence=changes[:index].count(change))
        for index, change in enumerate(changes)
    )


def _killing(noted: Noted | None) -> bool:
    match noted:
        case Observed(outcome=Passed()):
            return True
        case _:
            return False


def _killer(
    kills: Mapping[Unit, Key], *, noted: Mapping[Key, Noted | None]
) -> Unit | None:
    return next(
        (test for test, key in kills.items() if _killing(noted.get(key))),
        None,
    )


def _survived(
    full: UnitKey, *, noted: Mapping[Key, Noted | None]
) -> Kept | None:
    match noted.get(full) if isinstance(full, str) else None:
        case Observed(outcome=Failed(first=first)):
            return Survived(finding=first)
        case _:
            return None


def kept(keys: MutantKeys, *, noted: Mapping[Key, Noted | None]) -> Kept | None:
    match _killer(keys.kills, noted=noted):
        case None:
            return _survived(keys.full, noted=noted)
        case killer:
            return Killed(by=killer)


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
    fates: Mapping[MutantKeys, Fate], *, commit: Commit
) -> FrozenOrderedDict[Key, Observed]:
    return FrozenOrderedDict(
        pair
        for keys, fate in fates.items()
        for pair in _noting(keys, fate=fate, commit=commit)
    )


def _mutant_keys(
    unit: Unit, *, full: UnitKey, keyed: Keyed, key_for: UnitKeyer
) -> MutantKeys | Unkeyable:
    match keyed.found[unit]:
        case FrozenList() as reads:
            inputs = key_for(unit, reads=digested(reads, digests=keyed.digests))
            return MutantKeys(
                full=full,
                inputs=inputs,
                kills=FrozenOrderedDict(
                    (
                        test,
                        key_for(unit, reads=FrozenList((inputs, key))),
                    )
                    for test in keyed.covered.get(unit, FrozenList[Unit]())
                    if isinstance(key := keyed.tested.get(test), str)
                ),
            )
        case failed:
            return failed


def mutant_keys(
    units: Sequence[Unit], *, snapshot: Snapshot
) -> FrozenOrderedDict[Unit, MutantKeys | Unkeyable]:
    keyed = keyed_units(units, snapshot=snapshot)
    key_for = unit_keyer(snapshot.pins)
    return FrozenOrderedDict(
        (unit, _mutant_keys(unit, full=full, keyed=keyed, key_for=key_for))
        for unit, full in keyed.keys.items()
    )
