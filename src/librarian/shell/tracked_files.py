from functools import lru_cache, partial
from os import fsencode, readlink
from pathlib import Path
from stat import S_ISLNK, S_ISREG, S_IXUSR
from typing import Final
lazy from collections.abc import Iterable, Iterator
lazy from os import stat_result

from pygit2 import GitError, hashfile
from std.collections import FrozenOrderedDict
from std.effect import threaded
from std.result import Ok, Result, catching, value
lazy from std.collections import OrderedMapping

from librarian.core.digests import Digest, FileDigest, Mode, blob_id
from librarian.shell.file_reads import lstat_all, read_values
from librarian.shell.runtime import run
lazy from librarian.core.dependencies import Dependency
lazy from librarian.core.tree import RepoPath

NO_BLOBS: Final = FrozenOrderedDict[str, Digest]()
RECENT_FILES: Final = 65536


def file_stamp(found: stat_result) -> str:
    return (
        f"{found.st_mode}:{found.st_mtime_ns}:{found.st_ctime_ns}"
        f":{found.st_size}:{found.st_ino}:{found.st_dev}"
    )


@catching(GitError, OSError)
@lru_cache(maxsize=RECENT_FILES)
def _verified(path: Path, _stamp: str) -> Digest:
    return Digest(str(hashfile(str(path))))


def _matching(
    root: Path,
    *,
    indexed: OrderedMapping[str, Digest],
    stats: OrderedMapping[str, stat_result],
) -> OrderedMapping[str, Digest]:
    return FrozenOrderedDict(
        (name, digest)
        for name, digest in indexed.items()
        if (found := stats.get(name)) is not None
        and _matches(root / name, found, expected=digest)
    )


def _matches(path: Path, found: stat_result, *, expected: Digest) -> bool:
    return (
        S_ISREG(found.st_mode)
        and isinstance(actual := _verified(path, file_stamp(found)), Ok)
        and actual.value == expected
    )


def unchanged(
    root: Path, indexed: OrderedMapping[str, Digest]
) -> FrozenOrderedDict[str, Digest]:
    stats = lstat_all(root, indexed)
    match_files = partial(_matching, root, indexed=indexed, stats=stats)
    return FrozenOrderedDict.of(value(run(threaded(match_files))))


def _mode(mode: int) -> Mode | None:
    if S_ISLNK(mode):
        return Mode.SYMLINK
    if S_ISREG(mode):
        return Mode.EXECUTABLE if mode & S_IXUSR else Mode.REGULAR
    return None


def _link(path: Path) -> Result[Digest, OSError]:
    return catching(OSError)(readlink)(path) >> fsencode >> blob_id


def _file(path: Path) -> Result[Digest, OSError]:
    return catching(OSError)(Path.read_bytes)(path) >> blob_id


def mounted_digests(
    dependency: Dependency,
) -> Iterator[tuple[RepoPath, Digest]]:
    mounts = dependency.mounts()
    digests = read_values(
        Path(dependency.location), mounts.values(), reader=_file
    )
    return (
        (path, content)
        for path, name in mounts.items()
        if (content := digests.get(name)) is not None
    )


def _unindexed(
    root: Path, modes: OrderedMapping[str, Mode]
) -> OrderedMapping[str, Digest]:
    links = (name for name, mode in modes.items() if mode is Mode.SYMLINK)
    files = (name for name, mode in modes.items() if mode is not Mode.SYMLINK)
    return FrozenOrderedDict.of(
        read_values(root, links, reader=_link)
    ) | FrozenOrderedDict.of(read_values(root, files, reader=_file))


def tracked_digests(
    root: Path,
    paths: Iterable[RepoPath],
    *,
    indexed: OrderedMapping[str, Digest] = NO_BLOBS,
) -> FrozenOrderedDict[RepoPath, FileDigest]:
    names = FrozenOrderedDict((str(path), path) for path in paths)
    modes = FrozenOrderedDict(
        (name, mode)
        for name, found in lstat_all(root, names).items()
        if (mode := _mode(found.st_mode)) is not None
    )
    missing = FrozenOrderedDict(
        (name, mode) for name, mode in modes.items() if name not in indexed
    )
    changed = _unindexed(root, missing) if missing else NO_BLOBS
    return FrozenOrderedDict(
        sorted(
            (path, FileDigest(content=content, mode=mode))
            for name, path in names.items()
            if (mode := modes.get(name)) is not None
            and (content := indexed.get(name) or changed.get(name)) is not None
        )
    )
