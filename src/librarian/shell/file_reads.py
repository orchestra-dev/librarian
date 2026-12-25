from functools import partial
from hashlib import file_digest
from pathlib import Path
from stat import S_ISDIR, S_ISLNK, S_ISREG
from typing import Final, Never
lazy from collections.abc import Callable, Iterable, Iterator
lazy from os import stat_result

from std import blocking, effect
from std.collections import FrozenList, FrozenOrderedDict
from std.result import Err, Ok, Result, catching, raised, value
lazy from std.collections import OrderedMapping

from librarian.shell.runtime import run

FILE_BYTES: Final = catching(OSError)(Path.read_bytes)
FILE_LSTAT: Final = catching(OSError)(Path.lstat)
FILE_STAT: Final = catching(OSError)(Path.stat)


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
