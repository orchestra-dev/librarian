from pathlib import Path
from typing import final

from pygit2 import GitError, Repository, discover_repository
from std.record import record
from std.result import catching, raised

from librarian.core.digests import content_digest
from librarian.shell.file_reads import FILE_STAT
from librarian.shell.infrastructure.shared.files import resolved
lazy from librarian.core.verification import LocalCheck


@final
@record
class CheckoutProof:
    path: Path
    identity: str


@catching(OSError, GitError, ValueError)
def checkout_proof(
    root: Path,
    *,
    check: LocalCheck,
    category: str,
) -> CheckoutProof | None:
    discovered = discover_repository(str(root))
    if discovered is None:
        return None
    repository = Repository(discovered)
    if repository.is_bare:
        return None
    part = resolved(root)
    workdir = Path(repository.workdir)
    checkout = resolved(workdir)
    if not part.is_relative_to(checkout):
        return None
    private = resolved(Path(repository.path))
    info = raised(FILE_STAT(private))
    key = content_digest(repr((root, check)).encode())
    return CheckoutProof(
        path=private / "librarian" / category / f"{key}.json",
        identity=repr((part, private, info.st_dev, info.st_ino, check)),
    )
