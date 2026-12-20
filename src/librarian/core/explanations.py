from itertools import chain
from typing import final
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedMapping

from librarian.core.holds import Read, read_facts
from librarian.core.mutants import MutantKeys, kept, keyed_mutants
from librarian.core.probes import lookup_presences
from librarian.core.reaches import keyed_units
from librarian.core.units import Composed, Mutant, Unit
lazy from librarian.core.holds import PositionFact, ReadFact, ReadFacts
lazy from librarian.core.keys import (
    AnalyzerInputs,
    AnalyzerSetting,
    Key,
    Pins,
    Snapshot,
)
lazy from librarian.core.mutants import Kept
lazy from librarian.core.outcomes import Noted
lazy from librarian.core.probes import Lookup, Presence
lazy from librarian.core.reaches import Keyed, UnitKey
lazy from librarian.core.tree import RepoPath


@final
@record
class ReadEvidence:
    digest: Key
    facts: ReadFacts


@final
@record
class LookupEvidence:
    digest: Key
    paths: FrozenOrderedDict[RepoPath, Presence]


@final
@record
class Support:
    reads: FrozenOrderedDict[Read, ReadEvidence]
    lookups: FrozenOrderedDict[Lookup, LookupEvidence]


@final
@record
class KillEvidence:
    key: Key
    outcome: Noted | None


@final
@record
class CandidateEvidence:
    key: UnitKey
    support: Support | None
    kill: KillEvidence | None
    analyzers: AnalyzerInputs | None


@final
@record
class MutationEvidence:
    candidates: FrozenOrderedDict[Unit, CandidateEvidence]
    inputs: Key | None
    kept: Kept | None


@final
@record
class CheckExplanation:
    unit: Unit
    pins: Pins
    key: UnitKey
    support: Support | None
    outcome: Noted | None
    mutation: MutationEvidence | None
    analyzer_settings: FrozenList[AnalyzerSetting]


@final
@record
class Explaining:
    keyed: Keyed
    pins: Pins
    support: FrozenOrderedDict[Unit, Support]
    mutants: FrozenOrderedDict[Unit, MutantKeys]

    def observation_keys(self) -> Iterator[Key]:
        yield from (
            key for key in self.keyed.keys.values() if isinstance(key, str)
        )
        yield from (
            key
            for mutant in self.mutants.values()
            for key in mutant.kills.values()
        )


def _support(
    keyed: Keyed, *, snapshot: Snapshot
) -> Iterator[tuple[Unit, Support]]:
    facts = read_facts(
        (read for read in keyed.digests if isinstance(read, Read)),
        snapshot=snapshot,
    )
    paths = lookup_presences(
        (lookup for lookup in keyed.digests if not isinstance(lookup, Read)),
        snapshot=snapshot,
    )
    reads = FrozenOrderedDict(
        (read, ReadEvidence(digest=digest, facts=selected))
        for read, selected in facts.items()
        if (digest := keyed.digests.get(read)) is not None
    )
    lookups = FrozenOrderedDict(
        (lookup, LookupEvidence(digest=digest, paths=selected))
        for lookup, selected in paths.items()
        if (digest := keyed.digests.get(lookup)) is not None
    )
    yield from (
        (
            unit,
            Support(
                reads=FrozenOrderedDict(
                    (read, read_evidence)
                    for read in inputs
                    if isinstance(read, Read)
                    if (read_evidence := reads.get(read)) is not None
                ),
                lookups=FrozenOrderedDict(
                    (lookup, lookup_evidence)
                    for lookup in inputs
                    if not isinstance(lookup, Read)
                    if (lookup_evidence := lookups.get(lookup)) is not None
                ),
            ),
        )
        for unit, inputs in keyed.found.items()
        if isinstance(inputs, FrozenList)
    )


def explaining(units: Iterable[Unit], *, snapshot: Snapshot) -> Explaining:
    keyed = keyed_units(units, snapshot=snapshot)
    composed = (
        unit
        for unit in keyed.keys
        if isinstance(unit.check.reach, Composed)
        and isinstance(unit.subject, Mutant)
    )
    mutants = keyed_mutants(keyed, units=composed, pins=snapshot.pins)
    return Explaining(
        keyed=keyed,
        pins=snapshot.pins,
        support=FrozenOrderedDict(_support(keyed, snapshot=snapshot)),
        mutants=FrozenOrderedDict(
            (unit, keys)
            for unit, keys in mutants.items()
            if isinstance(keys, MutantKeys)
        ),
    )


