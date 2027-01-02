from contextlib import ExitStack, contextmanager
from functools import partial
from itertools import islice
from os import _exit, fork, process_cpu_count, waitpid, waitstatus_to_exitcode
from sys import exception
from tempfile import TemporaryFile
from time import sleep
from traceback import format_exception, print_exception
from typing import IO, Final, Never
lazy from collections.abc import Callable, Generator
lazy from pathlib import Path
lazy from types import TracebackType

from std import blocking
from std.record import field, stateful
from std.result import raised

from librarian.shell.infrastructure.shared.files import (
    available,
    ensure_parents,
)
from librarian.shell.runtime import run

type Write = Callable[[str], object]
UNFINISHED: Final = 2
MAX_EXIT_CODE: Final = 255
RETRY: Final = 0.05


def capacity() -> int:
    return process_cpu_count() or 1


def _claim(path: Path, *, stack: ExitStack) -> bool:
    with ExitStack() as opened:
        acquired = opened.enter_context(available(path))
        if acquired:
            _ = stack.enter_context(opened.pop_all())
        return acquired


@stateful
class Slots:
    folder: Path
    size: int = field(default_factory=capacity)
    pause: Callable[[float], object] = sleep

    @contextmanager
    def _reserve(self, *, owned: int, limit: int) -> Generator[int]:
        if self.size < 1:
            message = "worker capacity must be positive"
            raise ValueError(message)
        ensure_parents(self.folder)
        with ExitStack() as stack:
            while True:
                free = (
                    index
                    for index in range(self.size)
                    if _claim(self.folder / str(index), stack=stack)
                )
                taken = sum(1 for _ in islice(free, limit - owned))
                if taken or owned:
                    yield owned + taken
                    return
                _ = self.pause(RETRY)

    @contextmanager
    def worker(self) -> Generator[None]:
        with self._reserve(owned=0, limit=1):
            yield

    @contextmanager
    def expand(self) -> Generator[int]:
        with self._reserve(owned=1, limit=self.size) as acquired:
            yield acquired


@stateful
class Process:
    pid: int
    stdout: IO[str]
    stderr: IO[str]
    cleanup: ExitStack

    def join(self, *, write: Write, tell: Write) -> int:
        status = _wait(self.pid)
        _ = self.cleanup.pop_all()
        for stream, emit in ((self.stdout, write), (self.stderr, tell)):
            _ = stream.seek(0)
            if text := stream.read():
                _ = emit(text)
        result = waitstatus_to_exitcode(status)
        if result < 0:
            _ = tell(f"worker terminated by signal {-result}\n")
        return _code(result)


def _code(result: int) -> int:
    return result if 0 <= result <= MAX_EXIT_CODE else UNFINISHED


@stateful
class _WorkerErrors:
    tell: Write

    def __enter__(self) -> None:
        return None

    def __exit__(
        self,
        _kind: type[BaseException] | None,
        cause: BaseException | None,
        _trace: TracebackType | None,
    ) -> bool:
        match cause:
            case Exception() | SystemExit():
                details = format_exception(cause)
                _ = self.tell("".join(details))
                return True
            case _:
                return False


def invoked(
    task: Callable[[Write, Write], int],
    *,
    write: Write,
    tell: Write,
) -> int:
    with _WorkerErrors(tell=tell):
        return _code(task(write, tell))
    return UNFINISHED


def _flushed(text: str, *, stream: IO[str]) -> int:
    count = stream.write(text)
    stream.flush()
    return count


def _child(
    task: Callable[[Write, Write], int],
    *,
    stdout: IO[str],
    stderr: IO[str],
) -> Never:
    try:
        result = invoked(
            task,
            write=partial(_flushed, stream=stdout),
            tell=partial(_flushed, stream=stderr),
        )
        _exit(result)
    finally:
        try:
            if error := exception():
                print_exception(error, file=stderr)
            stdout.flush()
            stderr.flush()
        finally:
            _exit(UNFINISHED)


@blocking.step(catching=OSError)
def _reaped(pid: int) -> int:
    _, status = waitpid(pid, 0)
    return status


def _output() -> IO[str]:
    return TemporaryFile("w+", encoding="utf-8")


def _wait(pid: int) -> int:
    return raised(pid >> _reaped > run)


def _file(stack: ExitStack) -> IO[str]:
    opened = blocking.call(_output, catching=OSError)
    return stack.enter_context(raised(opened > run))


def started(
    task: Callable[[Write, Write], int],
    *,
    slots: Slots,
    stack: ExitStack,
    fork_process: Callable[[], int] = fork,
) -> Process:
    stdout, stderr = _file(stack), _file(stack)
    cleanup = stack.enter_context(ExitStack())
    with slots.worker():
        pid = fork_process()
        if not pid:
            _child(task, stdout=stdout, stderr=stderr)
        _ = cleanup.callback(_wait, pid)
    return Process(pid=pid, stdout=stdout, stderr=stderr, cleanup=cleanup)
