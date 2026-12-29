from sys import executable
from typing import Final
lazy from collections.abc import Callable
lazy from pathlib import Path

from std.codec import Json
from std.collections import FrozenOrderedDict
from std.command import CommandFailed, command_lines
from std.effect import effect
from std.result import Err, Ok, value
lazy from std.command import LineTooLong
lazy from std.result import Result
lazy from std.stream import Stream

from librarian.core.hermetic import EnvironmentFailed
from librarian.core.index_view import IndexFailure, IndexStage, PreparedGraph
from librarian.shell.index_progress import observer
from librarian.shell.infrastructure.index.store import REBUILD
from librarian.shell.runtime import run
lazy from librarian.shell.process_environment import ProcessEnvironment

type Preparation = PreparedGraph | EnvironmentFailed | IndexFailure
type PrepareGraph = Callable[[Path], Preparation]
type Message = Preparation | str | None
MESSAGES: Final = Json(Message, preserve_type=False)
FOREGROUND: Final = "--claim"
INCOMPLETE: Final = IndexFailure(stage=IndexStage.WORKER)
type StreamFailure = CommandFailed | LineTooLong | OSError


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
                case answer:
                    match await anext(stream, None):
                        case None:
                            return Ok(answer)
                        case trailing:
                            return _interrupted(trailing)
    return Ok(INCOMPLETE)


def prepare_graph(
    root: Path,
    *,
    environment: ProcessEnvironment,
) -> Preparation:
    command = (executable, "-I", "-B", "-m", REBUILD, FOREGROUND, str(root))
    variables = FrozenOrderedDict(environment.items())
    lines = command_lines(command, env=variables, group=True)
    return value(read_preparation(lines, progress=observer()) > run)
