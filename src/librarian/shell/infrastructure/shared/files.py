import os
from contextlib import AbstractContextManager, ExitStack, contextmanager
from enum import Enum, auto
from fcntl import LOCK_EX, LOCK_NB, flock
from functools import partial
from os import O_APPEND, O_CREAT, O_WRONLY, close
from pathlib import Path
from shutil import rmtree
from typing import Final, final
lazy from collections.abc import Generator
lazy from os import stat_result

from std import blocking
from std.effect import effect
from std.files import (
    allocate_directory,
    ensured_directory,
    file_stat,
    read,
    resolved_path,
)
from std.result import Ok, catching, raised, value

from librarian.shell.runtime import run
lazy from librarian.shell.process_environment import EnvironmentVariables

CACHE_ENV: Final = "XDG_CACHE_HOME"
HOME_CACHE: Final = ".cache"
STATE_DIR: Final = "librarian"


def read_optional(path: Path) -> bytes | None:
    found = path >> read(bytes) > run
    return found.value if isinstance(found, Ok) else None


def resolved(path: Path) -> Path:
    return raised(path >> resolved_path > run)


def common_git_dir(git_dir: Path) -> Path:
    common = read_optional(git_dir / "commondir")
    return resolved(git_dir / common.decode().strip()) if common else git_dir


def stat_optional(path: Path) -> stat_result | None:
    found = path >> file_stat(follow_symlinks=True) > run
    return found.value if isinstance(found, Ok) else None


def cache_home(environment: EnvironmentVariables) -> Path:
    return Path(environment.get(CACHE_ENV) or str(Path.home() / HOME_CACHE))


def ensure_directory(path: Path) -> None:
    value(directories_below(path.parent, path) > run)


def ensure_parents(path: Path) -> None:
    raised(path >> ensured_directory > run)


@effect
async def directories_below(root: Path, target: Path) -> Ok[None]:
    relative = target.relative_to(root)
    for parent in reversed(relative.parents[:-1]):
        _ = await blocking.call(partial((root / parent).mkdir, exist_ok=True))
    _ = await blocking.call(partial(target.mkdir, exist_ok=True))
    return Ok(None)


@effect
async def _worktree_state(
    workdir: Path,
    *,
    git_dir: Path,
    path: Path,
) -> Ok[None]:
    _ = raised(await (workdir >> file_stat(follow_symlinks=True)))
    value(await directories_below(git_dir, path))
    return Ok(None)


def worktree_state(workdir: Path, *, git_dir: Path, path: Path) -> None:
    value(_worktree_state(workdir, git_dir=git_dir, path=path) > run)


@final
class Removal(Enum):
    REQUIRED = auto()
    BEST_EFFORT = auto()


@effect
async def _removed_tree(path: Path, *, mode: Removal) -> Ok[None]:
    _ = await blocking.call(
        partial(rmtree, path, ignore_errors=mode is Removal.BEST_EFFORT)
    )
    return Ok(None)


def remove_tree(path: Path, *, mode: Removal) -> None:
    value(_removed_tree(path, mode=mode) > run)


@contextmanager
def scratch_directory(
    *,
    prefix: str = "librarian-",
    inside: Path | None = None,
) -> Generator[Path]:
    folder = raised(allocate_directory(prefix=prefix, inside=inside) > run)
    try:
        yield folder
    finally:
        remove_tree(folder, mode=Removal.BEST_EFFORT)


@contextmanager
def _locked(lock: Path, *, mode: int) -> Generator[int]:
    opening = partial(os.open, lock, O_WRONLY | O_APPEND | O_CREAT, 0o666)
    descriptor = value(blocking.call(opening) > run)
    try:
        value(blocking.call(partial(flock, descriptor, mode)) > run)
        yield descriptor
    finally:
        value(blocking.call(partial(close, descriptor)) > run)


def waiting(lock: Path) -> AbstractContextManager[int]:
    return _locked(lock, mode=LOCK_EX)


@contextmanager
def available(lock: Path) -> Generator[bool]:
    with ExitStack() as stack:
        acquire = _locked(lock, mode=LOCK_EX | LOCK_NB)
        opened = catching(BlockingIOError)(stack.enter_context)(acquire)
        yield isinstance(opened, Ok)
