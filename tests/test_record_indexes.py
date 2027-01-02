from shutil import copytree
lazy from pathlib import Path

import pytest
from pygit2 import init_repository
from std.collections import FrozenList
from std.record import amend, to
from std.result import raised

from librarian.core.indexers import IndexPlan
from tests.examples import billing_files, narrowed_files
from tools.recordings import (
    RECORDING,
    Recording,
    RecordingFiles,
    StaleRecordingError,
    recorded,
    recording_files,
    recording_repos,
    repo_digest,
    sources_of,
)


def test_every_recording_matches_its_repo() -> None:
    for repo in recording_repos().iterdir():
        assert recorded(recording_files(repo)).index


def test_a_changed_repo_fails_with_the_rerecord_command(tmp_path: Path) -> None:
    repo = copytree(narrowed_files().repo, tmp_path / "narrowed")
    _ = (repo / "src" / "pkg" / "added.py").write_text("x = 1\n")
    revised_narrowed_files = amend(
        narrowed_files(), to(RecordingFiles, repo=repo)
    )
    with pytest.raises(
        StaleRecordingError,
        match=r"uv run python -m tools\.record_indexes narrowed",
    ):
        _ = recorded(revised_narrowed_files)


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
    path = billing_files().metadata
    contents = path.read_text()
    recording = raised(RECORDING.parse(contents))
    plan = amend(recording.plan, to(IndexPlan, commands=FrozenList()))
    smaller = amend(recording, to(Recording, plan=plan))
    _ = (tmp_path / path.name).write_bytes(
        raised(RECORDING.render(smaller)).encode()
    )
    revised_billing_files = amend(
        billing_files(),
        to(
            RecordingFiles,
            metadata=tmp_path / path.name,
            index=tmp_path / "missing.scip",
        ),
    )
    with pytest.raises(StaleRecordingError, match=billing_files().repo.name):
        _ = recorded(revised_billing_files)
