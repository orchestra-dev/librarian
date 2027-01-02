from itertools import chain
from typing import Final, final
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSet

from librarian.core.holds import Read, ReadFact, read_traces
from librarian.core.keys import without_names
from librarian.core.mutants import MutantKeys, kept, keyed_mutants
from librarian.core.probes import lookup_presences
from librarian.core.reaches import Keyed, ReadAnalysis, ReadPlan
from librarian.core.units import Composed, Mutant, Unit
lazy from librarian.core.declarations import AlwaysRuns
lazy from librarian.core.digests import Digest
lazy from librarian.core.holds import PositionFact, ReadFacts, ReadTrace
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
lazy from librarian.core.reaches import UnitKey
lazy from librarian.core.settings import Setting
lazy from librarian.core.symbols import SymbolId
lazy from librarian.core.tree import RepoPath


@final
@record
class ReadEvidence:
    digest: Key
    trace: ReadTrace

    @property
    def facts(self) -> ReadFacts:
        return self.trace.facts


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
    analyzer_settings: FrozenList[AnalyzerSetting]


@final
@record
class KillEvidence:
    key: Key
    outcome: Noted | None


@final
@record
class RejectedReads:
    key: Key


def _rejection(
    key: UnitKey,
    *,
    rejected: OrderedSet[Key],
) -> RejectedReads | None:
    return (
        RejectedReads(key=key)
        if isinstance(key, str) and key in rejected
        else None
    )


@final
@record
class CandidateEvidence:
    key: UnitKey
    support: Support | None
    kill: KillEvidence | None
    rejection: RejectedReads | None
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
    execution: AlwaysRuns | None
    rejection: RejectedReads | None

    def rejected_tests(self) -> Iterator[Unit]:
        if self.rejection is not None:
            yield self.unit
        if self.mutation is None:
            return
        yield from (
            test
            for test, evidence in self.mutation.candidates.items()
            if evidence.rejection is not None
        )


@final
@record
class Explaining:
    keyed: Keyed
    snapshot: Snapshot
    support: FrozenOrderedDict[Unit, Support]
    mutants: FrozenOrderedDict[Unit, MutantKeys]

    def test_keys(self) -> Iterator[Key]:
        yield from (
            key
            for key in chain(
                self.keyed.keys.values(), self.keyed.tested.values()
            )
            if isinstance(key, str)
        )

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
    keyed: Keyed,
    *,
    snapshot: Snapshot,
) -> Iterator[tuple[Unit, Support]]:
    traces = read_traces(
        (read for read in keyed.digests if isinstance(read, Read)),
        snapshot=snapshot,
    )
    paths = lookup_presences(
        (lookup for lookup in keyed.digests if not isinstance(lookup, Read)),
        snapshot=snapshot,
    )
    reads = FrozenOrderedDict.of_pairs(
        (read, ReadEvidence(digest=digest, trace=trace))
        for read, trace in traces.items()
        if (digest := keyed.digests.get(read)) is not None
    )
    lookups = FrozenOrderedDict.of_pairs(
        (lookup, LookupEvidence(digest=digest, paths=selected))
        for lookup, selected in paths.items()
        if (digest := keyed.digests.get(lookup)) is not None
    )
    yield from (
        (
            unit,
            Support(
                analyzer_settings=scoped.settings
                if (scoped := keyed.plan.analyzers(unit)) is not None
                else FrozenList(),
                reads=FrozenOrderedDict.of_pairs(
                    (read, read_evidence)
                    for read in inputs
                    if isinstance(read, Read)
                    if (read_evidence := reads.get(read)) is not None
                ),
                lookups=FrozenOrderedDict.of_pairs(
                    (lookup, lookup_evidence)
                    for lookup in inputs
                    if not isinstance(lookup, Read)
                    if (lookup_evidence := lookups.get(lookup)) is not None
                ),
            ),
        )
        for unit, inputs in keyed.plan.found.items()
        if isinstance(inputs, FrozenList)
    )


