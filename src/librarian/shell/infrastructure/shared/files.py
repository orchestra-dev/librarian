import asyncio
import os
from contextlib import AbstractContextManager, ExitStack, contextmanager
from enum import Enum, auto
from fcntl import LOCK_EX, LOCK_NB, LOCK_SH, LOCK_UN, flock
from functools import partial
from os import (
    O_APPEND,
    O_CREAT,
    O_DIRECTORY,
    O_EXCL,
    O_NOFOLLOW,
    O_NONBLOCK,
    O_RDONLY,
    O_WRONLY,
    close,
    listdir,
    unlink,
)
from pathlib import Path
from shutil import rmtree
from time import sleep
from typing import Final, Never, final
lazy from collections.abc import Callable, Generator

from std import blocking, effect
from std.collections import FrozenList
from std.effect import do
from std.files import (
    allocate_directory,
    ensured_directory,
    file_stat,
    read,
    resolved_path,
)
from std.record import stateful
from std.result import Err, Ok, catching, raised, value
lazy from std.collections import OrderedSequence
lazy from std.effect import Effect, Steps

from librarian.shell.runtime import run
lazy from librarian.shell.process_environment import EnvironmentVariables

CACHE_ENV: Final = "XDG_CACHE_HOME"
HOME_CACHE: Final = ".cache"
STATE_DIR: Final = "librarian"
LOCK_POLL_SECONDS: Final = 0.25


def read_optional(path: Path) -> bytes | None:
    found = path >> read(bytes) > run
    return found.value if isinstance(found, Ok) else None


def resolved(path: Path) -> Path:
    return raised(path >> resolved_path > run)


def same_place(first: Path, second: Path) -> bool:
    resolving = effect.collected(
        path >> resolved_path for path in (first, second)
    )
    here, there = raised(resolving > run)
    return here == there


def common_git_dir(git_dir: Path) -> Path:
    common = read_optional(git_dir / "commondir")
    return resolved(git_dir / common.decode().strip()) if common else git_dir


def cache_home(environment: EnvironmentVariables) -> Path:
    return Path(environment.get(CACHE_ENV) or str(Path.home() / HOME_CACHE))


def ensure_directory(path: Path) -> None:
    value(directories_below(path.parent, path) > run)


def ensure_parents(path: Path) -> None:
    raised(path >> ensured_directory > run)


@effect.effect
async def directories_below(root: Path, target: Path) -> Ok[None]:
    relative = target.relative_to(root)
    for parent in reversed(relative.parents[:-1]):
        _ = await blocking.call(partial((root / parent).mkdir, exist_ok=True))
    _ = await blocking.call(partial(target.mkdir, exist_ok=True))
    return Ok(None)


@effect.effect
async def _worktree_state(
    workdir: Path,
    *,
    git_dir: Path,
    path: Path,
) -> Ok[None]:
    _ = raised(await (workdir >> file_stat))
    value(await directories_below(git_dir, path))
    return Ok(None)


@do
def shared_git_dir(git_dir: Path) -> Steps[Path, OSError]:
    reading = (git_dir / "commondir") >> read(bytes)
    common = yield from (reading | Ok(None))
    if not common:
        return git_dir
    found = yield from ((git_dir / common.decode().strip()) >> resolved_path)
    return found


@do
def state_file(
    workdir: Path,
    *,
    git_dir: Path,
    override: str | None,
    name: str,
) -> Steps[Path, OSError]:
    if override:
        path = Path(override)
        _ = yield from (path.parent >> ensured_directory)
        return path
    state = git_dir / STATE_DIR
    _ = yield from _worktree_state(workdir, git_dir=git_dir, path=state)
    return state / name


@do
def tree_state(
    workdir: Path,
    *,
    repository: Path,
    path: Path,
) -> Steps[None, OSError]:
    git_dir = yield from (repository >> resolved_path)
    actual = yield from (path >> resolved_path)
    if actual != path:
        refused = yield from Err(PermissionError(path))
        return refused
    prepared = yield from _worktree_state(workdir, git_dir=git_dir, path=path)
    return prepared


@final
class Removal(Enum):
    REQUIRED = auto()
    BEST_EFFORT = auto()


@effect.effect
async def removed_tree(path: Path, *, mode: Removal) -> Ok[None]:
    _ = await blocking.call(
        partial(rmtree, path, ignore_errors=mode is Removal.BEST_EFFORT)
    )
    return Ok(None)


def remove_tree(path: Path, *, mode: Removal) -> None:
    value(removed_tree(path, mode=mode) > run)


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


