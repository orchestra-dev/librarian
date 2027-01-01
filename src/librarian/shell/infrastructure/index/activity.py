from contextlib import ExitStack, contextmanager
from time import time
from typing import Final, final
lazy from collections.abc import Callable, Generator
lazy from pathlib import Path

from std.codec import Json, Tags
from std.effect import do
from std.files import optional, read, unlinked, write
from std.record import field, stateful
from std.result import Err, Ok, catching
from std.schema import Malformed
lazy from std.effect import Steps

from librarian.core.index_view import IndexActivity
from librarian.shell.index_progress import tracking
from librarian.shell.infrastructure.shared.files import available, writer_busy
from librarian.shell.runtime import run

ACTIVITY: Final = Json(IndexActivity, tags=Tags.OMITTED)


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
        found = self.path >> optional(read(ACTIVITY))
        stage = yield from (found.on(Malformed) | Ok(None))
        still = yield from writer_busy(self._lock)
        return stage if still else None

    def _update(self, message: str) -> None:
        activity = IndexActivity(stage=message, started_at=self.clock())
        match (
            Ok(activity) >> write(ACTIVITY, mode="replace") >> self.path > run
        ):
            case Err():
                _ = self.path >> unlinked > run
            case _:
                pass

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