NO_KEYS: Final = Keyed(
    plan=ReadPlan(
        declared=FrozenOrderedDict(),
        scopes=FrozenOrderedDict(),
        found=FrozenOrderedDict(),
        covered=FrozenOrderedDict(),
    ),
    digests=FrozenOrderedDict(),
    tested=FrozenOrderedDict(),
    fingerprints=FrozenOrderedDict(),
    keys=FrozenOrderedDict(),
)


def explaining(units: Iterable[Unit], *, snapshot: Snapshot) -> Explaining:
    static = without_names(snapshot)
    wanted = FrozenList.of(units)
    reads = ReadAnalysis(static)
    keyed = reads.key(wanted) if wanted else NO_KEYS
    composed = (
        unit
        for unit in keyed.keys
        if isinstance(unit.check.reach, Composed)
        and isinstance(unit.subject, Mutant)
    )
    mutants = keyed_mutants(keyed, units=composed, pins=snapshot.pins)
    return Explaining(
        keyed=keyed,
        snapshot=static,
        support=FrozenOrderedDict.of_pairs(_support(keyed, snapshot=static))
        if wanted
        else FrozenOrderedDict(),
        mutants=FrozenOrderedDict.of_pairs(
            (unit, keys)
            for unit, keys in mutants.items()
            if isinstance(keys, MutantKeys)
        ),
    )


def _mutation(
    plan: Explaining,
    *,
    unit: Unit,
    noted: OrderedMapping[Key, Noted | None],
    rejected: OrderedSet[Key],
) -> MutationEvidence | None:
    match unit.check.reach, unit.subject:
        case Composed(), Mutant():
            pass
        case _:
            return None
    keys = plan.mutants.get(unit)
    kills = keys.kills if keys is not None else FrozenOrderedDict[Unit, Key]()
    return MutationEvidence(
        candidates=FrozenOrderedDict.of_pairs(
            (
                test,
                CandidateEvidence(
                    key=key,
                    support=plan.support.get(test),
                    rejection=_rejection(key, rejected=rejected),
                    analyzers=plan.keyed.plan.analyzers(test),
                    kill=KillEvidence(key=kill, outcome=noted.get(kill))
                    if (kill := kills.get(test)) is not None
                    else None,
                ),
            )
            for test in plan.keyed.plan.covered.get(unit, ())
            if (key := plan.keyed.tested.get(test)) is not None
        ),
        inputs=keys.inputs if keys is not None else None,
        kept=kept(keys, noted=noted, rejected=rejected)
        if keys is not None
        else None,
    )


def explained(
    plan: Explaining,
    *,
    noted: OrderedMapping[Key, Noted | None],
    rejected: OrderedSet[Key],
    blocked: OrderedMapping[Unit, AlwaysRuns],
) -> OrderedMapping[Unit, CheckExplanation]:
    return FrozenOrderedDict.of_pairs(
        (
            unit,
            _explanation(
                plan,
                request=(unit, key),
                noted=noted,
                rejected=rejected,
                execution=blocked.get(unit),
            ),
        )
        for unit, key in plan.keyed.keys.items()
    )


