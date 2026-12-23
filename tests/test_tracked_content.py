from pathlib import Path

from std.collections import FrozenOrderedDict

from librarian.core.digests import Digest, blob_id
from librarian.shell.tracked_files import unchanged
from tests.support import write_file


def test_an_edit_hidden_by_git_status_cannot_use_the_staged_blob(
    repo: Path,
) -> None:
    path = "rates.json"
    staged = FrozenOrderedDict[str, Digest](((path, blob_id(b"1.25\n")),))
    write_file(repo, path, "1.25\n")
    assert unchanged(repo, staged) == staged
    write_file(repo, path, "1.50\n")
    assert not unchanged(repo, staged)
    write_file(repo, path, "1.25\n")
    assert unchanged(repo, staged) == staged
