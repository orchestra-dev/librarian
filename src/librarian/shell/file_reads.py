import os
from contextlib import ExitStack
from errno import EIO
from functools import lru_cache, partial
from hashlib import file_digest
from itertools import accumulate
from os import (
    O_DIRECTORY,
    O_NOFOLLOW,
    O_NONBLOCK,
    O_RDONLY,
    close,
    fdopen,
    fstat,
    listdir,
    stat,
)
from os.path import normpath
from pathlib import Path
from posixpath import dirname, join
from stat import S_ISDIR, S_ISLNK, S_ISREG
from sys import platform
from typing import Final, Never, final
lazy from collections.abc import Callable, Iterable, Iterator
lazy from os import O_PATH, stat_result

from std import blocking, effect
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.files import FileKind, resolved_path
from std.record import stateful
from std.result import Err, Ok, Result, catching, raised, value
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet
lazy from std.effect import Effect

from librarian.shell.runtime import run

FILE_BYTES: Final = catching(OSError)(Path.read_bytes)
FILE_LSTAT: Final = catching(OSError)(Path.lstat)
FILE_STAT: Final = catching(OSError)(Path.stat)
_STAT: Final = catching(FileNotFoundError, NotADirectoryError)(stat)
_LIST: Final = catching(FileNotFoundError, NotADirectoryError)(listdir)


def predates(found: stat_result, *, marker: stat_result | None) -> bool:
    return (
        platform == "linux"
        and marker is not None
        and found.st_dev == marker.st_dev
        and found.st_ino != 0
        and 0 < found.st_ctime_ns < marker.st_ctime_ns
    )


def missing(path: Path) -> bool:
    return isinstance(FILE_LSTAT(path), Err)


def normal(target: str) -> Path:
    located = absolute(Path(target))
    return Path(normpath(located))


def directory_names(path: Path) -> FrozenList[str]:
    match _LIST(path):
        case Ok(names):
            return FrozenList.of(sorted(names))
        case _:
            return FrozenList()


@final
@stateful
class OpenDirectory:
    path: Path
    descriptor: int
    listing: Callable[[], Iterable[str]]
    inspect: Callable[[str], stat_result]
    reads: DirectoryReads | None

    def present(self, name: str) -> bool:
        match found := _STAT(name, dir_fd=self.descriptor):
            case Err():
                return False
            case _:
                if not S_ISREG(found.value.st_mode):
                    raise OSError(name)
                return True

    def member(self, name: str) -> FileKind | None:
        if _external(name):
            return FileKind.OTHER
        match found := _STAT(
            name, dir_fd=self.descriptor, follow_symlinks=False
        ):
            case Err():
                return None
            case _:
                return _kind(found.value.st_mode)

    def files[T: str](self, names: OrderedSequence[T]) -> OrderedSequence[T]:
        if self.reads is None:
            return FrozenList.of(name for name in names if self.present(name))
        return self.reads.files(self, names=names)

    def kind(self, name: str) -> FileKind:
        return _kind(self.inspect(name).st_mode)

    def entries(
        self,
        *,
        omit: OrderedSet[str],
    ) -> OrderedMapping[str, FileKind]:
        names = sorted(self.listing())
        return FrozenOrderedDict.of_pairs(
            (name, self.kind(name)) for name in names if name not in omit
        )


def _kind(mode: int) -> FileKind:
    if S_ISDIR(mode):
        return FileKind.DIRECTORY
    if S_ISREG(mode):
        return FileKind.REGULAR
    return FileKind.OTHER


def _external(name: str) -> bool:
    return name.startswith("/") or ".." in name.split("/")


def _parents(names: OrderedSequence[str]) -> OrderedSet[str]:
    folders = FrozenOrderedSet.of(
        dirname(name) for name in names if not _external(name)
    )
    return FrozenOrderedSet(
        ".",
        *(
            parent
            for folder in folders
            if folder
            for parent in accumulate(folder.split("/"), join)
        ),
    )


@final
@stateful
class _Listing[T]:
    versions: FrozenList[str]
    result: T


