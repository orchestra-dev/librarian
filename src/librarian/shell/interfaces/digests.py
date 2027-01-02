lazy from pathlib import Path

from std.collections import FrozenList
lazy from std.effect import Effect

from librarian.core.digests import Digest
from librarian.shell.file_reads import DirectoryReads as DirectoryReads
from librarian.shell.file_reads import directory_entries as directory_entries
from librarian.shell.file_reads import in_directory, sha256
lazy from librarian.shell.file_reads import OpenDirectory


def file_content_digest(path: Path) -> Effect[Digest, OSError]:
    return sha256(path) >> Digest


def directory_listing(path: Path) -> Effect[FrozenList[str], OSError]:
    def names(opened: OpenDirectory) -> FrozenList[str]:
        entries = opened.listing()
        return FrozenList.of(sorted(entries))

    return in_directory(path, read=names)
