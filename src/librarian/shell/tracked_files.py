from functools import lru_cache, partial
from itertools import chain
from os import fsencode, readlink
from pathlib import Path
from stat import S_ISDIR, S_ISLNK, S_ISREG, S_IXUSR
from typing import Final, Never, final
lazy from collections.abc import Iterable, Iterator
lazy from os import stat_result

from pygit2 import GitError, hashfile
from std import blocking
from std.codec import Json, Tags
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.effect import effect
from std.record import record
from std.result import Ok, Result, Steps, catching, do, value
lazy from std.collections import OrderedMapping

from librarian.core.dependencies import Dependency
from librarian.core.digests import (
    Digest,
    FileDigest,
    Mode,
    SourceFile,
    blob_id,
    chunks_digest,
    source_chunks,
)
from librarian.core.index_view import ordered_files
from librarian.core.indexers import IndexPlan
from librarian.core.tree import RepoPath, parse_path
from librarian.shell.file_reads import (
    FILE_BYTES,
    file_stamp,
    lstat_all,
    read_all,
    read_values,
)
from librarian.shell.history_objects import HistoryError
from librarian.shell.runtime import run
lazy from librarian.core.indexers import BuildSources

NO_BLOBS: Final = FrozenOrderedDict[str, Digest]()
RECENT_FILES: Final = 65536


@catching(GitError, OSError)
@lru_cache(maxsize=RECENT_FILES)
def _verified(path: Path, _stamp: str) -> Digest:
    digest = hashfile(str(path))
    return Digest(str(digest))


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
    return S_ISREG(found.st_mode) and _verified(path, file_stamp(found)) == Ok(
        expected
    )


@effect
async def _verified_files(
    root: Path,
    *,
    indexed: OrderedMapping[str, Digest],
    stats: OrderedMapping[str, stat_result],
) -> Result[OrderedMapping[str, Digest], Never]:
    return await blocking.call(
        partial(_matching, root, indexed=indexed, stats=stats)
    )


def unchanged(
    root: Path,
    indexed: OrderedMapping[str, Digest],
) -> FrozenOrderedDict[str, Digest]:
    stats = lstat_all(root, indexed)
    return FrozenOrderedDict.of(
        value(_verified_files(root, indexed=indexed, stats=stats) > run)
    )


def _mode(mode: int) -> Mode | None:
    if S_ISLNK(mode):
        return Mode.SYMLINK
    if S_ISREG(mode):
        return Mode.EXECUTABLE if mode & S_IXUSR else Mode.REGULAR
    return None


@do
def _file(path: Path) -> Steps[Digest, OSError]:
    data = yield from FILE_BYTES(path)
    return blob_id(data)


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


@final
@record
class _Attempt:
    plan: IndexPlan
    dependencies: FrozenList[Dependency]


_ATTEMPT: Final = Json(_Attempt, tags=Tags.OMITTED)


def attempted_inputs(taken: BuildSources, *, plan: IndexPlan) -> Digest | None:
    installed = FrozenList(map(ordered_files, taken.dependencies))
    attempt = _Attempt(plan=plan, dependencies=installed)
    match _ATTEMPT.render(attempt):
        case Ok(encoded):
            pass
        case _:
            return None
    files = taken.sources | taken.settings
    inputs = chain(
        (("attempt", encoded.encode()),),
        ((f"file/{name}", data) for name, data in sorted(files.items())),
        (
            (f"mounted/{path}", digest.encode())
            for dependency in installed
            for path, digest in mounted_digests(dependency)
        ),
    )
    return chunks_digest(
        part for name, data in inputs for part in source_chunks(name, data=data)
    )


def _targets(
    root: Path,
    modes: OrderedMapping[str, Mode],
) -> OrderedMapping[str, bytes]:
    links = (name for name, mode in modes.items() if mode is Mode.SYMLINK)
    targets = read_values(root, links, reader=catching(OSError)(readlink))
    return FrozenOrderedDict(
        (name, fsencode(target)) for name, target in targets.items()
    )


def _regular(modes: OrderedMapping[str, Mode]) -> Iterator[str]:
    return (name for name, mode in modes.items() if mode is not Mode.SYMLINK)


def _unindexed(
    root: Path,
    modes: OrderedMapping[str, Mode],
) -> OrderedMapping[str, Digest]:
    input_read_values = read_values(root, _regular(modes), reader=_file)
    return FrozenOrderedDict(
        (name, blob_id(target))
        for name, target in _targets(root, modes).items()
    ) | FrozenOrderedDict.of(input_read_values)


def _modes(root: Path, names: Iterable[str]) -> OrderedMapping[str, Mode]:
    return FrozenOrderedDict(
        (name, mode)
        for name, found in lstat_all(root, names).items()
        if (mode := _mode(found.st_mode)) is not None
    )


def source_files(root: Path, paths: Iterable[RepoPath]) -> Iterator[SourceFile]:
    names = FrozenOrderedDict((str(path), path) for path in paths)
    if any(parse_path(name) != path for name, path in names.items()):
        raise HistoryError(reason="Invalid source path")
    directories = FrozenOrderedSet(
        "/".join(path.parts[:end])
        for path in names.values()
        for end in range(1, len(path.parts))
    )
    stats = lstat_all(root, directories)
    if len(stats) != len(directories) or not all(
        S_ISDIR(found.st_mode) for found in stats.values()
    ):
        raise HistoryError(reason="Missing or redirected source directory")
    modes = _modes(root, names)
    input_read_all = read_all(root, _regular(modes))
    data = FrozenOrderedDict.of(input_read_all) | FrozenOrderedDict.of(
        _targets(root, modes)
    )
    if len(data) != len(names):
        raise HistoryError(reason="Missing or unreadable source")
    return (
        SourceFile(path=path, mode=mode, data=content)
        for name, path in names.items()
        if (mode := modes.get(name)) is not None
        and (content := data.get(name)) is not None
    )


def tracked_digests(
    root: Path,
    paths: Iterable[RepoPath],
    *,
    indexed: OrderedMapping[str, Digest] = NO_BLOBS,
) -> FrozenOrderedDict[RepoPath, FileDigest]:
    names = FrozenOrderedDict((str(path), path) for path in paths)
    modes = _modes(root, names)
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
