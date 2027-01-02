from math import comb, fsum
from typing import Final, Literal, final

from std.collections import FrozenList, OrderedSequence
from std.record import record

from tools.measure_verification.report import distribution

MAX_PROBABILITY: Final = 0.05


@final
@record
class Savings:
    differences: FrozenList[float]
    median: float | None
    total: float
    wins: int
    ties: int
    losses: int
    probability: float
    decision: Literal["pass", "block"]


def savings(differences: OrderedSequence[float]) -> Savings:
    size = len(differences)
    wins = sum(delta > 0 for delta in differences)
    ties = differences.count(0.0)
    probability = sum(comb(size, count) for count in range(wins, size + 1)) / (
        1 << size
    )
    total = fsum(differences)
    return Savings(
        differences=FrozenList.of(differences),
        median=distribution(differences).median if differences else None,
        total=total,
        wins=wins,
        ties=ties,
        losses=size - wins - ties,
        probability=probability,
        decision="pass"
        if probability <= MAX_PROBABILITY and total > 0
        else "block",
    )
