from enum import Enum, auto
from itertools import pairwise
from typing import final
lazy from collections.abc import Iterable

from std.collections import FrozenList
from std.consumers import duplicated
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
class Coverage:
    executions: FrozenList[str] = FrozenList()
    bindings: FrozenList[str] = FrozenList()

    def valid(self) -> bool:
        return all(
            all(values)
            and all(left < right for left, right in pairwise(values))
            for values in (self.executions, self.bindings)
        )


def coverage(parts: Iterable[Coverage]) -> Coverage:
    given = FrozenList.of(parts)
    executions = FrozenList.of(
        sorted(stamp for item in given for stamp in item.executions)
    )
    if not executions:
        return Coverage()
    bindings = FrozenList.of(
        sorted(stamp for item in given for stamp in item.bindings)
    )
    return Coverage(executions=executions, bindings=bindings)


@final
@record
class Receipt:
    run: str
    checkout: Checkout
    coverage: Coverage

    def valid(self, checkout: Checkout | None) -> bool:
        return (
            bool(self.run)
            and self.checkout == checkout
            and self.coverage.valid()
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
    coverage: Coverage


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
) -> Coverage | Refused:
    groups = FrozenList.of(contributions)
    covered = coverage(item.coverage for item in groups)
    if (
        not groups
        or ((item.step for item in groups) ^ duplicated(at_most=1))
        or not covered.valid()
    ):
        return Refused.INCOMPLETE
    return covered
