from functools import partial
from os import environ
from pathlib import Path
from re import fullmatch
from shutil import which
from typing import Final, Literal, final

from pydantic import TypeAdapter, ValidationError
from pygit2 import Commit, Oid, Repository
from std.collections import FrozenList, FrozenOrderedDict
from std.command import executed
from std.record import record
from std.result import Err, catching, raised

from librarian.core.keys import Key
from librarian.shell.infrastructure.notes import (
    clear_published_staging,
    staged_tip,
)
from librarian.shell.infrastructure.outcome_notes.data import outcome_oid
from librarian.shell.infrastructure.outcome_notes.plans import (
    InvalidPlanError,
    OutcomePlan,
    Revision,
    plan_is_attested,
    read_plan,
)
from librarian.shell.infrastructure.outcome_notes.transport import (
    LEGACY_REF,
    Promotion,
    SnapshotPlan,
    SnapshotRemote,
    publish_main,
    publish_pr,
    retire_pr,
)
from librarian.shell.outcome_request import (
    MainPublication,
    PromotedPublication,
    Publication,
    PullPublication,
)
from librarian.shell.runtime import run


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

PULL: Final = TypeAdapter(PullRequest)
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
MAIN: Final = "refs/heads/main"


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
    match = fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)",
        url.removesuffix(".git"),
    )
    if match is None:
        raise InvalidPlanError(reason="PR publication requires a GitHub origin")
    return match.group(1)


def _pull(remote: SnapshotRemote, *, number: int) -> PullRequest:
    if number < 1:
        raise InvalidPlanError(reason="expected a positive pull request number")
    environment = FrozenOrderedDict.of(environ) | FrozenOrderedDict(
        remote.environment.items()
    )
    executable = which("gh", path=environment.get("PATH"))
    if executable is None:
        raise InvalidPlanError(
            reason="GitHub CLI is required for PR publication"
        )
    result = raised(
        run(
            executed(
                (
                    executable,
                    "api",
                    "--hostname",
                    "github.com",
                    "--jq",
                    PULL_FIELDS,
                    f"repos/{_project(remote.repository)}/pulls/{number}",
                ),
                env=environment,
            )
        )
    )
    if result.status:
        raise InvalidPlanError(
            reason=f"GitHub could not confirm the state of PR {number}"
        )
    decoded = catching(ValidationError)(PULL.validate_json)(result.stdout)
    if isinstance(decoded, Err):
        raise InvalidPlanError(
            reason="GitHub returned an invalid pull request"
        ) from None
    pull = decoded.value
    if pull.base != "main":
        raise InvalidPlanError(reason=f"PR {number} must target main")
    return pull


def _open_head(remote: SnapshotRemote, *, number: int) -> Oid | None:
    pull = _pull(remote, number=number)
    return outcome_oid(pull.head) if isinstance(pull, OpenPull) else None


def _closed(
    remote: SnapshotRemote, *, number: int, state: type[ClosedPull | MergedPull]
) -> bool:
    return isinstance(_pull(remote, number=number), state)


def _merged(remote: SnapshotRemote, *, number: int, revision: str) -> bool:
    pull = _pull(remote, number=number)
    return isinstance(pull, MergedPull) and pull.revision == revision


def _main_head(remote: SnapshotRemote) -> Oid | None:
    return remote.refs(MAIN).get(MAIN)


def _checked_out(repository: Repository, revision: Oid) -> bool:
    return (
        not repository.head_is_unborn
        and repository.head.peel(Commit).id == revision
    )


def publish(remote: SnapshotRemote, *, request: Publication) -> bool:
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
    environment = FrozenOrderedDict(
        remote.environment.items()
    ) | FrozenOrderedDict((("LIBRARIAN_OUTCOME_SCOPE", scope),))
    staged = staged_tip(repository, revision=revision, environment=environment)
    legacy = (
        _legacy_tip(repository)
        if isinstance(request, MainPublication)
        and request.migration is not None
        else None
    )
    plan = SnapshotPlan(
        revision=revision,
        keys=FrozenList(Key(key) for key in manifest.keys),
        observations=FrozenList(
            tip for tip in (staged, legacy) if tip is not None
        ),
    )
    done = _publish(remote, request=request, plan=plan)
    if done and staged is not None:
        _ = clear_published_staging(
            repository,
            revision=revision,
            environment=environment,
            staged=staged,
            keys=plan.keys,
        )
    return done


def _legacy_tip(repository: Repository) -> Oid | None:
    if ref := repository.references.get(LEGACY_REF):
        return ref.peel(Commit).id
    return None


def _verified_plan(repository: Repository, path: Path) -> OutcomePlan:
    plan = read_plan(path)
    if not plan_is_attested(repository, plan):
        raise InvalidPlanError(
            reason="run checks outcome-plan on the complete revision before publication"
        )
    return plan


def _publish(
    remote: SnapshotRemote, *, request: Publication, plan: SnapshotPlan
) -> bool:
    if isinstance(request, PullPublication):
        return publish_pr(
            remote,
            number=request.number,
            plan=plan,
            current=partial(_open_head, remote, number=request.number),
            merged=partial(
                _closed, remote, number=request.number, state=MergedPull
            ),
        )

    def current() -> Oid | None:
        return (
            _main_head(remote)
            if _checked_out(remote.repository, plan.revision)
            else None
        )

    return publish_main(
        remote,
        plan=plan,
        current=current,
        promotion=_promotion(remote, request=request),
        migration=request.migration
        if isinstance(request, MainPublication)
        else None,
    )


def _promotion(
    remote: SnapshotRemote, *, request: Publication
) -> Promotion | None:
    match request:
        case PromotedPublication(number=number, merge_plan=path):
            merged = _verified_plan(remote.repository, path)
            return Promotion(
                number=number,
                merged=partial(
                    _merged, remote, number=number, revision=merged.commit
                ),
                keys=FrozenList(Key(key) for key in merged.keys),
            )
        case _:
            return None


def retire(remote: SnapshotRemote, *, number: int) -> bool:
    return retire_pr(
        remote,
        number=number,
        closed=partial(_closed, remote, number=number, state=ClosedPull),
    )
