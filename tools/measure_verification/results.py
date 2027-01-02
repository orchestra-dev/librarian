from enum import StrEnum, auto
from typing import final

from std.collections import FrozenList, FrozenOrderedDict
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core.outcomes import Observed, Passed
lazy from librarian.core.keys import Key
lazy from librarian.core.outcomes import Noted
lazy from librarian.core.tree import RepoPath
lazy from tools.replay_results import CaseResult


class Decision(StrEnum):
    REUSED = auto()
    EXECUTED = auto()
    UNKEYABLE = auto()
    INVENTORY_CHANGED = auto()


@final
@record
class Unkeyable:
    reason: str


@final
@record
class KeyedUnit:
    node: str
    cases: FrozenList[str]
    key: Key | Unkeyable
    path: RepoPath | None


def _decision(
    unit: KeyedUnit,
    *,
    noted: OrderedMapping[Key, Noted | None],
    previous: OrderedMapping[Key, FrozenList[CaseResult]],
) -> Decision:
    match unit.key:
        case Unkeyable():
            return Decision.UNKEYABLE
        case _:
            pass
    match noted.get(unit.key):
        case Observed(outcome=Passed()):
            prior = previous.get(unit.key, FrozenList())
            return (
                Decision.REUSED
                if prior
                and FrozenList.of(case.node for case in prior) == unit.cases
                else Decision.INVENTORY_CHANGED
            )
        case _:
            return Decision.EXECUTED


def plan(
    units: OrderedSequence[KeyedUnit],
    *,
    noted: OrderedMapping[Key, Noted | None],
    previous: OrderedMapping[Key, FrozenList[CaseResult]],
) -> OrderedMapping[str, Decision]:
    return FrozenOrderedDict.of_pairs(
        (unit.node, _decision(unit, noted=noted, previous=previous))
        for unit in units
    )
