from functools import partial
from os import environ
from pathlib import Path
from re import fullmatch
from shutil import which
from subprocess import run
from typing import Final, Literal, TypedDict

from pydantic import TypeAdapter, ValidationError
from pygit2 import Commit, Oid, Repository
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.keys import Key
from librarian.shell.infrastructure.notes import (
    clear_published_staging,
    staged_tip,
)
from librarian.shell.infrastructure.outcome_notes.plans import (
    InvalidPlanError,
    OutcomePlan,
    Revision,
    plan_is_attested,
    read_plan,
)
from librarian.shell.infrastructure.outcome_notes.transport import (
    LEGACY_REF,
    Migration,
    Promotion,
    SnapshotPlan,
    SnapshotRemote,
    publish_main,
    publish_pr,
    retire_pr,
)
from librarian.shell.outcome_request import Publication


class Branch(TypedDict, closed=True):
    ref: str
    sha: Revision


class PullRequest(TypedDict, closed=True):
    state: Literal["open", "closed"]
    merged: bool
    merge_commit_sha: Revision | None
    head: Branch
    base: Branch


PULL: Final = TypeAdapter(PullRequest)
MAIN: Final = "refs/heads/main"


def _project(repository: Repository) -> str:
    origin = repository.remotes["origin"]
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
    environment = FrozenOrderedDict.of(environ) | remote.environment
    executable = which("gh", path=environment.get("PATH"))
    if executable is None:
        raise InvalidPlanError(
            reason="GitHub CLI is required for PR publication"
        )
    result = run(
        (
            executable,
            "api",
            "--hostname",
            "github.com",
            "--jq",
            "{state,merged,merge_commit_sha,head:(.head|{ref,sha}),base:(.base|{ref,sha})}",
            f"repos/{_project(remote.repository)}/pulls/{number}",
        ),
        env=environment,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise InvalidPlanError(
            reason=f"GitHub could not confirm the state of PR {number}"
        )
    try:
        pull = PULL.validate_json(result.stdout)
    except ValidationError:
        raise InvalidPlanError(
            reason="GitHub returned an invalid pull request"
        ) from None
    if pull["base"]["ref"] != "main":
        raise InvalidPlanError(reason=f"PR {number} must target main")
    return pull


def _open_head(remote: SnapshotRemote, *, number: int) -> Oid | None:
    pull = _pull(remote, number=number)
    return Oid(hex=pull["head"]["sha"]) if pull["state"] == "open" else None


def _closed(remote: SnapshotRemote, *, number: int, merged: bool) -> bool:
    pull = _pull(remote, number=number)
    return pull["state"] == "closed" and pull["merged"] == merged


def _merged(remote: SnapshotRemote, *, number: int, revision: str) -> bool:
    pull = _pull(remote, number=number)
    return (
        pull["merged"]
        and pull["state"] == "closed"
        and pull["merge_commit_sha"] == revision
    )


def _main_head(remote: SnapshotRemote) -> Oid | None:
    return remote.refs(MAIN).get(MAIN)


def _validate_request(request: Publication) -> None:
    match request:
        case Publication(retire_legacy=True, migrate=False):
            reason = "--retire-legacy requires --migrate"
        case Publication(migrate=True) if (
            request.promote is not None or request.pr is not None
        ):
            reason = "migration requires the main scope"
        case Publication() if (request.promote is None) != (
            request.merge_plan is None
        ):
            reason = "--promote requires the complete plan for the actual merge commit"
        case Publication() if (
            request.pr is not None and request.promote is not None
        ):
            reason = "choose either PR publication or promotion"
        case _:
            return
    raise InvalidPlanError(reason=reason)


def _checked_out(repository: Repository, revision: Oid) -> bool:
    return (
        not repository.head_is_unborn
        and repository.head.peel(Commit).id == revision
    )


def publish(remote: SnapshotRemote, *, request: Publication) -> bool:
    _validate_request(request)
    repository = remote.repository
    manifest = _verified_plan(repository, request.path)
    revision = Oid(hex=manifest.commit)
    if not _checked_out(repository, revision):
        raise InvalidPlanError(
            reason="the plan revision must match the checked-out commit"
        )
    scope = f"pr/{request.pr}" if request.pr is not None else "main"
    environment = FrozenOrderedDict.of(remote.environment) | FrozenOrderedDict((
        ("LIBRARIAN_OUTCOME_SCOPE", scope),
    ))
    staged = staged_tip(repository, revision=revision, environment=environment)
    legacy = _legacy_tip(repository) if request.migrate else None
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
    if request.pr is not None:
        return publish_pr(
            remote,
            number=request.pr,
            plan=plan,
            current=partial(_open_head, remote, number=request.pr),
            merged=partial(_closed, remote, number=request.pr, merged=True),
        )
    migration = _migration(request)
    return publish_main(
        remote,
        plan=plan,
        current=lambda: (
            _main_head(remote)
            if _checked_out(remote.repository, plan.revision)
            else None
        ),
        promotion=_promotion(remote, request=request),
        migration=migration,
    )


def _promotion(
    remote: SnapshotRemote, *, request: Publication
) -> Promotion | None:
    match request:
        case Publication(promote=int() as number, merge_plan=Path() as path):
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


def _migration(request: Publication) -> Migration | None:
    if not request.migrate:
        return None
    return (
        Migration.RETIRE_LEGACY
        if request.retire_legacy
        else Migration.RETAIN_LEGACY
    )


def retire(remote: SnapshotRemote, *, number: int) -> bool:
    return retire_pr(
        remote,
        number=number,
        closed=partial(_closed, remote, number=number, merged=False),
    )
