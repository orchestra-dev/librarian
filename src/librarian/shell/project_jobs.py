from asyncio import TaskGroup, get_running_loop
from functools import partial
from socket import AF_UNIX, SOCK_SEQPACKET, fromfd, socket, socketpair
from typing import Final

from std import effect
from std.command import Argv, CommandFailed, Stops, command_lines
from std.result import Err, Ok, raised
lazy from std.result import Result

from librarian.shell.index_command import arguments
from librarian.shell.project_protocol import (
    ANALYZE,
    INVALID,
    MAX_PACKET,
    RESULT,
    Exit,
    Output,
    decoded,
    readable,
    receive,
    send,
)
lazy from librarian.core.index_request import Analysis
lazy from librarian.shell.index_worker import (
    Preparation,
    PreparationReader,
    StreamFailure,
)

MISSING_EXIT: Final = "Missing compiler worker exit"


async def _emit(target: socket, item: Exit | Output) -> None:
    data = raised(RESULT.render(item)).encode()
    if len(data) > MAX_PACKET:
        raise ConnectionError(INVALID)
    await get_running_loop().sock_sendall(target, data)


@effect.catching(ConnectionError)
async def _forward(target: socket, request: Analysis) -> None:
    output = Argv(*arguments(request)) >> command_lines(stops=Stops.GROUP)
    async with output.subscribed() as lines:
        async for line in lines:
            match line:
                case Ok(text):
                    await _emit(target, Output(line=text))
                case Err(CommandFailed(status=status)):
                    await _emit(target, Exit(status=status))
                    return
                case _:
                    return
    await _emit(target, Exit(status=0))


async def _job(descriptor: int, request: Analysis) -> None:
    with fromfd(descriptor, AF_UNIX, SOCK_SEQPACKET) as target:
        target.settimeout(0.0)
        async with TaskGroup() as group:

            async def watch() -> None:
                _ = raised(await readable(target))
                group.cancel()

            _ = group.create_task(watch())
            try:
                _ = await _forward(target, request)
            finally:
                group.cancel()


async def accept_jobs(channel: socket) -> None:
    async with TaskGroup() as jobs:
        try:
            while True:
                _ = raised(await readable(channel))
                with receive(channel, schema=ANALYZE) as packet:
                    if packet is None:
                        return
                    request, peer = packet
                    _ = jobs.create_task(_job(peer, request), eager_start=True)
        finally:
            jobs.cancel()


@effect.catching(OSError)
async def _receive(channel: socket) -> bytes:
    return await get_running_loop().sock_recv(channel, MAX_PACKET + 1)


async def _next(
    here: socket,
    request: Analysis,
) -> Result[str, StreamFailure] | None:
    match await _receive(here):
        case Ok(data) if data and len(data) <= MAX_PACKET:
            pass
        case _:
            return Err(ConnectionError(MISSING_EXIT))
    match decoded(data, schema=RESULT):
        case Output(line=text):
            return Ok(text)
        case Exit(status=0) if await _receive(here) == Ok(b""):
            return None
        case Exit(status=status) if status:
            return Err(
                CommandFailed(argv=arguments(request), status=status, stderr="")
            )
        case _:
            return Err(ConnectionError(MISSING_EXIT))


async def launched(
    request: Analysis,
    reader: PreparationReader,
    *,
    channel: socket,
) -> Preparation:
    here, there = socketpair(AF_UNIX, SOCK_SEQPACKET)
    with here:
        with there:
            send(channel, request, schema=ANALYZE, peer=there)
        here.settimeout(0.0)
        return await reader.read(partial(_next, here, request))
