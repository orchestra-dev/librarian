from contextlib import contextmanager
from functools import partial
lazy from collections.abc import Callable, Generator

from std import blocking
from std.result import raised
from std.runtime import run
lazy from std.effect import Effect

from librarian.shell.index_progress import track, tracked
from librarian.shell.infrastructure.shared.files import available
lazy from librarian.shell.infrastructure.index.activity import IndexMonitor


@contextmanager
def tracking(watch: Callable[[str], None]) -> Generator[None]:
    def update(message: str) -> Effect[None]:
        return blocking.call(partial(watch, message))

    previous = tracked()
    track(update)
    try:
        yield
    finally:
        track(previous)


@contextmanager
def recording(monitor: IndexMonitor) -> Generator[None]:
    with available(monitor.lock) as free:
        assert free
        raised(monitor.updating("Reading compiler inputs") > run)
        yield