@final
class _Query[T]:
    def __init__(
        self,
        path: Path,
        *,
        parents: OrderedSet[str],
        capture: Callable[[OpenDirectory], T],
    ) -> None:
        self.path = path
        self.parents = parents
        self.capture = capture
        self.previous: _Listing[T] | None = None

    @catching(OSError)
    def versions(
        self,
        opened: OpenDirectory,
        *,
        marker: stat_result,
    ) -> FrozenList[str] | None:
        versions = FrozenList.of(
            file_stamp(found)
            for parent in self.parents
            if S_ISDIR((found := opened.inspect(parent)).st_mode)
            and predates(found, marker=marker)
        )
        return versions if len(versions) == len(self.parents) else None

    def read(self, opened: OpenDirectory, *, marker: stat_result | None) -> T:
        if marker is None:
            return self.capture(opened)
        before = self.versions(opened, marker=marker)
        match before:
            case Ok(versions) if versions is not None:
                pass
            case _:
                self.previous = None
                return self.capture(opened)
        known = self.previous
        if known is not None and versions == known.versions:
            return known.result
        self.previous = None
        observed = self.capture(opened)
        if self.versions(opened, marker=marker) != before:
            raise OSError(self.path)
        self.previous = _Listing(versions=versions, result=observed)
        return observed


def _listing(
    path: Path,
    omit: OrderedSet[str],
) -> _Query[OrderedMapping[str, FileKind]]:
    return _Query(
        path,
        parents=FrozenOrderedSet("."),
        capture=partial(OpenDirectory.entries, omit=omit),
    )


def _selection(
    path: Path,
    names: OrderedSequence[str],
) -> _Query[OrderedMapping[str, FileKind | None]]:
    def exceptions(
        opened: OpenDirectory,
    ) -> OrderedMapping[str, FileKind | None]:
        return FrozenOrderedDict.of_pairs(
            (name, kind)
            for name in names
            if (kind := opened.member(name)) is not FileKind.REGULAR
        )

    return _Query(path, parents=_parents(names), capture=exceptions)


def _unchanged_material(material: str, *, source: Path, stamp: str) -> bytes:
    after = raised(FILE_LSTAT(source))
    if not S_ISREG(after.st_mode) or file_stamp(after) != stamp:
        raise OSError(source)
    return material.encode()


def binary_digest(source: Path, stamp: str) -> bytes:
    material = raised(sha256(source) > run)
    return _unchanged_material(material, source=source, stamp=stamp)


def own_binary_digest(source: Path, stamp: str) -> bytes:
    material = raised(_own_sha256(source) > run)
    return _unchanged_material(material, source=source, stamp=stamp)


@final
class DirectoryReads:
    def __init__(self, marker: Path) -> None:
        self._listings = lru_cache(maxsize=512)(_listing)
        self._selections = lru_cache(maxsize=512)(_selection)
        self._binaries = lru_cache(maxsize=512)(binary_digest)
        found = FILE_LSTAT(marker)
        self._marker = (
            found.value
            if isinstance(found, Ok) and S_ISDIR(found.value.st_mode)
            else None
        )

    def binary(self, source: Path, stamp: str) -> bytes:
        current = raised(FILE_LSTAT(source))
        if not S_ISREG(current.st_mode) or file_stamp(current) != stamp:
            raise OSError(source)
        if predates(current, marker=self._marker):
            return self._binaries(source, stamp)
        return binary_digest(source, stamp)

    def entries(
        self,
        opened: OpenDirectory,
        *,
        omit: OrderedSet[str],
    ) -> OrderedMapping[str, FileKind]:
        query = self._listings(opened.path, FrozenOrderedSet.of(omit))
        return query.read(opened, marker=self._marker)

    def files[T: str](
        self,
        opened: OpenDirectory,
        *,
        names: OrderedSequence[T],
    ) -> OrderedSequence[T]:
        query = self._selections(opened.path, FrozenList.of(names))
        exceptions = query.read(opened, marker=self._marker)
        missing = FrozenOrderedSet.of(
            name
            for name, kind in exceptions.items()
            if kind is None or not opened.present(name)
        )
        if not missing:
            return names
        return FrozenList.of(name for name in names if name not in missing)


