from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Final, final
lazy from collections.abc import Generator

from std.record import stateful


@final
@stateful
class IndexProgress:
    send: Callable[[str], None]
    check: Callable[[], None]


_OBSERVER: Final = ContextVar[IndexProgress | None](
    "librarian_index_progress", default=None
)
_ACTIVITY: Final = ContextVar[Callable[[str], None] | None](
    "librarian_index_activity", default=None
)


@contextmanager
def observing(progress: IndexProgress | None) -> Generator[None]:
    with _OBSERVER.set(progress):
        yield


@contextmanager
def tracking(update: Callable[[str], None]) -> Generator[None]:
    with _ACTIVITY.set(update):
        yield


def record_stage(message: str) -> None:
    if (update := _ACTIVITY.get()) is not None:
        update(message)


def report(message: str) -> None:
    record_stage(message)
    if (progress := _OBSERVER.get()) is None:
        return
    progress.check()
    progress.send(message)


def check_request() -> None:
    if (progress := _OBSERVER.get()) is not None:
        progress.check()
