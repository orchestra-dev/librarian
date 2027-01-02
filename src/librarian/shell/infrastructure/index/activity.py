from time import time
from typing import Final, Never
lazy from collections.abc import Callable
lazy from pathlib import Path

from std.codec import Json, Tags, decode, encode
from std.effect import do, effect
from std.files import (
    File,
    Held,
    exclusive,
    locked,
    optional,
    read,
    unlinked,
)
from std.record import field, stateful
from std.result import Ok
from std.schema import Malformed
lazy from std.effect import Effect, Steps
lazy from std.result import Result

from librarian.core.index_view import IndexActivity
from librarian.shell.index_progress import track, tracked
from librarian.shell.infrastructure.shared.files import writer_busy
lazy from librarian.shell.index_progress import StageUpdate

ACTIVITY: Final = Json(IndexActivity, tags=Tags.OMITTED)


@effect
async def _ended(*, previous: StageUpdate | None) -> Ok[None]:
    track(previous)
    return Ok(None)


@effect
async def _finished[T, E](work: Effect[T, E]) -> Ok[Result[T, E]]:
    return Ok(await work)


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
    def _recording[T, E](
        self,
        work: Effect[T, E],
    ) -> Steps[Result[T, E], Never]:
        yield from self.updating("Reading compiler inputs")
        stopping = _ended(previous=tracked())
        track(self.updating)
        done = yield from _finished(work).ensuring(stopping)
        return done

    @do
    def recorded[T, E](self, work: Effect[T, E]) -> Steps[T, E]:
        recording = locked[self.lock >> exclusive()](self._recording(work))
        match (yield from recording.merged()):
            case Held() | OSError():
                done = yield from work
            case finished:
                done = yield from finished
        return done