def _directory(
    path: Path,
    *,
    descriptor: int,
    reads: DirectoryReads | None = None,
) -> OpenDirectory:
    return OpenDirectory(
        path=path,
        descriptor=descriptor,
        listing=partial(listdir, descriptor),
        inspect=partial(stat, dir_fd=descriptor, follow_symlinks=False),
        reads=reads,
    )


_VIEW_FLAGS: Final = O_RDONLY | O_NOFOLLOW | O_NONBLOCK


async def _opened(path: Path, stack: ExitStack, *, flags: int) -> int:
    if path.parent == path:
        descriptor = os.open(path, O_PATH | O_DIRECTORY | O_NOFOLLOW)
    else:
        parent = await _opened(
            path.parent, stack, flags=O_PATH | O_DIRECTORY | O_NOFOLLOW
        )
        descriptor = os.open(path.name, flags, dir_fd=parent)
    _ = stack.callback(close, descriptor)
    return descriptor


@effect.catching(OSError, ValueError)
async def view_contents(path: Path) -> bytes | None:
    with ExitStack() as stack:
        descriptor = await _opened(path, stack, flags=_VIEW_FLAGS)
        found = fstat(descriptor)
        if S_ISDIR(found.st_mode):
            return None
        if not S_ISREG(found.st_mode):
            raise OSError(EIO, str(path))
        with fdopen(descriptor, "rb", closefd=False) as stream:
            return stream.read()


@effect.catching(OSError, ValueError)
async def view_entries(path: Path) -> OrderedMapping[str, FileKind]:
    with ExitStack() as stack:
        descriptor = await _opened(path, stack, flags=_VIEW_FLAGS | O_DIRECTORY)
        directory = _directory(path, descriptor=descriptor)
        return directory.entries(omit=FrozenOrderedSet())


@effect.catching(OSError)
async def in_directory[T, E = Never](
    path: Path,
    *,
    read: Callable[[OpenDirectory], Result[T, E] | T],
    reads: DirectoryReads | None = None,
) -> Result[T, E | OSError]:
    descriptor = os.open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW)
    try:
        initial = fstat(descriptor)
        opened = _directory(path, descriptor=descriptor, reads=reads)
        capture = partial(read, opened)
        reading: Effect[T, E | OSError] = blocking.call(
            capture, catching=OSError
        )
        match await reading:
            case Ok() as found:
                current = raised(FILE_LSTAT(path))
                if file_stamp(initial) != file_stamp(current):
                    raise OSError(path)
                return found
            case failed:
                return failed
    finally:
        close(descriptor)


def directory_entries(
    path: Path,
    *,
    omit: OrderedSet[str],
    reads: DirectoryReads | None = None,
) -> Effect[OrderedMapping[str, FileKind], OSError]:
    entries = reads.entries if reads is not None else OpenDirectory.entries
    capture = partial(entries, omit=omit)
    return in_directory(path, read=capture)


def file_stamp(found: stat_result) -> str:
    return (
        f"{found.st_mode}:{found.st_mtime_ns}:{found.st_ctime_ns}"
        f":{found.st_size}:{found.st_ino}:{found.st_dev}"
    )


@effect.effect
async def glob_paths(
    path: Path,
    pattern: str,
) -> Result[FrozenList[Path], Never]:
    def listing(glob: Callable[[str], Iterable[Path]]) -> FrozenList[Path]:
        return FrozenList.of(glob(pattern))

    return await blocking.call(partial(listing, path.glob))


@effect.effect
async def observed[T](
    locations: OrderedMapping[str, Path],
    *,
    read: Callable[[Path], Result[T, OSError]],
) -> Result[OrderedMapping[str, T], Never]:
    def batch() -> OrderedMapping[str, T]:
        return FrozenOrderedDict.of_pairs(
            (name, found.value)
            for name, path in locations.items()
            if isinstance(found := read(path), Ok)
        )

    return await blocking.call(batch)


