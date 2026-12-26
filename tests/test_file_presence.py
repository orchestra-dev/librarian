from pathlib import Path

from std.collections import FrozenOrderedSet
from std.result import Err
from std.runtime import run

from librarian.shell.file_reads import (
    OpenDirectory,
    directory_entries,
    in_directory,
    paths_absent,
)


def test_a_package_directory_cannot_be_redirected(tmp_path: Path) -> None:
    redirected = tmp_path / "package"
    redirected.symlink_to(tmp_path, target_is_directory=True)
    read = directory_entries(redirected, omit=FrozenOrderedSet())
    assert isinstance(read > run, Err)


def test_a_directory_replaced_during_inspection_cannot_prove_membership(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "packages"
    folder.mkdir()
    (folder / "member.py").touch()

    def inspect(opened: OpenDirectory) -> bool:
        _ = folder.rename(tmp_path / "moved")
        folder.mkdir()
        return opened.present("member.py")

    assert isinstance(in_directory(folder, read=inspect) > run, Err)


def test_an_inaccessible_lookup_is_not_evidence_of_absence(
    tmp_path: Path,
) -> None:
    candidate = "pkg/config.py"
    assert paths_absent(tmp_path, (candidate,))
    pkg = tmp_path / "pkg"
    pkg.symlink_to("pkg")
    assert not paths_absent(tmp_path, (candidate,))
