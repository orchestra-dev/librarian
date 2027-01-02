from re import fullmatch
from typing import Final, final

from std.collections import FrozenOrderedSet
from std.record import record

lazy from librarian.shell.process_environment import EnvironmentVariables

OUTCOME_SCOPE: Final = "LIBRARIAN_OUTCOME_SCOPE"
OUTCOME_REVISION: Final = "LIBRARIAN_OUTCOME_REVISION"


@final
@record
class OutcomeScope:
    name: str
    number: int | None = None
    included: FrozenOrderedSet[int] = FrozenOrderedSet()

    @property
    def writable(self) -> bool:
        return not self.included


MAIN_SCOPE: Final = OutcomeScope(name="main")


@final
class InvalidOutcomeScopeError(ValueError):
    def __init__(self) -> None:
        super().__init__(
            f"{OUTCOME_SCOPE} must be main, pr/<number>, or merge/<numbers>"
        )


def outcome_scope(environment: EnvironmentVariables) -> OutcomeScope | None:
    match scope := environment.get(OUTCOME_SCOPE):
        case None | "":
            return None
        case "main":
            return MAIN_SCOPE
        case str() if fullmatch(r"pr/[1-9][0-9]*", scope):
            return OutcomeScope(
                name=scope, number=int(scope.removeprefix("pr/"))
            )
        case str() if fullmatch(r"merge/[1-9][0-9]*(,[1-9][0-9]*)*", scope):
            included = FrozenOrderedSet.of(
                int(part) for part in scope.removeprefix("merge/").split(",")
            )
            return OutcomeScope(name=scope, included=included)
        case _:
            raise InvalidOutcomeScopeError
