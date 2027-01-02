lazy from pathlib import Path

from pygit2 import Commit, Repository, init_repository
from std.collections import FrozenList, FrozenOrderedDict

from librarian.shell.infrastructure.notes.store import (
    LOCAL_OUTCOMES,
    clear_published_staging,
    outcomes_at,
    staged_tip,
)
from tests import outcome_commits
from tests.outcome_commits import (
    CONFLICT,
    FAILED,
    NEW,
    PASSED,
)


def test_a_scope_cannot_stage_outcomes_before_the_first_commit(
    tmp_path: Path,
) -> None:
    repository = init_repository(tmp_path)
    outcomes = outcomes_at(
        repository,
        environment=FrozenOrderedDict[str, str]((
            "LIBRARIAN_OUTCOME_SCOPE",
            "pr/27",
        )),
    )

    outcomes.put(FrozenOrderedDict((NEW, PASSED)))

    assert outcomes.noted((NEW,)).get(NEW) is None
    assert LOCAL_OUTCOMES not in repository.references


def test_staged_outcomes_stay_in_their_scope_and_revision(
    tmp_path: Path,
) -> None:
    repository = init_repository(tmp_path)
    revision = outcome_commits.revision(repository, parents=FrozenList())
    environment = FrozenOrderedDict[str, str]((
        "LIBRARIAN_OUTCOME_SCOPE",
        "pr/12",
    ))
    scoped = outcomes_at(repository, environment=environment)
    scoped.put(FrozenOrderedDict((CONFLICT, FAILED)))
    assert not repository.references.get(LOCAL_OUTCOMES)
    assert (
        staged_tip(repository, revision=revision, environment=environment)
        is not None
    )
    assert (
        staged_tip(
            repository,
            revision=revision,
            environment=FrozenOrderedDict[str, str]((
                "LIBRARIAN_OUTCOME_SCOPE",
                "pr/13",
            )),
        )
        is None
    )
    assert (
        outcomes_at(repository, environment=FrozenOrderedDict[str, str]())
        .noted((CONFLICT,))
        .get(CONFLICT)
        is None
    )
    assert (
        outcomes_at(
            repository,
            environment=FrozenOrderedDict[str, str]((
                "LIBRARIAN_OUTCOME_SCOPE",
                "pr/13",
            )),
        )
        .noted((CONFLICT,))
        .get(CONFLICT)
        is None
    )
    _ = outcome_commits.revision(repository, parents=FrozenList(revision))
    assert (
        outcomes_at(repository, environment=environment)
        .noted((CONFLICT,))
        .get(CONFLICT)
        is None
    )

    pinned = outcomes_at(
        repository,
        environment=environment
        | FrozenOrderedDict[str, str]((
            "LIBRARIAN_OUTCOME_REVISION",
            str(revision),
        )),
    )
    assert pinned.noted((CONFLICT,)).get(CONFLICT) == FAILED


def test_staged_outcomes_stay_in_the_linked_worktree(tmp_path: Path) -> None:
    repository = init_repository(tmp_path / "checkout")
    revision = outcome_commits.revision(repository, parents=FrozenList())
    path = tmp_path / "other"
    _ = repository.add_worktree("other", str(path))
    other = Repository(path)
    scope = FrozenOrderedDict[str, str](("LIBRARIAN_OUTCOME_SCOPE", "main"))
    outcomes_at(other, environment=scope).put(FrozenOrderedDict((NEW, PASSED)))

    assert staged_tip(other, revision=revision, environment=scope) is not None
    assert staged_tip(repository, revision=revision, environment=scope) is None
    assert (
        outcomes_at(other, environment=scope).noted((NEW,)).get(NEW) == PASSED
    )
    assert (
        outcomes_at(repository, environment=scope).noted((NEW,)).get(NEW)
        is None
    )


def test_published_staging_keeps_unpublished_and_newer_observations(
    tmp_path: Path,
) -> None:
    repository = init_repository(tmp_path)
    revision = outcome_commits.revision(repository, parents=FrozenList())
    scope = FrozenOrderedDict[str, str](("LIBRARIAN_OUTCOME_SCOPE", "main"))
    scoped = outcomes_at(repository, environment=scope)
    scoped.put(FrozenOrderedDict((NEW, PASSED)))
    prior = staged_tip(repository, revision=revision, environment=scope)
    assert prior is not None

    scoped.put(FrozenOrderedDict((CONFLICT, FAILED)))
    current = staged_tip(repository, revision=revision, environment=scope)
    assert current is not None
    assert current != prior
    assert not repository.revparse_single(str(current)).peel(Commit).parents
    assert not clear_published_staging(
        repository,
        revision=revision,
        environment=scope,
        staged=prior,
        keys=(NEW, CONFLICT),
    )
    assert not clear_published_staging(
        repository,
        revision=revision,
        environment=scope,
        staged=current,
        keys=(NEW,),
    )
    assert scoped.noted((NEW, CONFLICT)) == FrozenOrderedDict(
        (NEW, PASSED), (CONFLICT, FAILED)
    )
    assert clear_published_staging(
        repository,
        revision=revision,
        environment=scope,
        staged=current,
        keys=(NEW, CONFLICT),
    )
    assert staged_tip(repository, revision=revision, environment=scope) is None
