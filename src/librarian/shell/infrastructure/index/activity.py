from time import time
from typing import Final, Never, final
lazy from collections.abc import Callable
lazy from pathlib import Path

from std.codec import Json, Tags, decode, encode
from std.effect import do
from std.files import File, optional, read, unlinked
from std.record import field, stateful
from std.result import Ok
from std.schema import Malformed
lazy from std.effect import Effect, Steps

from librarian.core.index_view import IndexActivity
from librarian.shell.index_progress import track, tracked
lazy from librarian.shell.index_progress import StageUpdate
from librarian.shell.infrastructure.shared.files import (
    free_claim,
    released,
    writer_busy,
)

ACTIVITY: Final = Json(IndexActivity, tags=Tags.OMITTED)


@do
def _stopped(
    descriptor: int,
    *,
    previous: StageUpdate | None,
) -> Steps[None, Never]:
    track(previous)
    yield from released(descriptor)


@final
@stateful
class IndexMonitor:
    path: Path
    clock: Callable[[], float] = field(default=time)

    @property
    def lock(self) -> Path:
        return self.path.with_name(f"{self.path.name}.lock")

    @do
    def current(self) -> Steps[IndexActivity | None, OSError]:
        if not (yield from writer_busy(self.lock)):
            return None
        found = optional(self.path >> read >> decode(ACTIVITY))
        stage = yield from (found.on(Malformed) | Ok(None))
        still = yield from writer_busy(self.lock)
        return stage if still else None

    @do
    def updating(self, message: str) -> Steps[None, Never]:
        activity = IndexActivity(stage=message, started_at=self.clock())
        writing = Ok(activity) >> encode(ACTIVITY) >> File(self.path)
        match (yield from writing.merged()):
            case OSError() | Malformed():
                _ = yield from (self.path >> unlinked).merged()
            case _:
                pass

    @do
    def recorded[T, E](self, work: Effect[T, E]) -> Steps[T, E]:
        descriptor = yield from (free_claim(self.lock) | Ok(None))
        if descriptor is None:
            done = yield from work
            return done
        yield from self.updating("Reading compiler inputs")
        stopping = _stopped(descriptor, previous=tracked())
        track(self.updating)
        done = yield from work.ensuring(stopping)
        return done
