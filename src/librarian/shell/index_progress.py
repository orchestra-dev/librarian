from asyncio import CancelledError
from collections.abc import Callable
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from functools import partial
from threading import get_ident
from typing import Final, Literal, Never, final
lazy from collections.abc import Generator

from anyio import from_thread
from std.effect import Steps, do, settled
from std.record import record, stateful
from std.result import Ok, catching, raised
lazy from std.effect import Effect

from librarian.core.index_view import IndexPending
from librarian.shell.runtime import run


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
type StageUpdate = Callable[[str], Effect[None]]
_ACTIVITY: Final = ContextVar[StageUpdate | None](
    "librarian_index_activity", default=None
)


def observer() -> IndexProgress | None:
    return _OBSERVER.get()


@contextmanager
def observing(progress: IndexProgress | None) -> Generator[None]:
    with _OBSERVER.set(progress):
        yield


def _completed[*A](callback: Callable[[*A], None], *given: *A) -> bool:
    with suppress(CancelledError):
        callback(*given)
        return True
    return False


@catching(RuntimeError)
def _on_loop[*A](callback: Callable[[*A], None], *given: *A) -> bool:
    return from_thread.run_sync(_completed, callback, *given)


@final
@stateful
class _AskingThread:
    ident: int

    def call[*A](self, callback: Callable[[*A], None], *given: *A) -> None:
        if get_ident() == self.ident:
            callback(*given)
            return
        if not raised(_on_loop(callback, *given)):
            raise CancelledError

    def carried(self, progress: IndexProgress) -> IndexProgress:
        pending, release = progress.pending, progress.release
        return IndexProgress(
            send=partial(self.call, progress.send),
            check=partial(self.call, progress.check),
            pending=partial(self.call, pending) if pending else None,
            release=partial(self.call, release) if release else None,
        )


@final
@stateful
class _Followers:
    progress: IndexProgress | None
    activity: StageUpdate | None


@do
def _observed[T, E](work: Effect[T, E], *, by: _Followers) -> Steps[T, E]:
    asking = _AskingThread(ident=get_ident())
    progress = by.progress
    _ = _OBSERVER.set(asking.carried(progress) if progress else None)
    track(by.activity)
    done = yield from work
    return done


def followed[T, E](work: Effect[T, E]) -> Effect[T, E]:
    by = _Followers(progress=observer(), activity=tracked())
    return _observed(work, by=by)


def tracked() -> StageUpdate | None:
    return _ACTIVITY.get()


def track(update: StageUpdate | None) -> None:
    _ = _ACTIVITY.set(update)


def staged(message: str) -> Effect[None]:
    update = tracked()
    return update(message) if update is not None else settled(Ok(None))


def record_stage(message: str) -> None:
    if tracked() is not None:
        raised(staged(message) > run)


def _shown(message: str) -> None:
    if (progress := observer()) is not None:
        progress(message)


@do
def reporting(message: str) -> Steps[None, Never]:
    yield from staged(message)
    _shown(message)


def report(message: str) -> None:
    record_stage(message)
    _shown(message)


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
