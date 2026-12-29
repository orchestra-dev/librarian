from asyncio import TaskGroup, gather, get_running_loop
from contextvars import copy_context
from dataclasses import replace
from functools import partial
from pathlib import Path
from socket import (
    AF_UNIX,
    SHUT_RDWR,
    SOCK_SEQPACKET,
    SOCK_STREAM,
    fromfd,
    socket,
)
from sys import argv
from typing import Final, final
lazy from asyncio import Task
lazy from collections.abc import Callable, Iterator

from anyio import wait_readable
from std.collections import FrozenOrderedDict
from std.effect import effect
from std.record import stateful
from std.result import Ok, catching, value

from librarian.core.agents import committer
from librarian.shell.application import (
    Librarian,
    callers_at,
    local_claim_policy,
    worktrees,
)
from librarian.shell.claim_graph.pending import project_graphs
from librarian.shell.index_worker import ClaimWorker, GraphPreparation
from librarian.shell.interfaces import mcp
from librarian.shell.interfaces.project.jobs import launched
from librarian.shell.interfaces.project.transport import Server, connected
from librarian.shell.project_protocol import (
    ATTACH,
    BOOT,
    INVALID,
    PENDING_REPOSITORY,
    STARTED,
    Attachment,
    accepted,
    checked_peer,
    receive,
)
from librarian.shell.runtime import run
lazy from librarian.shell.process_environment import EnvironmentVariables

_SHUTDOWN: Final = catching(OSError)(socket.shutdown)


def _settings(session: Attachment) -> Iterator[tuple[str, str]]:
    pairs = (
        ("XDG_STATE_HOME", session.state),
        ("XDG_CACHE_HOME", session.cache),
        ("GIT_CEILING_DIRECTORIES", session.ceiling),
        ("LIBRARIAN_DB", session.database),
        ("LIBRARIAN_SCIP", session.index),
        ("PATH", session.search),
        (PENDING_REPOSITORY, session.pending_repository),
    )
    yield from ((key, v) for key, v in pairs if v is not None)


@final
@stateful
class _Connection:
    channel: socket
    environment: EnvironmentVariables
    schedule: Callable[[GraphPreparation], Task[None]]

    def application(self, start: Path) -> Librarian | None:
        opened = Librarian.at(start, environment=self.environment)
        if opened is None:
            return None
        worker = ClaimWorker(
            launch=partial(launched, channel=self.channel),
            schedule=self.schedule,
        )
        policy = local_claim_policy(
            opened,
            environment=self.environment,
            pending=self.environment.get(PENDING_REPOSITORY),
        )
        return replace(
            opened,
            claim_worker=worker,
            claim_policy=policy,
        )

    def server(self, attachment: Attachment) -> Server:
        return mcp.build_server(
            callers_at(self.environment),
            fallback=committer(
                named=attachment.agent, session=attachment.session
            ),
            start=attachment.start,
            worktree=worktrees(self.application, environment=self.environment),
        )


async def _serve(
    channel: socket,
    attachment: Attachment,
    *,
    wire: socket,
) -> None:
    session = copy_context()
    async with TaskGroup() as group:

        def schedule(job: GraphPreparation) -> Task[None]:
            return group.create_task(job.execute(), context=session.copy())

        connection = _Connection(
            channel=channel,
            environment=FrozenOrderedDict(_settings(attachment)),
            schedule=schedule,
        )
        try:
            await connected(connection.server(attachment), wire)
        finally:
            group.cancel()


async def _session(channel: socket) -> None:
    checked_peer(channel)
    await get_running_loop().sock_sendall(channel, STARTED)
    await wait_readable(channel)
    with receive(channel, schema=ATTACH) as packet:
        if packet is None:
            return
        attachment, descriptor = packet
        with fromfd(descriptor, AF_UNIX, SOCK_STREAM) as wire:
            await _serve(channel, attachment, wire=wire)


@final
class _Host:
    def __init__(self) -> None:
        self.sessions = 0

    async def _run(self, channel: socket, group: TaskGroup) -> None:
        with channel:
            try:
                (result,) = await gather(
                    _session(channel),
                    return_exceptions=True,
                )
                match result:
                    case Exception():
                        _ = _SHUTDOWN(channel, SHUT_RDWR)
                    case _:
                        pass
            finally:
                self.sessions -= 1
                if self.sessions == 0:
                    group.cancel()

    async def listen(self, listener: socket) -> None:
        listener.settimeout(0.0)
        async with TaskGroup() as group:
            while True:
                pair = await get_running_loop().sock_accept(listener)
                channel = accepted(pair)
                self.sessions += 1
                _ = group.create_task(
                    self._run(channel, group), eager_start=True
                )


@effect
async def _project(endpoint: str) -> Ok[int]:
    with socket(AF_UNIX, SOCK_SEQPACKET) as start:
        start.connect(bytes.fromhex(endpoint))
        checked_peer(start)
        with receive(start, schema=BOOT) as packet:
            if packet is None:
                raise ConnectionError(INVALID)
            ready, descriptor = packet
            if ready != STARTED.decode():
                raise ConnectionError(INVALID)
            start.close()
            with (
                fromfd(descriptor, AF_UNIX, SOCK_SEQPACKET) as listener,
                project_graphs(),
            ):
                await _Host().listen(listener)
    return Ok(0)


def main() -> int:
    _, endpoint = argv
    return value(_project(endpoint) > run)
