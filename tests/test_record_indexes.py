from dataclasses import replace
from shutil import copytree
lazy from pathlib import Path

import pytest
from pygit2 import init_repository
from std.collections import FrozenList

from tests.examples import BILLING_FILES, NARROWED_FILES
from tools.recordings import (
    RECORDING,
    REPOS,
    StaleRecordingError,
    recorded,
    recording_files,
    repo_digest,
    sources_of,
)


def test_every_recording_matches_its_repo() -> None:
    for repo in REPOS.iterdir():
        assert recorded(recording_files(repo)).index


def test_a_changed_repo_fails_with_the_rerecord_command(tmp_path: Path) -> None:
    repo = copytree(NARROWED_FILES.repo, tmp_path / "narrowed")
    _ = (repo / "src" / "pkg" / "added.py").write_text("x = 1\n")
    with pytest.raises(
        StaleRecordingError,
        match=r"uv run python -m tools\.record_indexes narrowed",
    ):
        _ = recorded(replace(NARROWED_FILES, repo=repo))


def test_a_renamed_file_changes_the_digest(tmp_path: Path) -> None:
    _ = (tmp_path / "a.py").write_text("x = 1\n")
    before = repo_digest(sources_of(tmp_path))
    _ = (tmp_path / "a.py").rename(tmp_path / "b.py")
    assert repo_digest(sources_of(tmp_path)) != before


def test_files_the_checkout_ignores_leave_the_digest_alone(
    tmp_path: Path,
) -> None:
    _ = init_repository(tmp_path)
    _ = (tmp_path / ".gitignore").write_text("__pycache__/\n.librarian/\n")
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    _ = (repo / "tests" / "test_a.py").write_text("x = 1\n")
    before = repo_digest(sources_of(repo))
    (repo / "tests" / "__pycache__").mkdir()
    _ = (repo / "tests" / "__pycache__" / "test_a.pyc").write_bytes(b"pyc")
    (repo / ".librarian").mkdir()
    _ = (repo / ".librarian" / "graph.db").write_bytes(b"db")
    assert repo_digest(sources_of(repo)) == before


def test_an_untracked_source_file_changes_the_digest(tmp_path: Path) -> None:
    _ = init_repository(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    _ = (repo / "a.py").write_text("x = 1\n")
    before = repo_digest(sources_of(repo))
    _ = (repo / "b.py").write_text("y = 2\n")
    assert repo_digest(sources_of(repo)) != before


def test_a_changed_plan_is_stale_before_the_index_is_read(
    tmp_path: Path,
) -> None:
    path = BILLING_FILES.metadata
    recording = RECORDING.validate_json(path.read_bytes())
    smaller = replace(
        recording, plan=replace(recording.plan, commands=FrozenList())
    )
    _ = (tmp_path / path.name).write_bytes(RECORDING.dump_json(smaller))
    with pytest.raises(StaleRecordingError, match=BILLING_FILES.repo.name):
        _ = recorded(
            replace(
                BILLING_FILES,
                metadata=tmp_path / path.name,
                index=tmp_path / "missing.scip",
            )
        )
