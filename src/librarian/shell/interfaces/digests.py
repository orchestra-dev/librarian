lazy from pathlib import Path

from std.result import raised

from librarian.core.digests import Digest
from librarian.shell.file_reads import directory_entries as directory_entries
from librarian.shell.file_reads import sha256
from librarian.shell.runtime import run


def file_content_digest(path: Path) -> Digest:
    return Digest(raised(sha256(path) > run))
