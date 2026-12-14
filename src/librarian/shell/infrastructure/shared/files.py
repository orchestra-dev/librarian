from contextlib import contextmanager
from fcntl import LOCK_EX, LOCK_NB, flock
from pathlib import Path
from typing import Final
lazy from collections.abc import Generator, Mapping
lazy from io import BufferedReader
lazy from os import stat_result

CACHE_ENV: Final = "XDG_CACHE_HOME"
HOME_CACHE: Final = ".cache"


def read_optional(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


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


def _free(held: BufferedReader) -> bool:
    try:
        flock(held, LOCK_EX | LOCK_NB)
    except BlockingIOError:
        return False
    return True


@contextmanager
def claimed(lock: Path) -> Generator[bool]:
    try:
        held = lock.open("rb")
    except OSError:
        yield False
        return
    with held:
        yield _free(held)
