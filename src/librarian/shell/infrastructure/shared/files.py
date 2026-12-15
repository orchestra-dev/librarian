from contextlib import contextmanager
from fcntl import LOCK_EX, flock
from functools import partial
from pathlib import Path
from typing import Final, Never
lazy from collections.abc import Callable, Generator, Iterable
lazy from os import stat_result
lazy from typing import BinaryIO

from std.collections import FrozenList, FrozenOrderedDict
from std.effect import effect, threaded
from std.files import read_bytes
from std.result import Ok, Result, catching, value
lazy from std.collections import OrderedMapping, OrderedSequence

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


def lstat_optional(path: Path) -> stat_result | None:
    found = run(threaded(path.lstat, catching=(OSError,)))
    return found.value if isinstance(found, Ok) else None


def _observed[T](
    root: Path,
    paths: OrderedSequence[str],
    *,
    read: Callable[[Path], Result[T, OSError]],
) -> OrderedMapping[str, T]:
    return FrozenOrderedDict(
        (path, found.value)
        for path in paths
        if isinstance(found := read(root / path), Ok)
    )


def read_all(root: Path, paths: Iterable[str]) -> OrderedMapping[str, bytes]:
    read = partial(
        _observed,
        root,
        FrozenList(paths),
        read=catching(OSError)(Path.read_bytes),
    )
    return value(run(threaded(read)))


def stat_all(
    root: Path, paths: Iterable[str]
) -> OrderedMapping[str, stat_result]:
    read = partial(
        _observed, root, FrozenList(paths), read=catching(OSError)(Path.stat)
    )
    return value(run(threaded(read)))


def lstat_all(
    root: Path, paths: Iterable[str]
) -> OrderedMapping[str, stat_result]:
    read = partial(
        _observed, root, FrozenList(paths), read=catching(OSError)(Path.lstat)
    )
    return value(run(threaded(read)))


def cache_home(environment: EnvironmentVariables) -> Path:
    return Path(environment.get(CACHE_ENV) or str(Path.home() / HOME_CACHE))


@effect
async def _open_lock(lock: Path) -> Result[BinaryIO, Never]:
    _ = await threaded(partial(lock.parent.mkdir, parents=True, exist_ok=True))
    return await threaded(partial(lock.open, "ab"))


def open_lock(lock: Path) -> BinaryIO:
    return value(run(_open_lock(lock)))


@contextmanager
def waiting(lock: Path) -> Generator[None]:
    with open_lock(lock) as held:
        flock(held, LOCK_EX)
        yield
