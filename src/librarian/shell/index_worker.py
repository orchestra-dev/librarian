from asyncio import CancelledError, Event, Queue
from contextlib import ExitStack
from dataclasses import field
from sys import executable
from time import time
from typing import Final, Protocol, final
lazy from asyncio import Task
lazy from collections.abc import Callable
lazy from pathlib import Path

from std.codec import Json
from std.collections import FrozenOrderedDict
from std.command import CommandFailed, command_lines
from std.effect import effect
from std.record import stateful
from std.result import Err, Ok, value
lazy from anyio import from_thread
lazy from std.command import LineTooLong
lazy from std.result import Result
lazy from std.stream import Stream

from librarian.core.hermetic import EnvironmentFailed
from librarian.core.index_view import (
    IndexActivity,
    IndexFailure,
    IndexPending,
    IndexStage,
    PreparedGraph,
)
from librarian.shell.index_progress import observer
from librarian.shell.infrastructure.index.commands import (
    Indexer,
    ProcessIndexer,
)
from librarian.shell.infrastructure.index.store import REBUILD
from librarian.shell.infrastructure.shared.files import writer_active
lazy from librarian.shell.process_environment import ProcessEnvironment

type Preparation = PreparedGraph | EnvironmentFailed | IndexFailure
type Message = Preparation | IndexPending | str | None
MESSAGES: Final = Json(Message, preserve_type=False)
FOREGROUND: Final = "--claim"
INCOMPLETE: Final = IndexFailure(stage=IndexStage.WORKER)
STARTING: Final = "Starting this worktree's compiler graph preparation"
type StreamFailure = CommandFailed | LineTooLong | OSError


class PrepareGraph(Protocol):
    def __call__(self, root: Path, /) -> Preparation | IndexPending: ...


def _interrupted(line: Result[str, StreamFailure]) -> Ok[Preparation]:
    match line:
        case Err(CommandFailed(status=status)):
            return Ok(IndexFailure(stage=IndexStage.WORKER, status=status))
        case _:
            return Ok(INCOMPLETE)


@effect
async def read_preparation(
    lines: Stream[str, StreamFailure],
    *,
    progress: Callable[[str | None], None] | None,
    pending: Callable[[IndexPending], None] | None = None,
) -> Ok[Preparation]:
    async with lines.subscribed() as stream:
        async for line in stream:
            match line:
                case Ok(text):
                    pass
                case _:
                    return _interrupted(line)
            match MESSAGES.parse(text):
                case Ok(message):
                    pass
                case _:
                    return Ok(INCOMPLETE)
            match message:
                case str() | None:
                    if progress is not None:
                        progress(message)
                case IndexPending():
                    if pending is not None:
                        pending(message)
                case answer:
                    match await anext(stream, None):
                        case None:
                            return Ok(answer)
                        case trailing:
                            return _interrupted(trailing)
    return Ok(INCOMPLETE)


@final
@stateful
class _Reply:
    messages: Queue[Message] = field(default_factory=Queue)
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

    def receive(self) -> Preparation | IndexPending:
        progress = observer()
        while True:
            match from_thread.run(self.messages.get):
                case str() | None as message:
                    if progress is not None:
                        progress(message)
                case answer:
                    if progress is not None:
                        progress.check()
                    return answer


@final
@stateful
class GraphPreparation:
    environment: ProcessEnvironment
    root: Path
    reply: _Reply = field(default_factory=_Reply)

    async def execute(self) -> None:
        command = (
            executable,
            "-I",
            "-B",
            "-m",
            REBUILD,
            FOREGROUND,
            str(self.root),
        )
        variables = FrozenOrderedDict(self.environment.items())
        lines = command_lines(command, env=variables, group=True)
        answer = await read_preparation(
            lines, progress=self.reply.progress, pending=self.reply.finish
        )
        self.reply.finish(value(answer))


@final
class ClaimWorker:
    def __init__(
        self,
        *,
        environment: ProcessEnvironment,
        schedule: Callable[[GraphPreparation], Task[None]],
        compiler_lock: Path | None = None,
        clock: Callable[[], float] = time,
    ) -> None:
        self.environment: Final = environment
        self.schedule: Final = schedule
        self.compiler_lock: Final = compiler_lock
        self.clock: Final = clock
        self.activity: IndexActivity | None = None

    @classmethod
    def for_indexer(
        cls,
        indexer: Indexer,
        *,
        environment: ProcessEnvironment,
        schedule: Callable[[GraphPreparation], Task[None]],
    ) -> ClaimWorker:
        match indexer:
            case ProcessIndexer(claim_lock=lock):
                compiler = lock
            case _:
                compiler = None
        return cls(
            environment=environment, schedule=schedule, compiler_lock=compiler
        )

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

        work = self.schedule(job)
        stage = notice.activity if notice is not None else STARTING
        self.activity = IndexActivity(stage=stage, started_at=self.clock())
        work.add_done_callback(done)
        if notice is not None:
            job.reply.finish(notice)

    def _notice(self) -> IndexPending | None:
        if self.compiler_lock is not None and writer_active(self.compiler_lock):
            return IndexPending(
                activity="Starting index preparation while rust-analyzer is busy"
            )
        return None

    def __call__(self, root: Path) -> Preparation | IndexPending:
        job = GraphPreparation(environment=self.environment, root=root)
        from_thread.run_sync(self._start, job, self._notice())
        with ExitStack() as cancel:
            _ = cancel.callback(from_thread.run_sync, job.reply.abandoned.set)
            answer = job.reply.receive()
            _ = cancel.pop_all()
            return answer