def _mutation(
    plan: Explaining, *, unit: Unit, noted: OrderedMapping[Key, Noted | None]
) -> MutationEvidence | None:
    if not isinstance(unit.check.reach, Composed) or not isinstance(
        unit.subject, Mutant
    ):
        return None
    keys = plan.mutants.get(unit)
    kills = keys.kills if keys is not None else FrozenOrderedDict[Unit, Key]()
    return MutationEvidence(
        candidates=FrozenOrderedDict(
            (
                test,
                CandidateEvidence(
                    key=key,
                    support=plan.support.get(test),
                    analyzers=plan.keyed.analyzers.get(test),
                    kill=KillEvidence(key=kill, outcome=noted.get(kill))
                    if (kill := kills.get(test)) is not None
                    else None,
                ),
            )
            for test in plan.keyed.covered.get(unit, ())
            if (key := plan.keyed.tested.get(test)) is not None
        ),
        inputs=keys.inputs if keys is not None else None,
        kept=kept(keys, noted=noted) if keys is not None else None,
    )


def explained(
    plan: Explaining, *, noted: OrderedMapping[Key, Noted | None]
) -> OrderedMapping[Unit, CheckExplanation]:
    return FrozenOrderedDict(
        (
            unit,
            _explanation(plan, unit=unit, key=key, noted=noted),
        )
        for unit, key in plan.keyed.keys.items()
    )


def _explanation(
    plan: Explaining,
    *,
    unit: Unit,
    key: UnitKey,
    noted: OrderedMapping[Key, Noted | None],
) -> CheckExplanation:
    inputs = plan.keyed.analyzers.get(unit)
    return CheckExplanation(
        unit=unit,
        pins=inputs.pinned(plan.pins) if inputs is not None else plan.pins,
        key=key,
        support=plan.support.get(unit),
        outcome=noted.get(key) if isinstance(key, str) else None,
        mutation=_mutation(plan, unit=unit, noted=noted),
        analyzer_settings=inputs.settings
        if inputs is not None
        else FrozenList(),
    )


@final
@record
class UnitPair:
    before: Unit | None
    after: Unit | None


@final
@record
class UnchangedKey:
    pass


@final
@record
class ChangedKey:
    pass


@final
@record
class UnavailableKey:
    pass


type KeyChange = UnchangedKey | ChangedKey | UnavailableKey


@final
@record
class InputChange[V]:
    before: V | None
    after: V | None


@final
@record
class SupportChanges:
    reads: FrozenOrderedDict[ReadFact | PositionFact, InputChange[Key]]
    lookups: FrozenOrderedDict[RepoPath, InputChange[Presence]]
    analyzer_settings: InputChange[FrozenList[AnalyzerSetting]] | None


def _changes[K, V](
    before: OrderedMapping[K, V], after: OrderedMapping[K, V]
) -> Iterator[tuple[K, InputChange[V]]]:
    yield from (
        (key, InputChange(before=left, after=right))
        for key in FrozenOrderedSet((*before, *after))
        if (left := before.get(key)) != (right := after.get(key))
    )


def _facts(
    supports: Iterable[Support],
) -> OrderedMapping[ReadFact | PositionFact, Key]:
    reads = chain.from_iterable(support.reads.values() for support in supports)
    return FrozenOrderedDict(
        (fact, value)
        for evidence in reads
        for fact, value in evidence.facts.items()
    )


def _paths(supports: Iterable[Support]) -> OrderedMapping[RepoPath, Presence]:
    lookups = chain.from_iterable(
        support.lookups.values() for support in supports
    )
    return FrozenOrderedDict(
        (path, presence)
        for lookup in lookups
        for path, presence in lookup.paths.items()
    )


def key_change(
    before: CheckExplanation | None, after: CheckExplanation | None
) -> KeyChange:
    match before, after:
        case CheckExplanation(key=str() as left), CheckExplanation(
            key=str() as right
        ):
            return UnchangedKey() if left == right else ChangedKey()
        case _:
            return UnavailableKey()


def _supports(
    explanation: CheckExplanation | None,
) -> FrozenList[Support] | None:
    if explanation is None:
        return FrozenList()
    if explanation.support is None:
        return None
    if explanation.mutation is None:
        return FrozenList((explanation.support,))
    candidates = explanation.mutation.candidates
    tests = FrozenList(
        support
        for test in candidates.values()
        if (support := test.support) is not None
    )
    return (
        FrozenList((explanation.support, *tests))
        if len(tests) == len(candidates)
        else None
    )


def support_changes(
    before: CheckExplanation | None, after: CheckExplanation | None
) -> SupportChanges | None:
    match _supports(before), _supports(after):
        case FrozenList() as left, FrozenList() as right:
            return SupportChanges(
                reads=FrozenOrderedDict(_changes(_facts(left), _facts(right))),
                lookups=FrozenOrderedDict(
                    _changes(_paths(left), _paths(right))
                ),
                analyzer_settings=_analyzer_settings_change(before, after),
            )
        case _:
            return None


def _analyzer_settings_change(
    before: CheckExplanation | None, after: CheckExplanation | None
) -> InputChange[FrozenList[AnalyzerSetting]] | None:
    left = before.analyzer_settings if before is not None else None
    right = after.analyzer_settings if after is not None else None
    return InputChange(before=left, after=right) if left != right else None
