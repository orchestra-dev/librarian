from hashlib import file_digest
from pathlib import Path

from librarian.core.digests import Digest


def file_content_digest(path: Path) -> Digest:
    with path.open("rb") as file:
        return Digest(file_digest(file, "sha256").hexdigest())