def _explanation(
    plan: Explaining,
    *,
    request: tuple[Unit, UnitKey],
    noted: OrderedMapping[Key, Noted | None],
    rejected: OrderedSet[Key],
    execution: AlwaysRuns | None,
) -> CheckExplanation:
    unit, key = request
    inputs = plan.keyed.plan.analyzers(unit)
    return CheckExplanation(
        unit=unit,
        pins=inputs.pinned(plan.snapshot.pins)
        if inputs is not None
        else plan.snapshot.pins,
        key=key,
        support=plan.support.get(unit),
        outcome=noted.get(key) if isinstance(key, str) else None,
        mutation=_mutation(plan, unit=unit, noted=noted, rejected=rejected),
        execution=execution,
        rejection=_rejection(key, rejected=rejected),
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
class ReferenceChanges:
    starts: InputChange[FrozenOrderedSet[SymbolId]]
    targets: FrozenOrderedDict[
        SymbolId, InputChange[FrozenOrderedSet[SymbolId]]
    ]


@final
@record
class SupportChanges:
    reads: FrozenOrderedDict[ReadFact | PositionFact, InputChange[Key]]
    references: FrozenOrderedDict[Read, ReferenceChanges]
    lookups: FrozenOrderedDict[RepoPath, InputChange[Presence]]
    analyzer_settings: FrozenOrderedDict[
        RepoPath | Setting, InputChange[Digest]
    ]


def _changes[K, V](
    before: OrderedMapping[K, V],
    after: OrderedMapping[K, V],
) -> Iterator[tuple[K, InputChange[V]]]:
    yield from (
        (key, InputChange(before=left, after=right))
        for key in FrozenOrderedSet(*before, *after)
        if (left := before.get(key)) != (right := after.get(key))
    )


def _facts(
    supports: Iterable[Support],
) -> OrderedMapping[ReadFact | PositionFact, Key]:
    reads = chain.from_iterable(support.reads.values() for support in supports)
    return FrozenOrderedDict.of_pairs(
        (fact, value)
        for evidence in reads
        for fact, value in evidence.facts.items()
    )


def _walks(supports: Iterable[Support]) -> OrderedMapping[Read, ReadEvidence]:
    return FrozenOrderedDict.of_pairs(
        (read, evidence)
        for support in supports
        for read, evidence in support.reads.items()
        if evidence.trace.starts
    )


def _reference_changes(
    before: ReadEvidence | None,
    after: ReadEvidence | None,
) -> ReferenceChanges | None:
    starts = InputChange(
        before=before.trace.starts if before is not None else None,
        after=after.trace.starts if after is not None else None,
    )
    targets = FrozenOrderedDict.of_pairs(
        _changes(
            before.trace.references
            if before is not None
            else FrozenOrderedDict(),
            after.trace.references
            if after is not None
            else FrozenOrderedDict(),
        )
    )
    if starts.before == starts.after and not targets:
        return None
    return ReferenceChanges(starts=starts, targets=targets)


def _references(
    before: Iterable[Support],
    after: Iterable[Support],
) -> Iterator[tuple[Read, ReferenceChanges]]:
    left, right = _walks(before), _walks(after)
    same = FrozenOrderedSet.of(
        each.digest for each in left.values()
    ) & FrozenOrderedSet.of(each.digest for each in right.values())
    changed = FrozenOrderedSet.of(
        read
        for side in (left, right)
        for read, evidence in side.items()
        if evidence.digest not in same
    )
    yield from (
        (read, changes)
        for read in changed
        if (changes := _reference_changes(left.get(read), right.get(read)))
        is not None
    )


def _paths(supports: Iterable[Support]) -> OrderedMapping[RepoPath, Presence]:
    lookups = chain.from_iterable(
        support.lookups.values() for support in supports
    )
    return FrozenOrderedDict.of_pairs(
        (path, presence)
        for lookup in lookups
        for path, presence in lookup.paths.items()
    )


def _settings(
    supports: Iterable[Support],
) -> OrderedMapping[RepoPath | Setting, Digest]:
    return FrozenOrderedDict.of_pairs(
        (setting.target, setting.digest)
        for support in supports
        for setting in support.analyzer_settings
    )


def key_change(
    before: CheckExplanation | None,
    after: CheckExplanation | None,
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
        return FrozenList(explanation.support)
    candidates = explanation.mutation.candidates
    tests = FrozenList.of(
        support
        for test in candidates.values()
        if (support := test.support) is not None
    )
    return (
        FrozenList(explanation.support, *tests)
        if len(tests) == len(candidates)
        else None
    )


def support_changes(
    before: CheckExplanation | None,
    after: CheckExplanation | None,
) -> SupportChanges | None:
    match _supports(before), _supports(after):
        case FrozenList() as left, FrozenList() as right:
            changed_reads = _changes(_facts(left), _facts(right))
            changed_settings = _changes(_settings(left), _settings(right))
            changed_lookups = _changes(_paths(left), _paths(right))
            return SupportChanges(
                reads=FrozenOrderedDict.of_pairs(changed_reads),
                references=FrozenOrderedDict.of_pairs(_references(left, right)),
                analyzer_settings=FrozenOrderedDict.of_pairs(changed_settings),
                lookups=FrozenOrderedDict.of_pairs(changed_lookups),
            )
        case _:
            return None
