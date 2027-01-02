from asyncio import CancelledError, Event, Queue
from contextlib import ExitStack
from time import time
from typing import Final, Protocol, final
lazy from asyncio import Task
lazy from collections.abc import Callable
lazy from pathlib import Path

from std.codec import Json, Tags
from std.command import CommandFailed
from std.record import field, stateful
from std.result import Err, Ok, catching, raised
lazy from anyio import from_thread
lazy from std.result import Result

from librarian.core.hermetic import EnvironmentFailed
from librarian.core.index_request import Analysis
from librarian.core.index_view import (
    IndexActivity,
    IndexFailure,
    IndexPending,
    IndexStage,
    PreparedGraph,
)
from librarian.shell.index_progress import PreparationReleased, observer
from librarian.shell.infrastructure.shared.files import reserve, writer_active

type Preparation = PreparedGraph | EnvironmentFailed | IndexFailure
type Reply = Preparation | IndexPending | str | None
type Message = Reply | PreparationReleased
MESSAGES: Final = Json(Message, tags=Tags.OMITTED)
INCOMPLETE: Final = IndexFailure(stage=IndexStage.WORKER)
STARTING: Final = "Starting this worktree's compiler graph preparation"
WAITING: Final = "Waiting to prepare the next Rust index in this repository"
type StreamFailure = CommandFailed | OSError


class NextLine(Protocol):
    async def __call__(self) -> Result[str, StreamFailure] | None: ...


class Launch(Protocol):
    async def __call__(
        self,
        request: Analysis,
        reader: PreparationReader,
    ) -> Preparation: ...


class PrepareGraph(Protocol):
    def __call__(
        self,
        request: Analysis,
        /,
        *,
        compiler_lock: Path | None,
    ) -> Preparation | IndexPending: ...


def _interrupted(line: Result[str, StreamFailure]) -> IndexFailure:
    match line:
        case Err(CommandFailed(status=status)):
            return IndexFailure(stage=IndexStage.WORKER, status=status)
        case _:
            return INCOMPLETE


@final
@stateful
class PreparationReader:
    progress: Callable[[str | None], None] | None = None
    pending: Callable[[IndexPending], None] | None = None
    release: Callable[[], None] | None = None

    def forward(self, message: Message) -> Preparation | None:
        match message:
            case str() | None:
                if self.progress is not None:
                    self.progress(message)
            case IndexPending():
                if self.pending is not None:
                    self.pending(message)
            case PreparationReleased():
                if self.release is not None:
                    self.release()
            case answer:
                return answer
        return None

    async def read(self, next_line: NextLine) -> Preparation:
        while (line := await next_line()) is not None:
            match line:
                case Ok(text):
                    pass
                case _:
                    return _interrupted(line)
            match MESSAGES.parse(text):
                case Ok(message):
                    pass
                case _:
                    return INCOMPLETE
            if (answer := self.forward(message)) is not None:
                match await next_line():
                    case None:
                        return answer
                    case trailing:
                        return _interrupted(trailing)
        return INCOMPLETE


@catching(RuntimeError)
def _on_loop[*A](call: Callable[[*A], None], *arguments: *A) -> None:
    from_thread.run_sync(call, *arguments)


@catching(RuntimeError)
def _awaited(messages: Queue[Reply]) -> Reply:
    return from_thread.run(messages.get)


@final
@stateful
class _Reply:
    messages: Queue[Reply] = field(default_factory=Queue)
    sent: Event = field(default_factory=Event)
    abandoned: Event = field(default_factory=Event)

    def progress(self, message: str | None) -> None:
        if self.abandoned.is_set():
            raise CancelledError
        if not self.sent.is_set():
            self.messages.put_nowait(message)

    def finish(self, result: Preparation | IndexPending) -> None:
        if self.sent.is_set():
            return
        self.sent.set()
        self.messages.put_nowait(result)

    def receive(
        self,
        progress: Callable[[str | None], None] | None = None,
    ) -> Preparation | IndexPending:
        while True:
            match raised(_awaited(self.messages)):
                case str() | None as message:
                    if progress is not None:
                        progress(message)
                case answer:
                    if progress is not None:
                        progress(None)
                    return answer


@final
@stateful
class GraphPreparation:
    launch: Launch
    request: Analysis
    compiler_lock: Path | None
    stage: Callable[[str], None]
    reply: _Reply = field(default_factory=_Reply)

    def _waiting(self) -> None:
        self.stage(WAITING)
        self.reply.finish(IndexPending(activity=WAITING))

    async def execute(self) -> None:
        with ExitStack() as slot:
            if self.compiler_lock is not None:
                lock = self.compiler_lock
                preparation = lock.with_name(f"{lock.name}.prepare")
                match await reserve(
                    preparation, owner=slot, blocked=self._waiting
                ):
                    case Err():
                        self.reply.finish(INCOMPLETE)
                        return
                    case _:
                        self.stage(STARTING)
            self.reply.progress(None)
            await self._launch(slot)

    async def _launch(self, slot: ExitStack) -> None:
        reader = PreparationReader(
            progress=self.reply.progress,
            pending=self.reply.finish,
            release=slot.close,
        )
        self.reply.finish(await self.launch(self.request, reader))


@final
class ClaimWorker:
    def __init__(
        self,
        *,
        launch: Launch,
        schedule: Callable[[GraphPreparation], Task[None]],
        clock: Callable[[], float] = time,
    ) -> None:
        self.launch: Final = launch
        self.schedule: Final = schedule
        self.clock: Final = clock
        self.activity: IndexActivity | None = None

    def _start(
        self,
        job: GraphPreparation,
        notice: IndexPending | None,
    ) -> None:
        if self.activity is not None:
            job.reply.finish(IndexPending(activity=self.activity.stage))
            return

        def done(_task: Task[None]) -> None:
            self.activity = None
            job.reply.finish(INCOMPLETE)

        stage = notice.activity if notice is not None else STARTING
        self._stage(stage)
        work = self.schedule(job)
        work.add_done_callback(done)
        if notice is not None:
            job.reply.finish(notice)

    def _stage(self, stage: str) -> None:
        self.activity = IndexActivity(stage=stage, started_at=self.clock())

    @staticmethod
    def _notice(lock: Path | None) -> IndexPending | None:
        if lock is not None and writer_active(lock):
            return IndexPending(
                activity="Starting index preparation while rust-analyzer is busy"
            )
        return None

    def _job(
        self,
        request: Analysis,
        *,
        compiler_lock: Path | None,
    ) -> GraphPreparation:
        return GraphPreparation(
            launch=self.launch,
            request=request,
            compiler_lock=compiler_lock,
            stage=self._stage,
        )

    def background(self, root: Path, *, compiler_lock: Path | None) -> None:
        request = Analysis(root=root)
        job = self._job(request, compiler_lock=compiler_lock)
        _ = raised(_on_loop(self._start, job, IndexPending(activity=STARTING)))

    def __call__(
        self,
        request: Analysis,
        *,
        compiler_lock: Path | None,
        progress: Callable[[str | None], None] | None = None,
    ) -> Preparation | IndexPending:
        job = self._job(request, compiler_lock=compiler_lock)
        notice = self._notice(compiler_lock)
        _ = raised(_on_loop(self._start, job, notice))
        with ExitStack() as cancel:
            _ = cancel.callback(from_thread.run_sync, job.reply.abandoned.set)
            answer = job.reply.receive(
                progress if progress is not None else observer()
            )
            _ = cancel.pop_all()
            return answer