def _paths(root: Path, path_names: Iterable[str]) -> OrderedMapping[str, Path]:
    return FrozenOrderedDict.of_pairs(
        (name, root / name) for name in path_names
    )


def observed_below[T](
    root: Path,
    path_names: Iterable[str],
    *,
    read: Callable[[Path], Result[T, OSError]],
) -> Effect[OrderedMapping[str, T]]:
    return observed(_paths(root, path_names), read=read)


def read_values[T](
    root: Path,
    path_names: Iterable[str],
    *,
    reader: Callable[[Path], Result[T, OSError]],
) -> OrderedMapping[str, T]:
    return value(observed(_paths(root, path_names), read=reader) > run)


def read_all(
    root: Path,
    path_names: Iterable[str],
) -> OrderedMapping[str, bytes]:
    return read_paths(_paths(root, path_names))


def read_paths(
    locations: OrderedMapping[str, Path],
) -> OrderedMapping[str, bytes]:
    if not locations:
        return FrozenOrderedDict()
    return value(observed(locations, read=FILE_BYTES) > run)


def stat_paths(
    locations: OrderedMapping[str, Path],
) -> OrderedMapping[str, stat_result]:
    return value(observed(locations, read=FILE_STAT) > run)


def stat_all(
    root: Path,
    path_names: Iterable[str],
) -> OrderedMapping[str, stat_result]:
    return stat_paths(_paths(root, path_names))


def _unreadable(error: OSError) -> Never:
    raise error


def _entry_mode(path: Path) -> int:
    found = raised(FILE_LSTAT(path))
    if not S_ISDIR(found.st_mode) and (
        not (S_ISREG(found.st_mode) or S_ISLNK(found.st_mode))
        or found.st_nlink != 1
    ):
        raise OSError(path)
    return found.st_mode


def _generated_directory(
    folder: Path,
    *,
    directories: Iterable[str],
    generated: Path | None,
) -> str | None:
    if (
        generated is None
        or generated.parent != folder
        or generated.name not in directories
    ):
        return None
    if not S_ISDIR(_entry_mode(generated)):
        raise OSError(generated)
    return generated.name


@effect.catching(OSError)
async def tree_modes(
    root: Path,
    *,
    generated: Path | None = None,
) -> FrozenOrderedDict[str, int]:
    walk = root.walk

    def entries() -> Iterator[tuple[str, int]]:
        for folder, directories, names in walk(on_error=_unreadable):
            output = _generated_directory(
                folder, directories=directories, generated=generated
            )
            if output is not None:
                directories.remove(output)
            for name in (*directories, *names):
                path = folder / name
                yield path.relative_to(root).as_posix(), _entry_mode(path)

    def inspect() -> FrozenOrderedDict[str, int]:
        return FrozenOrderedDict.of_pairs(entries())

    return value(await blocking.call(inspect))


def _missing(path: Path) -> bool:
    found = FILE_LSTAT(path)
    return isinstance(found, Err) and isinstance(found.error, FileNotFoundError)


@effect.effect
async def _absent(paths: Iterable[Path]) -> Result[bool, Never]:
    missing = map(_missing, paths)
    return await blocking.call(partial(all, missing))


def paths_absent(root: Path, path_names: Iterable[str]) -> bool:
    return value(_absent(_paths(root, path_names).values()) > run)


def absolute(path: Path) -> Path:
    return path.absolute()


def current_directory() -> Path:
    return Path.cwd()


@effect.catching(OSError)
async def sha256(path: Path) -> str:
    with path.open("rb") as file:
        digest = partial(file_digest, file, "sha256")
        hashed = value(await blocking.call(digest))
        return hashed.hexdigest()


@effect.catching(OSError)
async def _own_sha256(path: Path) -> str:
    actual = raised(await (path >> resolved_path))
    if actual != path:
        raise OSError(path)
    return raised(await sha256(path))
