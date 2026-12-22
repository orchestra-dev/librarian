from asyncio import to_thread
from pathlib import Path
from typing import Final
lazy from collections.abc import Callable, Iterable
lazy from os import stat_result

from std.collections import FrozenList, FrozenOrderedDict
from std.effect import effect
from std.result import Err, Ok, Result, catching, value
lazy from std.collections import OrderedMapping

from librarian.shell.runtime import run

FILE_BYTES: Final = catching(OSError)(Path.read_bytes)
FILE_LSTAT: Final = catching(OSError)(Path.lstat)
FILE_STAT: Final = catching(OSError)(Path.stat)


@effect
async def glob_paths(path: Path, pattern: str) -> Ok[FrozenList[Path]]:
    def listing(glob: Callable[[str], Iterable[Path]]) -> FrozenList[Path]:
        return FrozenList(glob(pattern))

    return Ok(await to_thread(listing, path.glob))


@effect
async def _observed[T](
    paths: OrderedMapping[str, Path],
    *,
    read: Callable[[Path], Result[T, OSError]],
) -> Ok[OrderedMapping[str, T]]:
    def batch() -> OrderedMapping[str, T]:
        return FrozenOrderedDict(
            (name, found.value)
            for name, path in paths.items()
            if isinstance(found := read(path), Ok)
        )

    return Ok(await to_thread(batch))


def _paths(root: Path, paths: Iterable[str]) -> OrderedMapping[str, Path]:
    return FrozenOrderedDict((name, root / name) for name in paths)


def read_values[T](
    root: Path,
    paths: Iterable[str],
    *,
    reader: Callable[[Path], Result[T, OSError]],
) -> OrderedMapping[str, T]:
    return value(_observed(_paths(root, paths), read=reader) > run)


def read_all(root: Path, paths: Iterable[str]) -> OrderedMapping[str, bytes]:
    return read_paths(_paths(root, paths))


def read_paths(paths: OrderedMapping[str, Path]) -> OrderedMapping[str, bytes]:
    if not paths:
        return FrozenOrderedDict()
    return value(_observed(paths, read=FILE_BYTES) > run)


def stat_paths(
    paths: OrderedMapping[str, Path],
) -> OrderedMapping[str, stat_result]:
    return value(_observed(paths, read=FILE_STAT) > run)


def stat_all(
    root: Path,
    paths: Iterable[str],
) -> OrderedMapping[str, stat_result]:
    return stat_paths(_paths(root, paths))


def lstat_all(
    root: Path,
    paths: Iterable[str],
) -> OrderedMapping[str, stat_result]:
    return read_values(root, paths, reader=FILE_LSTAT)


def _missing(path: Path) -> bool:
    found = FILE_LSTAT(path)
    return isinstance(found, Err) and isinstance(found.error, FileNotFoundError)


@effect
async def _absent(paths: Iterable[Path]) -> Ok[bool]:
    return Ok(await to_thread(all, map(_missing, paths)))


def paths_absent(root: Path, paths: Iterable[str]) -> bool:
    return value(_absent(_paths(root, paths).values()) > run)
