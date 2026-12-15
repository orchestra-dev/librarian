from contextlib import contextmanager
from fcntl import LOCK_EX, flock
from pathlib import Path
from typing import Final
lazy from collections.abc import Generator, Mapping
lazy from os import stat_result

CACHE_ENV: Final = "XDG_CACHE_HOME"
HOME_CACHE: Final = ".cache"
STATE_DIR: Final = "librarian"


def read_optional(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def common_git_dir(git_dir: Path) -> Path:
    common = read_optional(git_dir / "commondir")
    return (git_dir / common.decode().strip()).resolve() if common else git_dir


def stat_optional(path: Path) -> stat_result | None:
    try:
        return path.stat()
    except OSError:
        return None


def lstat_optional(path: Path) -> stat_result | None:
    try:
        return path.lstat()
    except OSError:
        return None


def cache_home(environment: Mapping[str, str]) -> Path:
    return Path(environment.get(CACHE_ENV) or str(Path.home() / HOME_CACHE))


@contextmanager
def waiting(lock: Path) -> Generator[None]:
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("ab") as held:
        flock(held, LOCK_EX)
        yield
