from asyncio import TaskGroup, gather, get_running_loop
from contextvars import copy_context
from functools import partial
from pathlib import Path
from socket import (
    SHUT_RDWR,
    socket,
)
from sys import argv
from typing import Final, final
lazy from asyncio import Task
lazy from collections.abc import Callable, Iterator

from std.collections import FrozenOrderedDict
from std.effect import effect
from std.record import amend, stateful, to
from std.result import Ok, catching, raised, value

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
from librarian.shell.interfaces.project.transport import Server, connected
from librarian.shell.project_jobs import launched
from librarian.shell.project_protocol import (
    PENDING_REPOSITORY,
    STARTED,
    Attachment,
    accepted,
    activated,
    attached,
    checked_peer,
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
        return amend(
            opened,
            to(
                Librarian,
                claim_worker=worker,
                claim_policy=policy,
            ),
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
            environment=FrozenOrderedDict.of_pairs(_settings(attachment)),
            schedule=schedule,
        )
        server = connection.server(attachment)
        try:
            _ = raised(await connected(server, wire))
        finally:
            group.cancel()


async def _session(channel: socket) -> None:
    checked_peer(channel)
    await get_running_loop().sock_sendall(channel, STARTED)
    match raised(await attached(channel)):
        case (attachment, wire):
            with wire:
                await _serve(channel, attachment, wire=wire)
        case None:
            return


@final
class _Host:
    def __init__(self) -> None:
        self.sessions = 0

    async def _run(self, channel: socket, group: TaskGroup) -> None:
        with channel:
            try:
                [result] = await gather(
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
async def _project(name: str) -> Ok[int]:
    with raised(await activated(name)) as listener, project_graphs():
        await _Host().listen(listener)
    return Ok(0)


def main() -> int:
    _, name = argv
    return value(_project(name) > run)
