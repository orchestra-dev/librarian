import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Final

import pytest
from pygit2 import Commit, Repository, init_repository
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.holds import Commit as ObservedCommit
from librarian.core.keys import Key
from librarian.core.outcomes import Observed, Passed
from librarian.shell.infrastructure.notes import Outcomes, publication
from librarian.shell.infrastructure.notes.data import RECORDER
from librarian.shell.infrastructure.notes.plans import (
    InvalidPlanError,
    OutcomePlan,
    attest_plan,
    plan_json,
)
from librarian.shell.infrastructure.notes.publication import (
    Publication,
    publish,
)
from librarian.shell.infrastructure.notes.snapshots import noted
from librarian.shell.infrastructure.notes.transport import (
    LEGACY_REF,
    MAIN_REF,
    Promotion,
    SnapshotRemote,
)
from librarian.shell.interfaces import cli

LIVE: Final = "1" * 64
REMOVED: Final = "2" * 64
OTHER: Final = "3" * 40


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


def _publish(repository: Repository, path: Path, *options: str) -> int:
    return cli.main(
        (
            "--repo",
            str(repository.workdir),
            "notes",
            "publish",
            str(path),
            *options,
        ),
        environment={},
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
    observed = Observed(outcome=Passed(), commit=ObservedCommit("observed"))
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
    assert retained == {Key(LIVE): observed, Key(REMOVED): None}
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
def github(
    checkout: Repository, monkeypatch: pytest.MonkeyPatch
) -> dict[str, object]:
    _ = checkout.remotes.create("origin", "https://github.com/example/repo.git")
    executable = "/usr/bin/gh"
    payload: dict[str, object] = {
        "state": "closed",
        "merged": True,
        "merge_commit_sha": str(checkout.head.peel(Commit).id),
        "head": {"ref": "draft", "sha": OTHER},
        "base": {"ref": "main", "sha": OTHER},
    }

    def api(arguments: tuple[str, ...], **_: object) -> SimpleNamespace:
        assert arguments[:4] == (executable, "api", "--hostname", "github.com")
        assert arguments[4] == "--jq"
        ok = arguments[-1] == "repos/example/repo/pulls/42"
        return SimpleNamespace(
            returncode=0 if ok else 1, stdout=json.dumps(payload)
        )

    def find_gh(name: str, *, path: str | None) -> str:
        assert name == "gh"
        assert path == "/usr/bin"
        return executable

    monkeypatch.setattr(publication, "which", find_gh)
    monkeypatch.setattr(publication, "run", api)
    return payload


def test_github_state_authorizes_only_the_reported_merge_commit(
    checkout: Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    github: dict[str, object],
) -> None:
    plan = _plan(checkout)
    attest_plan(checkout, plan)
    manifest = tmp_path / "plan.json"
    _ = manifest.write_text(plan_json(plan))
    remote = SnapshotRemote(
        repository=checkout, remote="origin", environment={"PATH": "/usr/bin"}
    )
    request = Publication(
        path=manifest,
        pr=None,
        promote=42,
        migrate=False,
        retire_legacy=False,
        merge_plan=manifest,
    )

    def publish_if_merged(
        _remote: SnapshotRemote, *, promotion: Promotion, **_: object
    ) -> bool:
        return promotion.merged()

    monkeypatch.setattr(publication, "publish_main", publish_if_merged)
    assert publish(remote, request=request)
    github["merge_commit_sha"] = OTHER
    assert not publish(remote, request=request)
    with pytest.raises(InvalidPlanError, match="could not confirm"):
        _ = publish(remote, request=replace(request, promote=43))
