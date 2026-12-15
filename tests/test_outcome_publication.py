from dataclasses import replace
from os import environ
from pathlib import Path
from typing import Final
lazy from collections.abc import Mapping

import pytest
from pygit2 import Commit, Repository, init_repository
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core import holds
from librarian.core.keys import Key
from librarian.core.outcomes import Observed, Passed
from librarian.shell.infrastructure.notes import Outcomes
from librarian.shell.infrastructure.outcome_notes.data import RECORDER
from librarian.shell.infrastructure.outcome_notes.plans import (
    OutcomePlan,
    attest_plan,
    plan_json,
)
from librarian.shell.infrastructure.outcome_notes.snapshots import noted
from librarian.shell.infrastructure.outcome_notes.transport import (
    LEGACY_REF,
    MAIN_REF,
)
from librarian.shell.interfaces import cli

LIVE: Final = "1" * 64
REMOVED: Final = "2" * 64
OTHER: Final = "3" * 40
NO_ENVIRONMENT: Final = FrozenOrderedDict[str, str]()


@pytest.fixture
def checkout(tmp_path: Path) -> Repository:
    local = init_repository(tmp_path / "local", initial_head="main")
    _ = local.create_commit(
        "HEAD", RECORDER, RECORDER, "main", local.TreeBuilder().write(), []
    )
    return local


def _plan(repository: Repository) -> OutcomePlan:
    return OutcomePlan(
        commit=str(repository.head.peel(Commit).id),
        keys=FrozenList((LIVE, REMOVED)),
    )


def _publish(
    repository: Repository,
    path: Path,
    *options: str,
    environment: Mapping[str, str] = NO_ENVIRONMENT,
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
    checkout: Repository, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = _plan(checkout)
    attest_plan(checkout, plan)
    manifest = tmp_path / "plan.json"
    _ = manifest.write_text(plan_json(replace(plan, keys=FrozenList((LIVE,)))))
    assert _publish(checkout, manifest) == cli.REFUSED
    assert "run checks outcome-plan" in capsys.readouterr().err
    _ = manifest.write_text(
        plan_json(replace(plan, keys=FrozenList((LIVE, LIVE))))
    )
    assert _publish(checkout, manifest) == cli.REFUSED
    assert "cannot repeat keys" in capsys.readouterr().err


def test_migration_includes_local_legacy_without_publishing_it(
    checkout: Repository, tmp_path: Path
) -> None:
    server = init_repository(
        tmp_path / "remote", bare=True, initial_head="main"
    )
    origin = checkout.remotes.create("origin", server.path)
    origin.push(["refs/heads/main:refs/heads/main"])
    plan = replace(_plan(checkout), keys=FrozenList((LIVE,)))
    attest_plan(checkout, plan)
    manifest = tmp_path / "plan.json"
    _ = manifest.write_text(plan_json(plan))
    observed = Observed(outcome=Passed(), commit=holds.Commit("observed"))
    Outcomes(repository=checkout).put(
        FrozenOrderedDict((Key(key), observed) for key in (LIVE, REMOVED))
    )
    assert (
        _publish(checkout, manifest, "--migrate", "--retire-legacy") == cli.OK
    )
    published = server.lookup_reference(MAIN_REF).peel(Commit)
    retained = noted(
        server, keys=(Key(LIVE), Key(REMOVED)), sources=(published.id,)
    )
    assert retained == FrozenOrderedDict((
        (Key(LIVE), observed),
        (Key(REMOVED), None),
    ))
    assert server.references.get(LEGACY_REF) is None


def test_lifecycle_flags_refuse_incompatible_requests(
    checkout: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = Path("unused.json")
    assert _publish(checkout, plan, "--retire-legacy") == cli.REFUSED
    assert "requires --migrate" in capsys.readouterr().err
    assert _publish(checkout, plan, "--migrate", "--pr", "42") == cli.REFUSED
    assert "requires the main scope" in capsys.readouterr().err
    assert _publish(checkout, plan, "--promote", "42") == cli.REFUSED
    assert "actual merge commit" in capsys.readouterr().err


@pytest.fixture
def pending_pull(
    checkout: Repository, tmp_path: Path
) -> FrozenOrderedDict[str, str]:
    server = init_repository(
        tmp_path / "remote", bare=True, initial_head="main"
    )
    origin = checkout.remotes.create("origin", server.path)
    origin.push(["refs/heads/main:refs/heads/main"])
    url = "https://github.com/example/repo.git"
    checkout.remotes.set_url("origin", url)
    gh = tmp_path / "gh"
    _ = gh.write_text(f"""#!/bin/sh
[ "$#" -eq 6 ] && [ "$1" = api ] && [ "$3" = github.com ] &&
    [ "$4" = --jq ] && [ "$6" = repos/example/repo/pulls/42 ] || exit 2
cat <<EOF
{{"state":"closed","merged":true,"merge_commit_sha":"$MOCK_MERGE_SHA",
"head":{{"ref":"draft","sha":"{OTHER}"}},"base":{{"ref":"main","sha":"{OTHER}"}}}}
EOF
""")
    gh.chmod(0o755)
    return FrozenOrderedDict((
        ("PATH", f"{tmp_path}:{environ['PATH']}"),
        ("GIT_CONFIG_COUNT", "1"),
        ("GIT_CONFIG_KEY_0", f"url.{server.path}.insteadOf"),
        ("GIT_CONFIG_VALUE_0", url),
    ))


def test_github_state_authorizes_only_the_reported_merge_commit(
    checkout: Repository,
    tmp_path: Path,
    pending_pull: Mapping[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = _plan(checkout)
    attest_plan(checkout, plan)
    manifest = tmp_path / "plan.json"
    _ = manifest.write_text(plan_json(plan))
    flags = ("--merge-plan", str(manifest), "--promote")
    environment = FrozenOrderedDict.of(pending_pull)
    matching = environment | FrozenOrderedDict((
        ("MOCK_MERGE_SHA", plan.commit),
    ))
    different = environment | FrozenOrderedDict((("MOCK_MERGE_SHA", OTHER),))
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
