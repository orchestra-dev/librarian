from contextlib import ExitStack, contextmanager
from dataclasses import field
from time import time
from typing import Final, final
lazy from collections.abc import Callable, Generator
lazy from pathlib import Path

from std.codec import Json
from std.files import read, unlinked, write
from std.record import stateful
from std.result import Err, Ok, catching

from librarian.core.index_view import IndexActivity
from librarian.shell.index_progress import tracking
from librarian.shell.infrastructure.shared.files import available, writer_active
from librarian.shell.runtime import run

ACTIVITY: Final = Json(IndexActivity, preserve_type=False)


@final
@stateful
class IndexMonitor:
    path: Path
    clock: Callable[[], float] = field(default=time)

    @property
    def _lock(self) -> Path:
        return self.path.with_name(f"{self.path.name}.lock")

    def current(self) -> IndexActivity | None:
        if not writer_active(self._lock):
            return None
        match self.path >> read(ACTIVITY) > run:
            case Ok(stage) if writer_active(self._lock):
                return stage
            case _:
                return None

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
