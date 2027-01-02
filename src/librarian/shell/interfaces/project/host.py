from asyncio import Event, TaskGroup, sleep
from contextlib import contextmanager
from contextvars import copy_context
from functools import partial
from pathlib import Path
from sys import argv
from typing import Final, final
lazy from asyncio import Task
lazy from collections.abc import Callable, Generator, Iterator

from std.collections import FrozenOrderedDict
from std.effect import Scope, Steps, TimedOut, do, effect, entered
from std.files import waiting
from std.network import Unix, accepting, listening
from std.record import amend, stateful, to
from std.result import Err, Ok, value
lazy from std.files import Held
lazy from std.network import Connection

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
from librarian.shell.project_jobs import Offers, launched
from librarian.shell.project_protocol import (
    PENDING_REPOSITORY,
    Attachment,
    Ready,
    Worker,
    heard,
    said,
)
from librarian.shell.runtime import run
lazy from librarian.shell.interfaces.project.transport import Server
lazy from librarian.shell.process_environment import EnvironmentVariables
lazy from librarian.shell.project_protocol import Failure

_ARRIVAL: Final = 30
_LOCKED: Final = 2
_AT_ONCE: Final = 1000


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


@stateful
class _Connection:
    offers: Offers
    environment: EnvironmentVariables
    schedule: Callable[[GraphPreparation], Task[None]]

    def application(self, start: Path) -> Librarian | None:
        opened = Librarian.at(start, environment=self.environment)
        if opened is None:
            return None
        worker = ClaimWorker(
            launch=partial(launched, offers=self.offers),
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


@effect
async def _serve(
    there: Connection,
    *,
    attachment: Attachment,
    offers: Offers,
) -> Ok[None]:
    session = copy_context()
    async with TaskGroup() as group:

        def schedule(job: GraphPreparation) -> Task[None]:
            return group.create_task(job.execute(), context=session.copy())

        connection = _Connection(
            offers=offers,
            environment=FrozenOrderedDict.of_pairs(_settings(attachment)),
            schedule=schedule,
        )
        try:
            await connection.server(attachment).run_stdio_async(there)
        finally:
            group.cancel()
    return Ok(None)


@effect
async def _parked(there: Connection, *, offers: Offers) -> Ok[None]:
    return Ok(await offers.held(there))


@final
class _Host:
    def __init__(self) -> None:
        self._sessions: Final = dict[str, Offers]()
        self._ended: Final = Event()

    @contextmanager
    def _session(self, key: str) -> Generator[Offers]:
        offers = self._sessions.setdefault(key, Offers())
        try:
            yield offers
        finally:
            _ = self._sessions.pop(key)
            offers.close()
            self._leave_when_empty()

    def _leave_when_empty(self) -> None:
        if not self._sessions:
            self._ended.set()

    @do
    def talk(self, there: Connection) -> Steps[None, Failure, Scope]:
        match hello := (yield from heard(there)):
            case Attachment(key=key):
                offers = yield from entered(
                    partial(self._session, key), catching=OSError
                )
                _ = yield from Ready() >> said >> there.wire
                yield from _serve(there, attachment=hello, offers=offers)
            case Worker(key=key) if offers := self._sessions.get(key):
                _ = yield from Ready() >> said >> there.wire
                yield from _parked(there, offers=offers)
            case _:
                pass

    async def left(self) -> None:
        async with TaskGroup() as group:

            async def arrival() -> None:
                await sleep(_ARRIVAL)
                self._leave_when_empty()

            _ = group.create_task(arrival())
            _ = await self._ended.wait()
            group.cancel()


@effect
async def _left(host: _Host) -> Ok[None]:
    return Ok(await host.left())


@do
def hosted(at: Unix) -> Steps[None, OSError | Held | TimedOut, Scope]:
    listener = yield from (at >> waiting(listening)).limited(seconds=_LOCKED)
    host = _Host()
    accept = accepting(host.talk, at_once=_AT_ONCE)
    _ = yield from (listener >> accept).forked()
    yield from _left(host)


@effect
async def _project(at: Unix) -> Ok[int]:
    with project_graphs():
        match await hosted(at):
            case Ok() | Err(TimedOut()):
                return Ok(0)
            case failure:
                raise RuntimeError(failure.error)


def main() -> int:
    _, name = argv
    return value(_project(Unix(path=Path(name))) > run)
