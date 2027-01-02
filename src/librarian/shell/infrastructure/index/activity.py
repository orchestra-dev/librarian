from contextlib import ExitStack, contextmanager
from functools import partial
from time import time
from typing import Final, Never, final
lazy from collections.abc import Callable, Generator
lazy from pathlib import Path

from std import blocking
from std.codec import Json, Tags, decode, encode
from std.effect import do
from std.files import File, optional, read, unlinked
from std.record import field, stateful
from std.result import Err, Ok, catching
from std.schema import Malformed
lazy from std.effect import Effect, Steps

from librarian.core.index_view import IndexActivity
from librarian.shell.index_progress import track, tracked, tracking
from librarian.shell.infrastructure.shared.files import (
    available,
    free_claim,
    released,
    writer_busy,
)
from librarian.shell.runtime import run

ACTIVITY: Final = Json(IndexActivity, tags=Tags.OMITTED)


@do
def _stopped(
    descriptor: int,
    *,
    previous: Callable[[str], None] | None,
) -> Steps[None, Never]:
    track(previous)
    yield from released(descriptor)


@final
@stateful
class IndexMonitor:
    path: Path
    clock: Callable[[], float] = field(default=time)

    @property
    def _lock(self) -> Path:
        return self.path.with_name(f"{self.path.name}.lock")

    @do
    def current(self) -> Steps[IndexActivity | None, OSError]:
        if not (yield from writer_busy(self._lock)):
            return None
        found = optional(self.path >> read >> decode(ACTIVITY))
        stage = yield from (found.on(Malformed) | Ok(None))
        still = yield from writer_busy(self._lock)
        return stage if still else None

    def _update(self, message: str) -> None:
        activity = IndexActivity(stage=message, started_at=self.clock())
        match (
            Ok(activity) >> encode(ACTIVITY) >> File(self.path) > run
        ):
            case Err():
                _ = self.path >> unlinked > run
            case _:
                pass

    @do
    def recorded[T, E](self, work: Effect[T, E]) -> Steps[T, E]:
        descriptor = yield from (free_claim(self._lock) | Ok(None))
        if descriptor is None:
            done = yield from work
            return done
        starting = partial(self._update, "Reading compiler inputs")
        yield from blocking.call(starting)
        stopping = _stopped(descriptor, previous=tracked())
        track(self._update)
        done = yield from work.ensuring(stopping)
        return done

    @contextmanager
    def recording(self) -> Generator[None]:
        with ExitStack() as stack:
            match catching(OSError)(stack.enter_context)(available(self._lock)):
                case Ok(True):
                    self._update("Reading compiler inputs")
                    _ = stack.enter_context(tracking(self._update))
                case _:
                    pass
            yield
