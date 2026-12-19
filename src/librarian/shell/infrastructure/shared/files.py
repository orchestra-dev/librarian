from contextlib import contextmanager
from fcntl import LOCK_EX, flock
from functools import partial
from pathlib import Path
from typing import Final
lazy from collections.abc import Callable, Generator, Iterable
lazy from os import stat_result
lazy from typing import BinaryIO

from std.collections import FrozenOrderedDict
from std.effect import effect, threaded
from std.files import read_bytes
from std.result import Ok, Result, catching, value
lazy from std.collections import OrderedMapping

from librarian.shell.runtime import run
lazy from librarian.shell.process_environment import EnvironmentVariables

CACHE_ENV: Final = "XDG_CACHE_HOME"
HOME_CACHE: Final = ".cache"
STATE_DIR: Final = "librarian"


def read_optional(path: Path) -> bytes | None:
    found = run(read_bytes(path))
    return found.value if isinstance(found, Ok) else None


def resolved(path: Path) -> Path:
    return value(run(threaded(path.resolve)))


def common_git_dir(git_dir: Path) -> Path:
    common = read_optional(git_dir / "commondir")
    return resolved(git_dir / common.decode().strip()) if common else git_dir


def stat_optional(path: Path) -> stat_result | None:
    found = run(threaded(path.stat, catching=(OSError,)))
    return found.value if isinstance(found, Ok) else None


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


def read_all(root: Path, paths: Iterable[str]) -> OrderedMapping[str, bytes]:
    read = partial(
        _observed, _paths(root, paths), read=catching(OSError)(Path.read_bytes)
    )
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
    read = partial(
        _observed, _paths(root, paths), read=catching(OSError)(Path.lstat)
    )
    return value(run(threaded(read)))


def cache_home(environment: EnvironmentVariables) -> Path:
    return Path(environment.get(CACHE_ENV) or str(Path.home() / HOME_CACHE))


def ensure_directory(path: Path) -> None:
    value(run(threaded(partial(path.mkdir, exist_ok=True))))


def ensure_parents(path: Path) -> None:
    value(run(threaded(partial(path.mkdir, parents=True, exist_ok=True))))


@effect
async def directories_below(root: Path, target: Path) -> Ok[None]:
    relative = target.relative_to(root)
    for parent in reversed(relative.parents[:-1]):
        _ = await threaded(partial((root / parent).mkdir, exist_ok=True))
    _ = await threaded(partial(target.mkdir, exist_ok=True))
    return Ok(None)


def worktree_state(workdir: Path, *, git_dir: Path, path: Path) -> None:
    value(run(threaded(workdir.stat) >> directories_below(git_dir, path)))


def open_lock(lock: Path) -> BinaryIO:
    return value(run(threaded(partial(lock.open, "ab"))))


@contextmanager
def waiting(lock: Path) -> Generator[None]:
    with open_lock(lock) as held:
        flock(held, LOCK_EX)
        yield
