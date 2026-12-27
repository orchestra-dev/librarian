from asyncio import Runner
from pathlib import Path, PurePosixPath
lazy from collections.abc import Iterator

import pytest
from std.collections import FrozenList, FrozenOrderedSet

from librarian.core.digests import content_digest
from librarian.shell.interfaces.read_view.filesystem import Filesystem


@pytest.fixture
def files(tmp_path: Path) -> Iterator[Filesystem]:
    (tmp_path / "src").mkdir()
    _ = (tmp_path / "src/input").write_bytes(b"current")
    program = tmp_path / "tool"
    _ = program.write_bytes(b"program")
    with Runner() as runner:
        yield Filesystem(
            FrozenList((tmp_path,)),
            runner=runner,
            programs=FrozenOrderedSet((program,)),
        )


def test_only_consumed_files_can_cover_a_check(
    tmp_path: Path,
    files: Filesystem,
) -> None:
    path = tmp_path / "src/input"
    required = FrozenOrderedSet((path,))
    assert files.getattr("/0/tool").get("st_mode", 0) & 0o111
    assert not files.getattr("/0/src/input").get("st_mode", 0) & 0o222
    assert files.queries(required) is None
    assert files.read("/0/src/input", 3, 0, 0) == b"cur"
    _ = path.write_bytes(b"changed")
    assert files.read("/0/src/input", 4, 3, 0) == b"rent"
    seen = files.queries(required)
    assert seen is not None
    assert seen.files.get(PurePosixPath(path)) == content_digest(b"current")


def test_a_missed_lookup_is_stable_for_the_run(
    tmp_path: Path,
    files: Filesystem,
) -> None:
    with pytest.raises(FileNotFoundError):
        _ = files.getattr("/0/new")
    _ = (tmp_path / "new").write_bytes(b"found")
    with pytest.raises(FileNotFoundError):
        _ = files.getattr("/0/new")
    seen = files.queries(FrozenOrderedSet())
    assert seen is not None
    assert seen.missing == FrozenList((PurePosixPath(tmp_path / "new"),))


@pytest.mark.parametrize(
    "name",
    FrozenList((
        "/0/../outside",
        "/1/input",
        "/0/.git/config",
        "/0/link/input",
    )),
)
def test_unknown_lookups_disqualify_the_whole_run(
    tmp_path: Path,
    files: Filesystem,
    name: str,
) -> None:
    (tmp_path / "link").symlink_to(tmp_path / "src")
    _ = files.getattr("/0/tool")
    with pytest.raises(OSError, match="Errno"):
        _ = files.getattr(name)
    assert files.queries(FrozenOrderedSet()) is None


def test_directory_contents_are_stable_in_one_view(
    tmp_path: Path,
    files: Filesystem,
) -> None:
    _ = files.getattr("/0/src")
    original = files.readdir("/0/src", 0)
    assert "input" in original
    _ = (tmp_path / "src/later").write_bytes(b"new")
    assert files.readdir("/0/src", 0) == original
    seen = files.queries(FrozenOrderedSet())
    assert seen is not None
    folder = PurePosixPath(tmp_path / "src")
    assert seen.directories.get(folder) == content_digest(b'[["input","file"]]')
