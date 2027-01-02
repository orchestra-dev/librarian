from enum import StrEnum, auto
from typing import Protocol, final
lazy from collections.abc import Iterable

from std.collections import FrozenList, FrozenOrderedSet
from std.record import record

lazy from librarian.core.holds import Commit
lazy from librarian.core.keys import Key
lazy from librarian.core.symbols import Span
lazy from librarian.core.tree import RepoPath


@final
@record
class Finding:
    path: RepoPath
    span: Span | None
    rule: str
    message: str


@final
@record
class Passed:
    pass


@final
@record
class Failed:
    first: Finding
    rest: FrozenList[Finding]

    @property
    def findings(self) -> FrozenList[Finding]:
        return FrozenList(self.first, *self.rest)


type Outcome = Passed | Failed


class Evidence(StrEnum):
    UNAUDITED = auto()
    PYTEST_READS = auto()


@final
@record
class Observed:
    outcome: Outcome
    commit: Commit
    evidence: Evidence = Evidence.UNAUDITED


class OutcomeValues(Protocol):
    def items(self) -> Iterable[tuple[Key, Observed]]: ...


@final
@record
class NonDeterministic:
    observed: FrozenList[Observed]


type Noted = Observed | NonDeterministic


def agreed(observed: Iterable[Observed]) -> Noted | None:
    listed = FrozenList.of(observed)
    outcomes = FrozenOrderedSet.of(each.outcome for each in listed)
    match listed:
        case []:
            return None
        case [first, *_] if len(outcomes) == 1:
            return next(
                (
                    each
                    for each in listed
                    if each.evidence is Evidence.PYTEST_READS
                ),
                first,
            )
        case _:
            return NonDeterministic(observed=listed)
