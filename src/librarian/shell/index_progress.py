from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Final, Literal, final
lazy from collections.abc import Generator

from std.effect import Steps, do
from std.record import record, stateful
lazy from std.effect import Effect

from librarian.core.index_view import IndexPending


@final
@record
class PreparationReleased:
    reason: Literal["analyzer-admitted", "worktree-busy"]


@final
@stateful
class IndexProgress:
    send: Callable[[str], None]
    check: Callable[[], None]
    pending: Callable[[IndexPending], None] | None = None
    release: Callable[[PreparationReleased], None] | None = None

    def __call__(self, stage: str | None) -> None:
        self.check()
        if stage is not None:
            self.send(stage)


_OBSERVER: Final = ContextVar[IndexProgress | None](
    "librarian_index_progress", default=None
)
_ACTIVITY: Final = ContextVar[Callable[[str], None] | None](
    "librarian_index_activity", default=None
)


def observer() -> IndexProgress | None:
    return _OBSERVER.get()


@contextmanager
def observing(progress: IndexProgress | None) -> Generator[None]:
    with _OBSERVER.set(progress):
        yield


@final
@stateful
class _Followers:
    progress: IndexProgress | None
    activity: Callable[[str], None] | None


@do
def _observed[T, E](work: Effect[T, E], *, by: _Followers) -> Steps[T, E]:
    _ = _OBSERVER.set(by.progress)
    track(by.activity)
    done = yield from work
    return done


def followed[T, E](work: Effect[T, E]) -> Effect[T, E]:
    by = _Followers(progress=observer(), activity=tracked())
    return _observed(work, by=by)


def tracked() -> Callable[[str], None] | None:
    return _ACTIVITY.get()


def track(update: Callable[[str], None] | None) -> None:
    _ = _ACTIVITY.set(update)


@contextmanager
def tracking(update: Callable[[str], None]) -> Generator[None]:
    with _ACTIVITY.set(update):
        yield


def record_stage(message: str) -> None:
    if (update := _ACTIVITY.get()) is not None:
        update(message)


def report(message: str) -> None:
    record_stage(message)
    if (progress := observer()) is None:
        return
    progress(message)


def queued(message: str) -> None:
    report(message)
    match observer():
        case IndexProgress(pending=send) if send is not None:
            send(IndexPending(activity=message))
        case _:
            pass


def check_request() -> None:
    if (progress := observer()) is not None:
        progress.check()


def release_preparation(message: PreparationReleased) -> None:
    match observer():
        case IndexProgress(release=send) if send is not None:
            send(message)
        case _:
            pass


def waiting_for_worktree() -> None:
    release_preparation(PreparationReleased(reason="worktree-busy"))
    queued("Waiting for this worktree's compiler index")
