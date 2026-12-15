from pathlib import Path
from typing import Final

from librarian.core.digests import chunks_digest, content_digest
from librarian.shell.interfaces.digests import file_content_digest

ABC: Final = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_content_digest_preserves_sha256() -> None:
    assert content_digest(b"abc") == ABC


def test_chunks_digest_covers_bytes_in_order() -> None:
    assert chunks_digest(iter((b"a", b"", b"bc"))) == ABC


def test_file_content_digest_covers_file_bytes(tmp_path: Path) -> None:
    path = tmp_path / "fixture"
    _ = path.write_bytes(b"abc")
    assert file_content_digest(path) == ABC
