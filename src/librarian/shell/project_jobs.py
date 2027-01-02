from asyncio import Event, Queue, TaskGroup
from functools import partial
from typing import Final, final

from std.command import Argv, CommandFailed, Stops, command_lines
from std.consumers import drain
from std.effect import Environment, Scope, Steps, do, effect
from std.record import stateful
from std.result import Err, Ok, raised
from std.stream import step
lazy from std.network import Connection, Unix
lazy from std.result import Result

from librarian.core.index_request import Analysis
from librarian.shell.index_command import arguments
from librarian.shell.project_protocol import (
    Exit,
    Output,
    Worker,
    heard,
    joined,
    said,
)
lazy from librarian.shell.index_worker import (
    Preparation,
    PreparationReader,
    StreamFailure,
)
lazy from librarian.shell.project_protocol import Failure, Message

MISSING_EXIT: Final = "Missing compiler worker exit"


@step
def reported(line: str) -> Message:
    return Output(line=line)


def completed(_: None) -> Message:
    return Exit(status=0)


def stopped(failed: CommandFailed) -> Message:
    return Exit(status=failed.status)


@effect
async def _done(there: Connection, *, request: Analysis) -> Ok[None]:
    output = Argv(*arguments(request)) >> command_lines(stops=Stops.GROUP)
    sent = output >> reported >> said >> there.wire ^ drain()
    ending = (sent >> completed).on(CommandFailed) | stopped
    async with TaskGroup() as group:

        async def watch() -> None:
            _ = await there.wire.source()
            group.cancel()

        _ = group.create_task(watch())
        _ = await (ending >> said >> there.wire)
        group.cancel()
    return Ok(None)


@do
def _offered(
    at: Unix,
    *,
    key: str,
    used: Event,
) -> Steps[None, Failure, Environment | Scope]:
    there = yield from joined(at, hello=Worker(key=key))
    request = yield from heard(there)
    used.set()
    match request:
        case Analysis():
            yield from _done(there, request=request)
        case _:
            pass


async def accept_jobs(at: Unix, *, key: str) -> None:
    async with TaskGroup() as jobs:

        async def offer(used: Event) -> None:
            offered = _offered(at, key=key, used=used) ^ drain()
            match await offered:
                case Err() if not used.is_set():
                    jobs.cancel()
                case _:
                    pass

        while True:
            used = Event()
            _ = jobs.create_task(offer(used))
            _ = await used.wait()


@stateful
class Offer:
    there: Connection
    done: Event


@final
class Offers:
    def __init__(self) -> None:
        self._idle: Final = Queue[Offer]()

    async def held(self, there: Connection) -> None:
        offer = Offer(there=there, done=Event())
        self._idle.put_nowait(offer)
        _ = await offer.done.wait()

    async def next(self) -> Offer:
        return await self._idle.get()

    def close(self) -> None:
        while not self._idle.empty():
            self._idle.get_nowait().done.set()


async def _next(
    there: Connection,
    request: Analysis,
) -> Result[str, StreamFailure] | None:
    match await heard(there):
        case Ok(Output(line=text)):
            return Ok(text)
        case Ok(Exit(status=0)) if await there.wire.source() == Ok(b""):
            return None
        case Ok(Exit(status=status)) if status:
            return Err(
                CommandFailed(argv=arguments(request), status=status, stderr="")
            )
        case _:
            return Err(ConnectionError(MISSING_EXIT))


async def launched(
    request: Analysis,
    reader: PreparationReader,
    *,
    offers: Offers,
) -> Preparation:
    offer = await offers.next()
    try:
        _ = raised(await (request >> said >> offer.there.wire))
        return await reader.read(partial(_next, offer.there, request))
    finally:
        offer.done.set()
