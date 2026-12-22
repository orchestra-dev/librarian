from pathlib import Path

from std.files import write
from std.result import raised, value
lazy from pygit2 import Repository

from librarian.shell.infrastructure.notes.data import outcome_oid
from librarian.shell.infrastructure.shared.files import (
    STATE_DIR,
    common_git_dir,
    directories_below,
    read_optional,
)
from librarian.shell.runtime import run


def _receipt(git_dir: Path, revision: str) -> Path:
    return git_dir / STATE_DIR / "outcome-plans-v1" / str(outcome_oid(revision))


def attest(
    repository: Repository,
    *,
    revision: str,
    fingerprint: bytes,
) -> None:
    git_dir = common_git_dir(Path(repository.path))
    path = _receipt(git_dir, revision)
    value(directories_below(git_dir, path.parent) > run)
    raised(fingerprint >> write(bytes, mode="replace") >> path > run)


def attested(
    repository: Repository,
    *,
    revision: str,
    fingerprint: bytes,
) -> bool:
    git_dir = common_git_dir(Path(repository.path))
    return read_optional(_receipt(git_dir, revision)) == fingerprint
