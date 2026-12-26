lazy from pathlib import Path

lazy from std.effect import Effect

from librarian.core.digests import Digest
from librarian.shell.file_reads import DirectoryReads as DirectoryReads
from librarian.shell.file_reads import directory_entries as directory_entries
from librarian.shell.file_reads import sha256


def file_content_digest(path: Path) -> Effect[Digest, OSError]:
    return sha256(path) >> Digest
