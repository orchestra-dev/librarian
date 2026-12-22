from asyncio import to_thread
from hashlib import file_digest
from pathlib import Path

from std.effect import catching
from std.result import raised

from librarian.core.digests import Digest
from librarian.shell.runtime import run


def file_content_digest(path: Path) -> Digest:
    return raised(_file_content_digest(path) > run)


@catching(OSError)
async def _file_content_digest(path: Path) -> Digest:
    with path.open("rb") as file:
        hashed = await to_thread(file_digest, file, "sha256")
        return Digest(hashed.hexdigest())
