from enum import StrEnum, auto
from hashlib import sha1
from typing import NewType, final

from std.record import record

Digest = NewType("Digest", str)


class Mode(StrEnum):
    REGULAR = auto()
    EXECUTABLE = auto()
    SYMLINK = auto()


@final
@record
class FileDigest:
    content: Digest
    mode: Mode


def blob_id(data: bytes) -> Digest:
    header = f"blob {len(data)}\0".encode()
    return Digest(sha1(header + data, usedforsecurity=False).hexdigest())
