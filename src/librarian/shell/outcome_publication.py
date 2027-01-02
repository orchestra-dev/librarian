from os import environ
from pathlib import Path
from re import fullmatch
from shutil import which
from typing import Final, Literal, final

from pygit2 import Commit, Oid, Repository
from std.codec import Json, Tags, decode
from std.collections import FrozenList, FrozenOrderedDict
from std.command import Argv, executed
from std.effect import do
from std.record import record
from std.result import Ok
from std.schema import Malformed
lazy from std.effect import Effect, Environment, Steps

from librarian.core.keys import Key
from librarian.shell.infrastructure.notes.data import outcome_oid
from librarian.shell.infrastructure.notes.store import (
    clear_published_staging,
    staged_tip,
)
from librarian.shell.infrastructure.notes.transport import (
    MAIN_BRANCH,
    Promotion,
    SnapshotPlan,
    SnapshotRemote,
    publish_main,
    publish_pr,
    retire_pr,
)
from librarian.shell.outcome_plan import (
    InvalidPlanError,
    OutcomePlan,
    Revision,
    plan_is_attested,
    read_plan,
)
from librarian.shell.outcome_request import (
    PromotedPublication,
    Publication,
    PullPublication,
)
from librarian.shell.outcome_scope import OUTCOME_SCOPE


@final
@record
class OpenPull:
    state: Literal["open"]
    base: str
    head: Revision


@final
@record
class ClosedPull:
    state: Literal["closed"]
    base: str


@final
@record
class MergedPull:
    state: Literal["merged"]
    base: str
    revision: Revision


type PullRequest = OpenPull | ClosedPull | MergedPull

PULL: Final = Json(PullRequest, tags=Tags.OMITTED)
PULL_FIELDS: Final = """
if .state == "open" and .merged == false then
    {state: "open", base: .base.ref, head: .head.sha}
elif .state == "closed" and .merged == true then
    {state: "merged", base: .base.ref, revision: .merge_commit_sha}
elif .state == "closed" and .merged == false then
    {state: "closed", base: .base.ref}
else error("unexpected pull request state")
end
"""


def _project(repository: Repository) -> str:
    origin = next(
        (remote for remote in repository.remotes if remote.name == "origin"),
        None,
    )
    if origin is None:
        raise InvalidPlanError(reason="PR publication requires a GitHub origin")
    url = origin.url or ""
    if origin.push_url and origin.push_url != url:
        raise InvalidPlanError(
            reason="origin must fetch and publish to the same repository"
        )
    match fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)",
        url.removesuffix(".git"),
    ):
        case None:
            raise InvalidPlanError(
                reason="PR publication requires a GitHub origin"
            )
        case found:
            return found.group(1)


@do
def _pull(
    remote: SnapshotRemote,
    *,
    number: int,
) -> Steps[PullRequest, OSError, Environment]:
    if number < 1:
        raise InvalidPlanError(reason="expected a positive pull request number")
    environment = FrozenOrderedDict.of(environ) | FrozenOrderedDict.of_pairs(
        remote.environment.items()
    )
    executable = which("gh", path=environment.get("PATH"))
    if executable is None:
        raise InvalidPlanError(
            reason="GitHub CLI is required for PR publication"
        )
    asking = Argv(
        executable,
        "api",
        "--hostname",
        "github.com",
        "--jq",
        PULL_FIELDS,
        f"repos/{_project(remote.repository)}/pulls/{number}",
    )
    result = yield from asking >> executed(env=environment)
    if result.status:
        raise InvalidPlanError(
            reason=f"GitHub could not confirm the state of PR {number}"
        )
    match (yield from (Ok(result.stdout) >> decode(PULL)).merged()):
        case Malformed():
            raise InvalidPlanError(
                reason="GitHub returned an invalid pull request"
            )
        case pull:
            pass
    if pull.base != "main":
        raise InvalidPlanError(reason=f"PR {number} must target main")
    return pull


