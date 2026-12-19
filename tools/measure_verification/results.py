from enum import StrEnum, auto
from typing import Final, final

from pydantic import TypeAdapter
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core.outcomes import Observed, Passed
from librarian.shell.wire import Listed
lazy from librarian.core.keys import Key
lazy from librarian.core.outcomes import Noted


class Decision(StrEnum):
    REUSED = auto()
    EXECUTED = auto()
    UNKEYABLE = auto()


class CaseOutcome(StrEnum):
    PASSED = auto()
    FAILED = auto()
    SKIPPED = auto()


@final
@record
class CaseResult:
    node: str
    outcome: CaseOutcome


@final
@record
class Suite:
    inventory: Listed[str]
    outcomes: Listed[CaseResult]

    @property
    def by_node(self) -> OrderedMapping[str, CaseOutcome]:
        return FrozenOrderedDict(
            (case.node, case.outcome) for case in self.outcomes
        )


EMPTY_SUITE: Final = Suite(inventory=FrozenList(), outcomes=FrozenList())
SUITE: Final = TypeAdapter(Suite)


@final
@record
class Comparison:
    stale_passes: Listed[str] = FrozenList()
    inventory_changed: Listed[str] = FrozenList()
    outcomes_differ: Listed[str] = FrozenList()

    @property
    def comparable(self) -> bool:
        return not (
            self.stale_passes or self.inventory_changed or self.outcomes_differ
        )


def _decision(
    key: Key | None, *, noted: OrderedMapping[Key, Noted | None]
) -> Decision:
    if key is None:
        return Decision.UNKEYABLE
    match noted.get(key):
        case Observed(outcome=Passed()):
            return Decision.REUSED
        case _:
            return Decision.EXECUTED


def plan(
    units: OrderedMapping[str, Key | None],
    *,
    noted: OrderedMapping[Key, Noted | None],
) -> OrderedMapping[str, Decision]:
    return FrozenOrderedDict(
        (unit, _decision(key, noted=noted)) for unit, key in units.items()
    )


def compare(
    inventory: OrderedSequence[str],
    *,
    reused: OrderedSequence[str],
    selected: Suite,
    fresh: Suite,
) -> Comparison:
    known = FrozenOrderedSet(inventory)
    skipped = FrozenOrderedSet(reused)
    ran, reference = selected.by_node, fresh.by_node
    changed = (
        (known ^ FrozenOrderedSet(fresh.inventory))
        | ((known - skipped) ^ FrozenOrderedSet(selected.inventory))
        | (FrozenOrderedSet(selected.inventory) ^ FrozenOrderedSet(ran))
        | (FrozenOrderedSet(fresh.inventory) ^ FrozenOrderedSet(reference))
    )
    stale = FrozenOrderedSet(
        node for node in reused if reference.get(node) is CaseOutcome.FAILED
    )
    unexpected_reuse = (
        node
        for node in (skipped & FrozenOrderedSet(reference)) - stale
        if reference.get(node) is not CaseOutcome.PASSED
    )
    differing = (
        node
        for node, actual in ran.items()
        if node in reference and actual != reference.get(node)
    )
    return Comparison(
        stale_passes=FrozenList(sorted(stale)),
        inventory_changed=FrozenList(sorted(changed)),
        outcomes_differ=FrozenList(sorted((*unexpected_reuse, *differing))),
    )
