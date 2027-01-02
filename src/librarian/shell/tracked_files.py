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
from std.effect import do, effect
from std.record import record
from std.result import Err, Ok, Result, catching, raised, value
lazy from std.collections import OrderedMapping
lazy from std.effect import Effect, Steps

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
from librarian.core.sync import FileStat
from librarian.core.tree import RepoPath, parse_path
from librarian.shell.file_reads import (
    FILE_BYTES,
    FILE_LSTAT,
    FILE_STAT,
    file_stamp,
    observed,
    observed_below,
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
    return FrozenOrderedDict.of_pairs(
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


@do
def unchanged_files(
    root: Path,
    indexed: OrderedMapping[str, Digest],
) -> Steps[OrderedMapping[str, Digest], Never]:
    stats = yield from observed_below(root, indexed, read=FILE_LSTAT)
    verified = yield from _verified_files(root, indexed=indexed, stats=stats)
    return verified


def unchanged(
    root: Path,
    indexed: OrderedMapping[str, Digest],
) -> FrozenOrderedDict[str, Digest]:
    return FrozenOrderedDict.of(value(unchanged_files(root, indexed) > run))


def _mode(mode: int) -> Mode | None:
    if S_ISLNK(mode):
        return Mode.SYMLINK
    if S_ISREG(mode):
        return Mode.EXECUTABLE if mode & S_IXUSR else Mode.REGULAR
    return None


def _file(path: Path) -> Result[Digest, OSError]:
    match FILE_BYTES(path):
        case Ok(data):
            return Ok(blob_id(data))
        case failure:
            return Err(failure.error)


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


@do
def mounted_digested(
    dependencies: Iterable[Dependency],
) -> Steps[OrderedMapping[RepoPath, Digest], Never]:
    located = FrozenOrderedDict.of_pairs(
        (path, Path(dependency.location) / name)
        for dependency in dependencies
        for path, name in dependency.mounts().items()
    )
    digests = yield from observed(
        FrozenOrderedDict.of_pairs(
            (str(path), file) for path, file in located.items()
        ),
        read=_file,
    )
    return FrozenOrderedDict.of_pairs(
        (path, content)
        for path in located
        if (content := digests.get(str(path))) is not None
    )


@final
@record
class _Attempt:
    plan: IndexPlan
    dependencies: FrozenList[Dependency]


_ATTEMPT: Final = Json(_Attempt, tags=Tags.OMITTED)


def attempted_inputs(taken: BuildSources, *, plan: IndexPlan) -> Digest | None:
    installed = FrozenList.of(map(ordered_files, taken.dependencies))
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


@do
def _targets(
    root: Path,
    modes: OrderedMapping[str, Mode],
) -> Steps[OrderedMapping[str, bytes], Never]:
    links = (name for name, mode in modes.items() if mode is Mode.SYMLINK)
    targets = yield from observed_below(
        root, links, read=catching(OSError)(readlink)
    )
    return FrozenOrderedDict.of_pairs(
        (name, fsencode(target)) for name, target in targets.items()
    )


def _regular(modes: OrderedMapping[str, Mode]) -> Iterator[str]:
    return (name for name, mode in modes.items() if mode is not Mode.SYMLINK)


@do
def _unindexed(
    root: Path,
    modes: OrderedMapping[str, Mode],
) -> Steps[OrderedMapping[str, Digest], Never]:
    if not modes:
        return NO_BLOBS
    regular = yield from observed_below(root, _regular(modes), read=_file)
    targets = yield from _targets(root, modes)
    return FrozenOrderedDict.of_pairs(
        (name, blob_id(target)) for name, target in targets.items()
    ) | FrozenOrderedDict.of(regular)


@do
def _modes(
    root: Path,
    names: Iterable[str],
) -> Steps[OrderedMapping[str, Mode], Never]:
    stats = yield from observed_below(root, names, read=FILE_LSTAT)
    return FrozenOrderedDict.of_pairs(
        (name, mode)
        for name, found in stats.items()
        if (mode := _mode(found.st_mode)) is not None
    )


@do
def _sources(
    root: Path,
    names: OrderedMapping[str, RepoPath],
) -> Steps[FrozenList[SourceFile], HistoryError]:
    directories = FrozenOrderedSet.of(
        "/".join(path.parts[:end])
        for path in names.values()
        for end in range(1, len(path.parts))
    )
    stats = yield from observed_below(root, directories, read=FILE_LSTAT)
    if len(stats) != len(directories) or not all(
        S_ISDIR(found.st_mode) for found in stats.values()
    ):
        redirected = HistoryError(
            reason="Missing or redirected source directory"
        )
        refused = yield from Err(redirected)
        return refused
    modes = yield from _modes(root, names)
    regular = yield from observed_below(root, _regular(modes), read=FILE_BYTES)
    targets = yield from _targets(root, modes)
    data = FrozenOrderedDict.of(regular) | FrozenOrderedDict.of(targets)
    if len(data) != len(names):
        unreadable = HistoryError(reason="Missing or unreadable source")
        refused = yield from Err(unreadable)
        return refused
    return FrozenList.of(
        SourceFile(path=path, mode=mode, data=content)
        for name, path in names.items()
        if (mode := modes.get(name)) is not None
        and (content := data.get(name)) is not None
    )


def source_files(root: Path, paths: Iterable[RepoPath]) -> Iterator[SourceFile]:
    names = FrozenOrderedDict.of_pairs((str(path), path) for path in paths)
    if any(parse_path(name) != path for name, path in names.items()):
        raise HistoryError(reason="Invalid source path")
    return iter(raised(_sources(root, names) > run))


@do
def _tracked(
    root: Path,
    names: OrderedMapping[str, RepoPath],
    *,
    indexed: OrderedMapping[str, Digest],
) -> Steps[FrozenOrderedDict[RepoPath, FileDigest], Never]:
    modes = yield from _modes(root, names)
    missing = FrozenOrderedDict.of_pairs(
        (name, mode) for name, mode in modes.items() if name not in indexed
    )
    changed = yield from _unindexed(root, missing)
    return FrozenOrderedDict.of_pairs(
        sorted(
            (path, FileDigest(content=content, mode=mode))
            for name, path in names.items()
            if (mode := modes.get(name)) is not None
            and (content := indexed.get(name) or changed.get(name)) is not None
        )
    )


def digests_of(
    root: Path,
    paths: Iterable[RepoPath],
    *,
    indexed: OrderedMapping[str, Digest] = NO_BLOBS,
) -> Effect[FrozenOrderedDict[RepoPath, FileDigest]]:
    names = FrozenOrderedDict.of_pairs((str(path), path) for path in paths)
    return _tracked(root, names, indexed=indexed)


def tracked_digests(
    root: Path,
    paths: Iterable[RepoPath],
    *,
    indexed: OrderedMapping[str, Digest] = NO_BLOBS,
) -> FrozenOrderedDict[RepoPath, FileDigest]:
    return value(digests_of(root, paths, indexed=indexed) > run)


def _file_stats(
    found: OrderedMapping[str, stat_result],
) -> OrderedMapping[str, FileStat]:
    return FrozenOrderedDict.of_pairs(
        (path, FileStat(mtime_ns=each.st_mtime_ns, size=each.st_size))
        for path, each in found.items()
    )


def file_stats(
    locations: OrderedMapping[str, Path],
) -> Effect[OrderedMapping[str, FileStat]]:
    return observed(locations, read=FILE_STAT) >> _file_stats


def file_stats_below(
    root: Path,
    path_names: Iterable[str],
) -> Effect[OrderedMapping[str, FileStat]]:
    return observed_below(root, path_names, read=FILE_STAT) >> _file_stats