@do
def _open_head(
    remote: SnapshotRemote,
    *,
    number: int,
) -> Steps[Oid | None, OSError, Environment]:
    match (yield from _pull(remote, number=number)):
        case OpenPull(head=head):
            return outcome_oid(head)
        case _:
            return None


@do
def _closed(
    remote: SnapshotRemote,
    *,
    number: int,
    state: type[ClosedPull | MergedPull],
) -> Steps[bool, OSError, Environment]:
    pull = yield from _pull(remote, number=number)
    return isinstance(pull, state)


@do
def _merged(
    remote: SnapshotRemote,
    *,
    number: int,
    revision: str,
) -> Steps[bool, OSError, Environment]:
    match (yield from _pull(remote, number=number)):
        case MergedPull(revision=merged):
            return merged == revision
        case _:
            return False


@do
def _main_head(
    remote: SnapshotRemote,
    *,
    revision: Oid,
) -> Steps[Oid | None, OSError, Environment]:
    if not _checked_out(remote.repository, revision):
        return None
    refs = yield from remote.refs(MAIN_BRANCH)
    return refs.get(MAIN_BRANCH)


def _checked_out(repository: Repository, revision: Oid) -> bool:
    return (
        not repository.head_is_unborn
        and repository.head.peel(Commit).id == revision
    )


@do
def publish(
    remote: SnapshotRemote,
    *,
    request: Publication,
) -> Steps[bool, Exception, Environment]:
    repository = remote.repository
    manifest = _verified_plan(repository, request.path)
    revision = outcome_oid(manifest.commit)
    if not _checked_out(repository, revision):
        raise InvalidPlanError(
            reason="the plan revision must match the checked-out commit"
        )
    scope = (
        f"pr/{request.number}"
        if isinstance(request, PullPublication)
        else "main"
    )
    environment = FrozenOrderedDict.of_pairs(
        remote.environment.items()
    ) | FrozenOrderedDict((OUTCOME_SCOPE, scope))
    staged = staged_tip(repository, revision=revision, environment=environment)
    plan = SnapshotPlan(
        revision=revision,
        keys=FrozenList.of(Key(key) for key in manifest.keys),
        observations=(staged,) if staged is not None else (),
    )
    done = yield from _publish(remote, request=request, plan=plan)
    if done and staged is not None:
        _ = clear_published_staging(
            repository,
            revision=revision,
            environment=environment,
            staged=staged,
            keys=plan.keys,
        )
    return done


def _verified_plan(repository: Repository, path: Path) -> OutcomePlan:
    plan = read_plan(path)
    if not plan_is_attested(repository, plan):
        raise InvalidPlanError(
            reason="run checks outcome-plan on the complete revision before publication"
        )
    return plan


def _publish(
    remote: SnapshotRemote,
    *,
    request: Publication,
    plan: SnapshotPlan,
) -> Effect[bool, Exception, Environment]:
    match request:
        case PullPublication():
            return publish_pr(
                remote,
                number=request.number,
                plan=plan,
                current=_open_head(remote, number=request.number),
                merged=_closed(
                    remote, number=request.number, state=MergedPull
                ),
            )
        case _:
            pass

    return publish_main(
        remote,
        plan=plan,
        current=_main_head(remote, revision=plan.revision),
        promotion=_promotion(remote, request=request),
    )


def _promotion(
    remote: SnapshotRemote,
    *,
    request: Publication,
) -> Promotion | None:
    match request:
        case PromotedPublication(number=number, merge_plan=path):
            merged = _verified_plan(remote.repository, path)
            return Promotion(
                number=number,
                merged=_merged(
                    remote, number=number, revision=merged.commit
                ),
                keys=FrozenList.of(Key(key) for key in merged.keys),
            )
        case _:
            return None


def retire(
    remote: SnapshotRemote,
    *,
    number: int,
) -> Effect[bool, Exception, Environment]:
    return retire_pr(
        remote,
        number=number,
        closed=_closed(remote, number=number, state=ClosedPull),
    )
