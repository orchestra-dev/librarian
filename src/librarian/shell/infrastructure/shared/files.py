from asyncio import to_thread
from contextlib import contextmanager
from enum import Enum, auto
from fcntl import LOCK_EX, LOCK_NB, flock
from pathlib import Path
from shutil import rmtree
from typing import Final, final
lazy from collections.abc import Generator
lazy from os import stat_result
lazy from typing import BinaryIO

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
    found = run(path >> read(bytes))
    return found.value if isinstance(found, Ok) else None


def resolved(path: Path) -> Path:
    return raised(run(path >> resolved_path))


def common_git_dir(git_dir: Path) -> Path:
    common = read_optional(git_dir / "commondir")
    return resolved(git_dir / common.decode().strip()) if common else git_dir


def stat_optional(path: Path) -> stat_result | None:
    found = run(path >> file_stat(follow_symlinks=True))
    return found.value if isinstance(found, Ok) else None


def cache_home(environment: EnvironmentVariables) -> Path:
    return Path(environment.get(CACHE_ENV) or str(Path.home() / HOME_CACHE))


def ensure_directory(path: Path) -> None:
    value(run(directories_below(path.parent, path)))


def ensure_parents(path: Path) -> None:
    raised(run(path >> ensured_directory))


@effect
async def directories_below(root: Path, target: Path) -> Ok[None]:
    relative = target.relative_to(root)
    for parent in reversed(relative.parents[:-1]):
        await to_thread((root / parent).mkdir, exist_ok=True)
    await to_thread(target.mkdir, exist_ok=True)
    return Ok(None)


@effect
async def _worktree_state(
    workdir: Path, *, git_dir: Path, path: Path
) -> Ok[None]:
    _ = raised(await (workdir >> file_stat(follow_symlinks=True)))
    value(await directories_below(git_dir, path))
    return Ok(None)


def worktree_state(workdir: Path, *, git_dir: Path, path: Path) -> None:
    value(run(_worktree_state(workdir, git_dir=git_dir, path=path)))


@final
class Removal(Enum):
    REQUIRED = auto()
    BEST_EFFORT = auto()


@effect
async def _removed_tree(path: Path, *, mode: Removal) -> Ok[None]:
    await to_thread(rmtree, path, ignore_errors=mode is Removal.BEST_EFFORT)
    return Ok(None)


def remove_tree(path: Path, *, mode: Removal) -> None:
    value(run(_removed_tree(path, mode=mode)))


@contextmanager
def scratch_directory(
    *, prefix: str = "librarian-", inside: Path | None = None
) -> Generator[Path]:
    folder = raised(run(allocate_directory(prefix=prefix, inside=inside)))
    try:
        yield folder
    finally:
        remove_tree(folder, mode=Removal.BEST_EFFORT)


@effect
async def _opened_lock(lock: Path) -> Ok[BinaryIO]:
    return Ok(await to_thread(lock.open, "ab"))


def open_lock(lock: Path) -> BinaryIO:
    return value(run(_opened_lock(lock)))


@contextmanager
def waiting(lock: Path) -> Generator[None]:
    with open_lock(lock) as held:
        flock(held, LOCK_EX)
        yield


@contextmanager
def available(lock: Path) -> Generator[bool]:
    with open_lock(lock) as held:
        yield isinstance(_try_lock(held), Ok)


@catching(BlockingIOError)
def _try_lock(held: BinaryIO) -> None:
    flock(held, LOCK_EX | LOCK_NB)
