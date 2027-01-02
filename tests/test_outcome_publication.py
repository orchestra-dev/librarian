from os import defpath, getenv
from pathlib import Path
from typing import Final

import pytest
from pygit2 import Commit, Repository, Signature, init_repository
from std.collections import FrozenList, FrozenOrderedDict
from std.record import amend, to
lazy from std.collections import OrderedMapping

from librarian.core import holds
from librarian.core.keys import Key
from librarian.core.observations import Synced
from librarian.core.outcomes import Observed, Passed
from librarian.shell.interfaces import cli
from librarian.shell.outcome_plan import (
    OutcomePlan,
    Revision,
    UnitAddress,
    attest_plan,
    plan_json,
)
from librarian.shell.outcome_scope import OUTCOME_SCOPE
from librarian.shell.results import Results, outcomes_at
from tests.support import push_head

LIVE: Final = UnitAddress("1" * 64)
REMOVED: Final = UnitAddress("2" * 64)
OTHER: Final = "3" * 40
NO_ENVIRONMENT: Final = FrozenOrderedDict[str, str]()


@pytest.fixture
def checkout(tmp_path: Path) -> Repository:
    local = init_repository(tmp_path / "local", initial_head="main")
    author = Signature("test", "test@example.com")
    _ = local.create_commit(
        "HEAD", author, author, "main", local.TreeBuilder().write(), []
    )
    return local


def _plan(repository: Repository) -> OutcomePlan:
    return OutcomePlan(
        commit=Revision(str(repository.head.peel(Commit).id)),
        keys=FrozenList(LIVE, REMOVED),
    )


def _publish(
    repository: Repository,
    path: Path,
    *options: str,
    environment: OrderedMapping[str, str] = NO_ENVIRONMENT,
) -> int:
    return cli.main(
        (
            "--repo",
            str(repository.workdir),
            "notes",
            "publish",
            str(path),
            *options,
        ),
        environment=environment,
    )


def test_publication_refuses_an_edited_plan(
    checkout: Repository,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = _plan(checkout)
    attest_plan(checkout, plan)
    manifest = tmp_path / "plan.json"
    revised_plan = amend(plan, to(OutcomePlan, keys=FrozenList(LIVE)))
    revised_json = plan_json(revised_plan)
    _ = manifest.write_text(revised_json)
    assert _publish(checkout, manifest) == cli.REFUSED
    assert "run checks outcome-plan" in capsys.readouterr().err
    duplicate_plan = amend(plan, to(OutcomePlan, keys=FrozenList(LIVE, LIVE)))
    duplicate_json = plan_json(duplicate_plan)
    _ = manifest.write_text(duplicate_json)
    assert _publish(checkout, manifest) == cli.REFUSED
    assert "cannot repeat keys" in capsys.readouterr().err


def test_publication_keeps_only_staged_keys_in_the_attested_plan(
    checkout: Repository,
    tmp_path: Path,
) -> None:
    server = init_repository(
        tmp_path / "remote", bare=True, initial_head="main"
    )
    _ = checkout.remotes.create("origin", server.path)
    push_head(checkout)
    plan = amend(_plan(checkout), to(OutcomePlan, keys=FrozenList(LIVE)))
    attest_plan(checkout, plan)
    manifest = tmp_path / "plan.json"
    _ = manifest.write_text(plan_json(plan))
    observed = Observed(outcome=Passed(), commit=holds.Commit("observed"))
    environment = FrozenOrderedDict[str, str]((OUTCOME_SCOPE, "main"))
    outcomes = outcomes_at(checkout, environment=environment)
    outcomes.put(
        FrozenOrderedDict.of_pairs(
            (Key(key), observed) for key in (LIVE, REMOVED)
        )
    )
    assert _publish(checkout, manifest) == cli.OK
    reader = init_repository(tmp_path / "reader")
    _ = reader.remotes.create("origin", server.path)
    shared = Results(repository=reader, environment=NO_ENVIRONMENT)
    assert isinstance(shared.fetch(), Synced)
    fetched = outcomes_at(reader, environment=NO_ENVIRONMENT)
    retained = fetched.noted((Key(LIVE), Key(REMOVED)))
    assert retained == FrozenOrderedDict(
        (Key(LIVE), observed), (Key(REMOVED), None)
    )
    assert outcomes.noted((Key(REMOVED),)).get(Key(REMOVED)) == observed


def test_lifecycle_flags_refuse_incompatible_requests(
    checkout: Repository,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = Path("unused.json")
    assert _publish(checkout, plan, "--promote", "42") == cli.REFUSED
    assert "actual merge commit" in capsys.readouterr().err


@pytest.fixture
def pending_pull(
    checkout: Repository,
    tmp_path: Path,
) -> FrozenOrderedDict[str, str]:
    server = init_repository(
        tmp_path / "remote", bare=True, initial_head="main"
    )
    _ = checkout.remotes.create("origin", server.path)
    push_head(checkout)
    url = "https://github.com/example/repo.git"
    checkout.remotes.set_url("origin", url)
    gh = tmp_path / "gh"
    _ = gh.write_text("""#!/bin/sh
[ "$#" -eq 6 ] && [ "$1" = api ] && [ "$3" = github.com ] &&
    [ "$4" = --jq ] && [ "$6" = repos/example/repo/pulls/42 ] || exit 2
cat <<EOF
{"state":"merged","base":"main","revision":"$MOCK_MERGE_SHA"}
EOF
""")
    gh.chmod(0o755)
    return FrozenOrderedDict(
        ("PATH", f"{tmp_path}:{getenv('PATH', defpath)}"),
        ("GIT_CONFIG_COUNT", "1"),
        ("GIT_CONFIG_KEY_0", f"url.{server.path}.insteadOf"),
        ("GIT_CONFIG_VALUE_0", url),
    )


def test_github_state_authorizes_only_the_reported_merge_commit(
    checkout: Repository,
    tmp_path: Path,
    pending_pull: OrderedMapping[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = _plan(checkout)
    attest_plan(checkout, plan)
    manifest = tmp_path / "plan.json"
    _ = manifest.write_text(plan_json(plan))
    flags = ("--merge-plan", str(manifest), "--promote")
    environment = FrozenOrderedDict.of(pending_pull)
    matching = environment | FrozenOrderedDict(("MOCK_MERGE_SHA", plan.commit))
    different = environment | FrozenOrderedDict(("MOCK_MERGE_SHA", OTHER))
    assert (
        _publish(checkout, manifest, *flags, "42", environment=matching)
        == cli.OK
    )
    assert (
        _publish(checkout, manifest, *flags, "42", environment=different)
        == cli.REFUSED
    )
    assert "publication refused" in capsys.readouterr().err
    assert (
        _publish(checkout, manifest, *flags, "43", environment=matching)
        == cli.REFUSED
    )
    assert "could not confirm" in capsys.readouterr().err
