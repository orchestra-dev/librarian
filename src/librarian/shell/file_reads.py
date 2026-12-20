from functools import partial
from pathlib import Path
lazy from collections.abc import Callable, Iterable
lazy from os import stat_result

from std.collections import FrozenOrderedDict
from std.effect import threaded
from std.result import Err, Ok, Result, catching, value
lazy from std.collections import OrderedMapping

from librarian.shell.runtime import run


def _observed[T](
    paths: OrderedMapping[str, Path],
    *,
    read: Callable[[Path], Result[T, OSError]],
) -> OrderedMapping[str, T]:
    return FrozenOrderedDict(
        (name, found.value)
        for name, path in paths.items()
        if isinstance(found := read(path), Ok)
    )


def _paths(root: Path, paths: Iterable[str]) -> OrderedMapping[str, Path]:
    return FrozenOrderedDict((name, root / name) for name in paths)


def read_values[T](
    root: Path,
    paths: Iterable[str],
    *,
    reader: Callable[[Path], Result[T, OSError]],
) -> OrderedMapping[str, T]:
    read = partial(_observed, _paths(root, paths), read=reader)
    return value(run(threaded(read)))


def read_all(root: Path, paths: Iterable[str]) -> OrderedMapping[str, bytes]:
    return read_paths(_paths(root, paths))


def read_paths(paths: OrderedMapping[str, Path]) -> OrderedMapping[str, bytes]:
    if not paths:
        return FrozenOrderedDict()
    read = partial(_observed, paths, read=catching(OSError)(Path.read_bytes))
    return value(run(threaded(read)))


def stat_paths(
    paths: OrderedMapping[str, Path],
) -> OrderedMapping[str, stat_result]:
    read = partial(_observed, paths, read=catching(OSError)(Path.stat))
    return value(run(threaded(read)))


def stat_all(
    root: Path, paths: Iterable[str]
) -> OrderedMapping[str, stat_result]:
    return stat_paths(_paths(root, paths))


def lstat_all(
    root: Path, paths: Iterable[str]
) -> OrderedMapping[str, stat_result]:
    return read_values(root, paths, reader=catching(OSError)(Path.lstat))


def _missing(path: Path) -> bool:
    found = catching(OSError)(Path.lstat)(path)
    return isinstance(found, Err) and isinstance(found.error, FileNotFoundError)


def _absent(paths: Iterable[Path]) -> bool:
    return all(map(_missing, paths))


def paths_absent(root: Path, paths: Iterable[str]) -> bool:
    checked = partial(_absent, _paths(root, paths).values())
    return value(run(threaded(checked)))