@do
def scratch[T, E](
    work: Callable[[Path], Effect[T, E]],
    *,
    prefix: str,
    inside: Path,
) -> Steps[T, E | OSError]:
    folder = yield from allocate_directory(prefix=prefix, inside=inside)
    cleanup = removed_tree(folder, mode=Removal.BEST_EFFORT)
    done = yield from work(folder).ensuring(cleanup)
    return done


@contextmanager
def _descriptor(
    lock: Path,
    *,
    flags: int = O_WRONLY | O_APPEND | O_CREAT,
) -> Generator[int]:
    opening = partial(os.open, lock, flags, 0o666)
    descriptor = value(blocking.call(opening) > run)
    try:
        yield descriptor
    finally:
        value(blocking.call(partial(close, descriptor)) > run)


def _released(descriptor: int, _error: OSError) -> Effect[None]:
    return blocking.call(partial(close, descriptor))


@do
def _claimed(lock: Path, *, mode: int, flags: int) -> Steps[int, OSError]:
    descriptor = yield from blocking.call(partial(os.open, lock, flags, 0o666))
    locking = blocking.call(partial(flock, descriptor, mode), catching=OSError)
    _ = yield from locking.on_failure(partial(_released, descriptor))
    return descriptor


@contextmanager
def _locked(
    lock: Path,
    *,
    mode: int,
    flags: int = O_WRONLY | O_APPEND | O_CREAT,
) -> Generator[int]:
    descriptor = raised(_claimed(lock, mode=mode, flags=flags) > run)
    try:
        yield descriptor
    finally:
        value(blocking.call(partial(close, descriptor)) > run)


@effect.effect
async def _register(
    directory: int,
    *,
    lifetime: ExitStack,
) -> Ok[OrderedSequence[str]]:
    _ = await blocking.call(partial(flock, directory, LOCK_EX))
    try:
        earlier = FrozenList.of(
            int(name) for name in listdir(directory) if name.isdecimal()
        )
        name = str(max(earlier, default=0) + 1)
        ticket = os.open(
            name,
            O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW,
            0o600,
            dir_fd=directory,
        )
        _ = lifetime.callback(close, ticket)
        _ = lifetime.callback(unlink, name, dir_fd=directory)
        _ = await blocking.call(partial(flock, ticket, LOCK_EX | LOCK_NB))
        return Ok(
            FrozenList.of(str(item) for item in sorted(earlier, reverse=True))
        )
    finally:
        _ = await blocking.call(partial(flock, directory, LOCK_UN))


@effect.catching(FileNotFoundError)
async def _discard_abandoned(directory: int, *, name: str) -> None:
    ticket = os.open(name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK, dir_fd=directory)
    try:
        _ = await blocking.call(partial(flock, ticket, LOCK_EX | LOCK_NB))
        unlink(name, dir_fd=directory)
    finally:
        close(ticket)


@effect.catching(BlockingIOError)
async def _acquire(
    descriptor: int,
    *,
    directory: int,
    earlier: OrderedSequence[str],
) -> None:
    for name in earlier:
        _ = await _discard_abandoned(directory, name=name)
    _ = await blocking.call(partial(flock, descriptor, LOCK_EX | LOCK_NB))


@final
@stateful
class _Turn:
    descriptor: int
    attempt: Effect[None, BlockingIOError]


@effect.effect
async def _queued(
    lock: Path,
    *,
    owner: ExitStack,
    waiter: ExitStack,
) -> Ok[_Turn]:
    flags = O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK
    descriptor = os.open(lock, flags, 0o666)
    _ = owner.callback(close, descriptor)
    queue = lock.with_name(f"{lock.name}.queue")
    value(await directories_below(queue.parent, queue))
    directory = os.open(queue, O_RDONLY | O_DIRECTORY | O_NOFOLLOW)
    _ = waiter.callback(close, directory)
    earlier = value(await _register(directory, lifetime=waiter))
    return Ok(
        _Turn(
            descriptor=descriptor,
            attempt=_acquire(descriptor, directory=directory, earlier=earlier),
        )
    )


@effect.catching(OSError)
async def reserve(
    lock: Path,
    *,
    owner: ExitStack,
    blocked: Callable[[], None],
) -> None:
    with ExitStack() as waiter:
        turn = value(await _queued(lock, owner=owner, waiter=waiter))
        match await turn.attempt:
            case Ok():
                return
            case _:
                blocked()
        while True:
            await asyncio.sleep(LOCK_POLL_SECONDS)
            match await turn.attempt:
                case Ok():
                    return
                case _:
                    pass


