import os
from functools import partial
from hashlib import file_digest
from os import O_DIRECTORY, O_NOFOLLOW, O_RDONLY, close, fstat, listdir, stat
from pathlib import Path
from stat import S_ISDIR, S_ISLNK, S_ISREG
from typing import Final, Never, final
lazy from collections.abc import Callable, Iterable, Iterator
lazy from os import stat_result

from std import blocking, effect
from std.collections import FrozenList, FrozenOrderedDict
from std.files import FileKind
from std.record import stateful
from std.result import Err, Ok, Result, catching, raised, value
lazy from std.collections import OrderedMapping, OrderedSet
lazy from std.effect import Effect

from librarian.shell.runtime import run

FILE_BYTES: Final = catching(OSError)(Path.read_bytes)
FILE_LSTAT: Final = catching(OSError)(Path.lstat)
FILE_STAT: Final = catching(OSError)(Path.stat)
_STAT: Final = catching(FileNotFoundError, NotADirectoryError)(stat)
_LIST: Final = catching(FileNotFoundError, NotADirectoryError)(listdir)


def directory_names(path: Path) -> FrozenList[str]:
    match _LIST(path):
        case Ok(names):
            return FrozenList(sorted(names))
        case _:
            return FrozenList()


@final
@stateful
class OpenDirectory:
    descriptor: int
    listing: Callable[[], Iterable[str]]
    inspect: Callable[[str], stat_result]

    def present(self, name: str) -> bool:
        match found := _STAT(name, dir_fd=self.descriptor):
            case Err():
                return False
            case _:
                if not S_ISREG(found.value.st_mode):
                    raise OSError(name)
                return True

    def kind(self, name: str) -> FileKind:
        mode = self.inspect(name).st_mode
        if S_ISDIR(mode):
            return FileKind.DIRECTORY
        if S_ISREG(mode):
            return FileKind.REGULAR
        return FileKind.OTHER

    def entries(
        self,
        *,
        omit: OrderedSet[str],
    ) -> OrderedMapping[str, FileKind]:
        names = sorted(self.listing())
        return FrozenOrderedDict(
            (name, self.kind(name)) for name in names if name not in omit
        )


@effect.catching(OSError)
async def in_directory[T](
    path: Path,
    *,
    read: Callable[[OpenDirectory], T],
) -> T:
    descriptor = os.open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW)
    try:
        initial = fstat(descriptor)
        opened = OpenDirectory(
            descriptor=descriptor,
            listing=partial(listdir, descriptor),
            inspect=partial(stat, dir_fd=descriptor, follow_symlinks=False),
        )
        capture = partial(read, opened)
        reading: Effect[T, OSError] = blocking.call(capture, catching=OSError)
        result = raised(await reading)
        current = raised(FILE_LSTAT(path))
        if file_stamp(initial) != file_stamp(current):
            raise OSError(path)
        return result
    finally:
        close(descriptor)


def directory_entries(
    path: Path,
    *,
    omit: OrderedSet[str],
) -> Effect[OrderedMapping[str, FileKind], OSError]:
    capture = partial(OpenDirectory.entries, omit=omit)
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
        return FrozenList(glob(pattern))

    return await blocking.call(partial(listing, path.glob))


@effect.effect
async def _observed[T](
    locations: OrderedMapping[str, Path],
    *,
    read: Callable[[Path], Result[T, OSError]],
) -> Result[OrderedMapping[str, T], Never]:
    def batch() -> OrderedMapping[str, T]:
        return FrozenOrderedDict(
            (name, found.value)
            for name, path in locations.items()
            if isinstance(found := read(path), Ok)
        )

    return await blocking.call(batch)


def _paths(root: Path, path_names: Iterable[str]) -> OrderedMapping[str, Path]:
    return FrozenOrderedDict((name, root / name) for name in path_names)


def read_values[T](
    root: Path,
    path_names: Iterable[str],
    *,
    reader: Callable[[Path], Result[T, OSError]],
) -> OrderedMapping[str, T]:
    return value(_observed(_paths(root, path_names), read=reader) > run)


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
    return value(_observed(locations, read=FILE_BYTES) > run)


def stat_paths(
    locations: OrderedMapping[str, Path],
) -> OrderedMapping[str, stat_result]:
    return value(_observed(locations, read=FILE_STAT) > run)


def stat_all(
    root: Path,
    path_names: Iterable[str],
) -> OrderedMapping[str, stat_result]:
    return stat_paths(_paths(root, path_names))


def lstat_all(
    root: Path,
    path_names: Iterable[str],
) -> OrderedMapping[str, stat_result]:
    return read_values(root, path_names, reader=FILE_LSTAT)


def _unreadable(error: OSError) -> Never:
    raise error


@effect.catching(OSError)
async def tree_modes(root: Path) -> FrozenOrderedDict[str, int]:
    walk = root.walk

    def entries() -> Iterator[tuple[str, int]]:
        for folder, directories, names in walk(on_error=_unreadable):
            for name in (*directories, *names):
                path = folder / name
                found = raised(FILE_LSTAT(path))
                if not S_ISDIR(found.st_mode) and (
                    not (S_ISREG(found.st_mode) or S_ISLNK(found.st_mode))
                    or found.st_nlink != 1
                ):
                    raise OSError(path)
                yield path.relative_to(root).as_posix(), found.st_mode

    def inspect() -> FrozenOrderedDict[str, int]:
        return FrozenOrderedDict(entries())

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
