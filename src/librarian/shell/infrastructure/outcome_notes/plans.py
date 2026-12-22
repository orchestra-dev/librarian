from hashlib import sha256
from pathlib import Path
from typing import Annotated, Final, Literal, final

from pygit2 import Commit, Repository
from std.codec import Json
from std.collections import FrozenList, duplicates
from std.files import read, write
from std.record import record
from std.result import Err, Ok, raised, value
from std.schema import Pattern

from librarian.shell.infrastructure.outcome_notes.data import outcome_oid
from librarian.shell.infrastructure.shared.files import (
    STATE_DIR,
    common_git_dir,
    directories_below,
    read_optional,
)
from librarian.shell.runtime import run

type Revision = Annotated[str, Pattern(regex=r"^[a-f0-9]{40}$")]
type UnitAddress = Annotated[str, Pattern(regex=r"^[a-f0-9]{64}$")]


@final
@record
class OutcomePlan:
    commit: Revision
    keys: FrozenList[UnitAddress]
    version: Literal[1] = 1


PLAN: Final = Json(OutcomePlan, preserve_type=False)


@final
class InvalidPlanError(ValueError):
    def __init__(self, *, reason: str) -> None:
        super().__init__(reason)


def _validate_keys(plan: OutcomePlan) -> OutcomePlan:
    if duplicates(plan.keys):
        raise InvalidPlanError(reason="an outcome plan cannot repeat keys")
    return plan


def plan_json(plan: OutcomePlan) -> str:
    return raised(PLAN.render(plan)) + "\n"


def read_plan(path: Path) -> OutcomePlan:
    match path >> read(PLAN) > run:
        case Ok(plan):
            return _validate_keys(plan)
        case Err(OSError() as error):
            raise error
        case _:
            raise InvalidPlanError(
                reason="expected a complete version 1 outcome plan"
            )


def _receipt(git_dir: Path, plan: OutcomePlan) -> Path:
    return (
        git_dir / STATE_DIR / "outcome-plans-v1" / str(outcome_oid(plan.commit))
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
    git_dir = common_git_dir(Path(repository.path))
    path = _receipt(git_dir, _validate_keys(plan))
    value(directories_below(git_dir, path.parent) > run)
    raised(_fingerprint(plan) >> write(bytes, mode="replace") >> path > run)


def plan_is_attested(repository: Repository, plan: OutcomePlan) -> bool:
    git_dir = common_git_dir(Path(repository.path))
    return read_optional(_receipt(git_dir, plan)) == _fingerprint(plan)