@contextmanager
def interruptible(
    lock: Path,
    *,
    blocked: Callable[[], None],
    check: Callable[[], None],
    resumed: Callable[[], None] | None = None,
) -> Generator[int]:
    with ExitStack() as owner:
        with ExitStack() as waiter:
            turn = value(_queued(lock, owner=owner, waiter=waiter) > run)
            match turn.attempt > run:
                case Err():
                    blocked()
                    check()
                    while isinstance(turn.attempt > run, Err):
                        sleep(LOCK_POLL_SECONDS)
                        check()
                    if resumed is not None:
                        resumed()
                case _:
                    pass
        check()
        yield turn.descriptor


@final
@stateful
class Waiting:
    blocked: Callable[[], None]
    check: Callable[[], None]


@effect.catching(OSError)
async def _admitted(lock: Path, *, owner: ExitStack, notices: Waiting) -> None:
    with ExitStack() as waiter:
        turn = value(await _queued(lock, owner=owner, waiter=waiter))
        match await turn.attempt:
            case Ok():
                return
            case _:
                notices.blocked()
                notices.check()
        while isinstance(await turn.attempt, Err):
            await asyncio.sleep(LOCK_POLL_SECONDS)
            notices.check()


@do
def _entered[T, E](
    lock: Path,
    work: Effect[T, E],
    *,
    owner: ExitStack,
    notices: Waiting,
) -> Steps[T, E | OSError]:
    yield from _admitted(lock, owner=owner, notices=notices)
    notices.check()
    done = yield from work
    return done


def in_turn[T, E](
    lock: Path,
    work: Effect[T, E],
    *,
    notices: Waiting,
) -> Effect[T, E | OSError]:
    owner = ExitStack()
    entered = _entered(lock, work, owner=owner, notices=notices)
    return entered.ensuring(blocking.call(owner.close))


def waiting(lock: Path) -> AbstractContextManager[int]:
    return _locked(lock, mode=LOCK_EX)


@do
def _after[T, E](descriptor: int, work: Effect[T, E]) -> Steps[T, E]:
    _ = yield from blocking.call(partial(flock, descriptor, LOCK_EX))
    done = yield from work
    return done


@do
def exclusively[T, E](lock: Path, work: Effect[T, E]) -> Steps[T, E]:
    opening = partial(os.open, lock, O_WRONLY | O_APPEND | O_CREAT, 0o666)
    descriptor = yield from blocking.call(opening)
    closing = blocking.call(partial(close, descriptor))
    done = yield from _after(descriptor, work).ensuring(closing)
    return done


def free_claim(lock: Path) -> Effect[int | None, OSError]:
    flags = O_WRONLY | O_APPEND | O_CREAT
    claim = _claimed(lock, mode=LOCK_EX | LOCK_NB, flags=flags)
    return claim.on(BlockingIOError) | Ok(None)


def released(descriptor: int) -> Effect[None]:
    return blocking.call(partial(close, descriptor))


@do
def when_free[T, E](
    lock: Path,
    work: Effect[T, E],
) -> Steps[T | None, E | OSError]:
    descriptor = yield from free_claim(lock)
    if descriptor is None:
        return None
    done = yield from work.ensuring(released(descriptor))
    return done


def _idle(_taken: None) -> bool:
    return False


def _contended(descriptor: int) -> Effect[bool]:
    probing = partial(flock, descriptor, LOCK_SH | LOCK_NB)
    probe = blocking.call(probing, catching=OSError) >> _idle
    return (probe.on(BlockingIOError) | Ok(True)) | Ok(False)


@do
def writer_busy(lock: Path) -> Steps[bool, Never]:
    opening = partial(os.open, lock, O_RDONLY | O_NOFOLLOW)
    descriptor = yield from (
        blocking.call(opening, catching=OSError) | Ok(None)
    )
    if descriptor is None:
        return False
    closing = blocking.call(partial(close, descriptor))
    busy = yield from _contended(descriptor).ensuring(closing)
    return busy


def writer_active(lock: Path) -> bool:
    return value(writer_busy(lock) > run)


@contextmanager
def available(lock: Path) -> Generator[bool]:
    with ExitStack() as stack:
        acquire = _locked(lock, mode=LOCK_EX | LOCK_NB)
        opened = catching(BlockingIOError)(stack.enter_context)(acquire)
        yield isinstance(opened, Ok)
