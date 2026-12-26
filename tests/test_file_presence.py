from os import utime
from pathlib import Path

from std.collections import FrozenList, FrozenOrderedSet
from std.files import FileKind
from std.result import Err, raised
from std.runtime import run
lazy from std.collections import OrderedSequence

from librarian.shell.file_reads import (
    DirectoryReads,
    OpenDirectory,
    directory_entries,
    file_stamp,
    in_directory,
    paths_absent,
    predates,
)


def _observing(root: Path) -> DirectoryReads:
    marker = root / "command"
    marker.mkdir()
    return DirectoryReads(marker)


def test_one_command_shares_an_older_binary_until_its_version_changes(
    tmp_path: Path,
) -> None:
    program = Path(__file__).parent / "data/cargo-reuse/notes.txt"
    reads = _observing(tmp_path)
    info = program.stat()
    stamp = file_stamp(info)
    first = reads.binary(program, stamp)
    second = reads.binary(program, stamp)
    assert first == second
    if predates(info, marker=(tmp_path / "command").stat()):
        assert first is second
    else:
        assert first is not second
    assert DirectoryReads(tmp_path).binary(program, stamp) is not first


def test_a_new_binary_cannot_keep_a_digest_with_restored_mtime(
    tmp_path: Path,
) -> None:
    reads = _observing(tmp_path)
    later = tmp_path / "later"
    _ = later.write_bytes(b"next")
    created = later.stat()
    version = file_stamp(created)
    initial = reads.binary(later, version)
    assert reads.binary(later, version) is not initial
    _ = later.write_bytes(b"edit")
    utime(later, ns=(created.st_atime_ns, created.st_mtime_ns))
    current = file_stamp(later.stat())
    assert reads.binary(later, current) != initial


def test_a_command_shares_the_listing_only_for_the_same_membership_query(
    tmp_path: Path,
) -> None:
    folder = Path(__file__).parent / "data/cargo-reuse"
    reads = _observing(tmp_path)
    omitted = FrozenOrderedSet[str](("crate",))
    lookup = directory_entries(folder, omit=omitted, reads=reads)
    before = raised(lookup > run)
    assert FrozenList(before) == ("notes.txt",)
    after = raised(lookup > run)
    assert after == before
    if predates(folder.stat(), marker=(tmp_path / "command").stat()):
        assert after is before
    else:
        assert after is not before
    independent = DirectoryReads(tmp_path / "command")
    separate = directory_entries(folder, omit=omitted, reads=independent)
    assert raised(separate > run) is not before
    complete = directory_entries(folder, omit=FrozenOrderedSet(), reads=reads)
    assert raised(complete > run).get("crate") is FileKind.DIRECTORY


def test_a_name_can_change_kind_despite_a_restored_directory_mtime(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "packages"
    folder.mkdir()
    first = folder / "first"
    first.touch()
    reads = _observing(tmp_path)
    lookup = directory_entries(folder, omit=FrozenOrderedSet(), reads=reads)
    assert raised(lookup > run).get("first") is FileKind.REGULAR
    old = folder.stat()
    first.unlink()
    first.mkdir()
    utime(folder, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert raised(lookup > run).get("first") is FileKind.DIRECTORY


def test_a_displaced_directory_cannot_supply_its_replacement(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "pkg"
    folder.mkdir()
    (folder / "old").touch()
    reads = _observing(tmp_path)
    lookup = directory_entries(folder, omit=FrozenOrderedSet(), reads=reads)
    assert FrozenList(raised(lookup > run)) == ("old",)
    prior = folder.rename(tmp_path / "prior")
    assert isinstance(lookup > run, Err)
    folder.symlink_to(prior, target_is_directory=True)
    assert isinstance(lookup > run, Err)
    folder.unlink()
    folder.mkdir()
    (folder / "new").touch()
    assert FrozenList(raised(lookup > run)) == ("new",)


def test_a_directory_newer_than_the_command_cannot_keep_a_listing(
    tmp_path: Path,
) -> None:
    reads = _observing(tmp_path)
    folder = tmp_path / "later"
    folder.mkdir()
    (folder / "added").touch()
    lookup = directory_entries(folder, omit=FrozenOrderedSet(), reads=reads)
    before = raised(lookup > run)
    after = raised(lookup > run)
    assert after == before
    assert after is not before


def test_a_listing_requires_a_provably_earlier_directory(
    tmp_path: Path,
) -> None:
    for marker in (tmp_path, tmp_path / "missing"):
        entries = directory_entries(
            tmp_path, omit=FrozenOrderedSet(), reads=DirectoryReads(marker)
        )
        assert raised(entries > run) is not raised(entries > run)


def test_a_selection_follows_links_and_external_files_on_every_read(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "site"
    folder.mkdir()
    (folder / "one.py").touch()
    target = tmp_path / "target"
    (folder / "link.py").symlink_to(target)
    external = tmp_path / "script"
    names = FrozenList[str]((
        "one.py",
        "link.py",
        "../script",
        external.as_posix(),
        "one.py",
    ))

    def selected(opened: OpenDirectory) -> OrderedSequence[str]:
        return opened.files(names)

    lookup = in_directory(folder, read=selected, reads=_observing(tmp_path))
    ordinary = FrozenList(("one.py", "one.py"))
    assert raised(lookup > run) == ordinary
    target.touch()
    external.touch()
    assert raised(lookup > run) == names
    target.unlink()
    external.unlink()
    assert raised(lookup > run) == ordinary
    target.mkdir()
    assert isinstance(lookup > run, Err)


def test_a_linked_ancestor_cannot_prove_nested_membership(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "site"
    folder.mkdir()
    package = tmp_path / "package"
    nested = package / "nested"
    nested.mkdir(parents=True)
    (folder / "alias").symlink_to(package, target_is_directory=True)
    names = FrozenList[str](("alias/nested/a.py",))

    def selected(opened: OpenDirectory) -> OrderedSequence[str]:
        return opened.files(names)

    lookup = in_directory(folder, read=selected, reads=_observing(tmp_path))
    assert not raised(lookup > run)
    file = nested / "a.py"
    file.touch()
    assert raised(lookup > run) == names
    file.unlink()
    assert not raised(lookup > run)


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
