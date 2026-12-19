from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Final, Literal, final

from pydantic import StringConstraints, TypeAdapter, ValidationError
from pygit2 import Commit, Repository
from std.collections import FrozenList, duplicates
from std.effect import effect
from std.files import read_bytes, renamed, write_bytes
from std.record import record
from std.result import Err, Ok, catching, raised, value

from librarian.shell.infrastructure.outcome_notes.data import outcome_oid
from librarian.shell.infrastructure.shared.files import (
    STATE_DIR,
    common_git_dir,
    directories_below,
    read_optional,
)
from librarian.shell.runtime import run

type Revision = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{40}$")]
type UnitAddress = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


@final
@record
class OutcomePlan:
    commit: Revision
    keys: FrozenList[UnitAddress]
    version: Literal[1] = 1


PLAN: Final = TypeAdapter(OutcomePlan)


@final
class InvalidPlanError(ValueError):
    def __init__(self, *, reason: str) -> None:
        super().__init__(reason)


def _validate_keys(plan: OutcomePlan) -> OutcomePlan:
    if duplicates(plan.keys):
        raise InvalidPlanError(reason="an outcome plan cannot repeat keys")
    return plan


def plan_json(plan: OutcomePlan) -> str:
    return PLAN.dump_json(plan).decode() + "\n"


def read_plan(path: Path) -> OutcomePlan:
    contents = raised(run(read_bytes(path)))
    plan = catching(ValidationError)(PLAN.validate_json)(contents)
    if isinstance(plan, Err):
        raise InvalidPlanError(
            reason="expected a complete version 1 outcome plan"
        ) from None
    return _validate_keys(plan.value)


def _receipt(git_dir: Path, plan: OutcomePlan) -> Path:
    return (
        git_dir / STATE_DIR / "outcome-plans-v1" / str(outcome_oid(plan.commit))
    )


def _fingerprint(plan: OutcomePlan) -> bytes:
    return sha256(PLAN.dump_json(plan)).digest()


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
    value(
        run(
            _write_receipt(
                path, git_dir=git_dir, fingerprint=_fingerprint(plan)
            )
        )
    )


@effect
async def _write_receipt(
    path: Path, *, git_dir: Path, fingerprint: bytes
) -> Ok[None]:
    _ = await directories_below(git_dir, path.parent)
    with TemporaryDirectory(dir=path.parent) as folder:
        written = Path(folder) / "plan"
        raised(await write_bytes(written, fingerprint))
        raised(await renamed(written, to=path))
    return Ok(None)


def plan_is_attested(repository: Repository, plan: OutcomePlan) -> bool:
    git_dir = common_git_dir(Path(repository.path))
    return read_optional(_receipt(git_dir, plan)) == _fingerprint(plan)
