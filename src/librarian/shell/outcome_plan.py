from hashlib import sha256
from pathlib import Path
from typing import Annotated, Final, Literal, final

from pygit2 import Commit, Repository
from std.codec import Json, Tags, decode
from std.collections import FrozenList
from std.consumers import duplicated
from std.files import read
from std.record import record
from std.result import Err, Ok, raised
from std.schema import Pattern

from librarian.shell.infrastructure.notes import plans
from librarian.shell.runtime import run

type Revision = Annotated[str, Pattern(regex=r"^[a-f0-9]{40}$")]
type UnitAddress = Annotated[str, Pattern(regex=r"^[a-f0-9]{64}$")]


@final
@record
class OutcomePlan:
    commit: Revision
    keys: FrozenList[UnitAddress]
    version: Literal[1] = 1


PLAN: Final = Json(OutcomePlan, tags=Tags.OMITTED)


@final
class InvalidPlanError(ValueError):
    def __init__(self, *, reason: str) -> None:
        super().__init__(reason)


def _validate_keys(plan: OutcomePlan) -> OutcomePlan:
    if plan.keys ^ duplicated(at_most=1):
        raise InvalidPlanError(reason="an outcome plan cannot repeat keys")
    return plan


def plan_json(plan: OutcomePlan) -> str:
    return raised(PLAN.render(plan)) + "\n"


def read_plan(path: Path) -> OutcomePlan:
    match path >> read >> decode(PLAN) > run:
        case Ok(plan):
            return _validate_keys(plan)
        case Err(OSError() as error):
            raise error
        case _:
            raise InvalidPlanError(
                reason="expected a complete version 1 outcome plan"
            )


def _fingerprint(plan: OutcomePlan) -> bytes:
    return sha256(raised(PLAN.render(plan)).encode()).digest()


def attest_plan(repository: Repository, plan: OutcomePlan) -> None:
    if (
        repository.head_is_unborn
        or str(repository.head.peel(Commit).id) != plan.commit
    ):
        raise InvalidPlanError(
            reason="the plan must describe the checked-out revision"
        )
    valid = _validate_keys(plan)
    plans.attest(
        repository, revision=valid.commit, fingerprint=_fingerprint(valid)
    )


def plan_is_attested(repository: Repository, plan: OutcomePlan) -> bool:
    return plans.attested(
        repository, revision=plan.commit, fingerprint=_fingerprint(plan)
    )
