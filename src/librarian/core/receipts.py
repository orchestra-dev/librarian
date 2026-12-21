from enum import Enum, auto
from typing import final
lazy from collections.abc import Iterable

from std.collections import FrozenList, FrozenOrderedSet, duplicates
from std.record import record

from librarian.core.digests import content_digest


@final
@record
class Checkout:
    commit: str
    tree: str
    index: str


@final
@record
class Receipt:
    run: str
    checkout: Checkout
    executions: FrozenList[str]

    def covers(self, expected: Iterable[str]) -> bool:
        return self.executions == FrozenList(sorted(expected))

    def valid(self, checkout: Checkout | None) -> bool:
        return (
            bool(self.run)
            and self.checkout == checkout
            and self.covers(FrozenOrderedSet(self.executions))
            and all(self.executions)
        )


@final
@record
class Step:
    project: str
    stage: str

    def identity(self) -> str:
        return content_digest(
            f"{len(self.project)}:{self.project}{self.stage}".encode()
        )


@final
@record
class Contribution:
    run: str
    step: Step
    executions: FrozenList[str]


@final
@record
class Started:
    run: str
    checkout: Checkout


class Refused(Enum):
    CHANGED = auto()
    SUPERSEDED = auto()
    INCOMPLETE = auto()


def combined(
    contributions: Iterable[Contribution],
) -> FrozenList[str] | Refused:
    groups = FrozenList(contributions)
    stamps = FrozenList(
        sorted(stamp for item in groups for stamp in item.executions)
    )
    if (
        not groups
        or duplicates((item.step for item in groups), at_most=1)
        or duplicates(stamps, at_most=1)
        or not all(stamps)
    ):
        return Refused.INCOMPLETE
    return stamps
