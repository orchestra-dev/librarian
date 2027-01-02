from asyncio import TaskGroup
from functools import partial
from hashlib import sha256
from os import (
    W_OK,
    access,
    defpath,
    devnull,
    fsencode,
    fstat,
    geteuid,
    read,
    write,
)
from pathlib import Path
from secrets import token_hex
from select import PIPE_BUF
from stat import S_IRWXU, S_ISFIFO, S_ISSOCK
from sys import executable
from typing import Final, Never
lazy from asyncio import Task

from anyio import wait_readable, wait_writable
from std import blocking, effect
from std.capabilities import retry
from std.collections import FrozenList, FrozenOrderedDict
from std.command import Argv, detached, executed
from std.effect import (
    Effect,
    Environment,
    Scope,
    Steps,
    TimedOut,
    do,
    settled,
)
from std.files import ensured_directory
from std.network import Unix
from std.result import Err, raised, value
from std.schedule import Spaced
from std.stream import Pipeline
lazy from std.network import Connection

from librarian.core.agents import AGENT_ENV, SESSION_ENV
from librarian.shell.project_jobs import accept_jobs
from librarian.shell.project_protocol import (
    CLOSED,
    PENDING_REPOSITORY,
    Attachment,
    joined,
)
from librarian.shell.runtime import run
lazy from librarian.shell.process_environment import ProcessEnvironment
lazy from librarian.shell.project_protocol import Failure

HOST: Final = "librarian.shell.interfaces.project"
SYSTEMD: Final = "/usr/bin/systemd-run"
_RUNTIME: Final = Path("/run/user")
_LIMIT: Final = 30
_NAME: Final = 32


def _path(name: str | None) -> str | None:
    return str(Path(name).absolute()) if name else name


def attachment(start: Path, environment: ProcessEnvironment) -> Attachment:
    return Attachment(
        key=token_hex(16),
        start=start,
        agent=environment.get(AGENT_ENV),
        session=environment.get(SESSION_ENV),
        state=_path(environment.get("XDG_STATE_HOME")),
        cache=_path(environment.get("XDG_CACHE_HOME")),
        ceiling=environment.get("GIT_CEILING_DIRECTORIES"),
        database=_path(environment.get("LIBRARIAN_DB")),
        index=_path(environment.get("LIBRARIAN_SCIP")),
        search=environment.get("PATH") or "",
        pending_repository=environment.get(PENDING_REPOSITORY),
    )


_allowed: Final = blocking.step(access)
_mode_set: Final = blocking.step(catching=OSError)(Path.chmod)


@do
def _shared_folder() -> Steps[Path, Never]:
    runtime = _RUNTIME / str(geteuid())
    writable = yield from runtime >> _allowed(mode=W_OK)
    return (
        runtime / "librarian"
        if writable
        else Path.home() / ".cache" / "librarian" / "hosts"
    )


@do
def private_folder(folder: Path) -> Steps[Path, OSError]:
    _ = yield from folder >> ensured_directory
    _ = yield from folder >> _mode_set(mode=S_IRWXU)
    return folder


@effect.catching(OSError)
async def project_address(session: Attachment) -> Unix:
    command = (
        "git",
        "-C",
        str(session.start),
        "rev-parse",
        "--path-format=absolute",
        "--git-common-dir",
    )
    default = FrozenOrderedDict.of({"PATH": defpath})
    env = (
        default
        | FrozenOrderedDict.of({"GIT_CEILING_DIRECTORIES": session.ceiling})
        if session.ceiling
        else default
    )
    found = raised(await (Argv(*command) >> executed(env=env)))
    repository = (
        found.stdout.removesuffix(b"\n")
        if not found.status
        else fsencode(session.start)
    )
    cgroup = Path("/proc/self/cgroup")
    content = value(await blocking.call(cgroup.read_bytes))
    group = content.strip()
    parent, _, scope = group.rpartition(b"/")
    resource = parent if scope.endswith(b".scope") else group
    name = sha256()
    for field in (
        repository,
        fsencode(executable),
        fsencode(Path.home()),
        resource,
    ):
        name.update(field)
        name.update(b"\0")
    shared = value(await _shared_folder())
    folder = raised(await private_folder(shared))
    return Unix(path=folder / name.hexdigest()[:_NAME])


@effect.catching(OSError)
async def _launch(at: Unix) -> Unix:
    direct = FrozenList(executable, "-I", "-B", "-m", HOST, str(at.path))
    scope = FrozenList(
        SYSTEMD,
        "--user",
        "--scope",
        "--slice-inherit",
        "--quiet",
        "--collect",
        "--",
    )
    home = Path.home()
    env = FrozenOrderedDict.of({
        "PATH": defpath,
        "HOME": str(home),
        "LANG": "C.UTF-8",
    })
    runtime = Path(f"/run/user/{geteuid()}")
    api = runtime / "systemd/private"
    manager = Path(SYSTEMD)
    if value(await blocking.call(api.is_socket)) and value(
        await blocking.call(manager.is_file)
    ):
        command = scope + direct
        variables = env | FrozenOrderedDict.of({
            "XDG_RUNTIME_DIR": str(runtime)
        })
    else:
        command = direct
        variables = env
    launch = Argv(*command) >> detached(
        env=variables, cwd=home, log=Path(devnull)
    )
    raised(await launch)
    return at


@do
def opened(
    at: Unix,
    *,
    session: Attachment,
) -> Steps[Connection, Failure | TimedOut, Scope]:
    join = partial(joined, hello=session)
    answered = retry(on=OSError)[Spaced(seconds=0.02)](Pipeline(join))

    def started(error: OSError) -> Effect[Connection, Failure, Scope]:
        match error:
            case ConnectionError() | FileNotFoundError():
                return at >> Pipeline(_launch) >> answered
            case _:
                return settled(Err(error))

    joining = (join(at).on(OSError) | started).limited(seconds=_LIMIT)
    there = yield from joining
    return there


def _pollable(mode: int) -> bool:
    return S_ISFIFO(mode) or S_ISSOCK(mode)


@effect.catching(OSError)
async def _received(source: int) -> bytes:
    await wait_readable(source)
    return read(source, 65536)


@effect.catching(OSError)
async def _delivered(chunk: bytes) -> int:
    await wait_writable(1)
    return write(1, chunk)


async def _read_input() -> bytes:
    if _pollable(fstat(0).st_mode):
        return raised(await _received(0))
    receive = partial(read, 0, 65536)
    return value(await blocking.call(receive))


async def _input(there: Connection) -> None:
    while block := await _read_input():
        _ = raised(await (block >> there.wire))


async def _write_output(chunk: bytes) -> int:
    if _pollable(fstat(1).st_mode):
        return raised(await _delivered(chunk))
    deliver = partial(write, 1, chunk)
    return value(await blocking.call(deliver))


async def _output(there: Connection) -> None:
    async with there.pieces.subscribed() as pieces:
        async for piece in pieces:
            block = raised(piece)
            for offset in range(0, len(block), PIPE_BUF):
                chunk = block[offset : offset + PIPE_BUF]
                if await _write_output(chunk) != len(chunk):
                    raise ConnectionError(CLOSED)


@effect.catching(OSError)
async def _relay(there: Connection, *, at: Unix, key: str) -> None:
    async with TaskGroup() as group:

        def stop(_task: Task[None]) -> None:
            group.cancel()

        for task in (
            _input(there),
            _output(there),
            accept_jobs(at, key=key),
        ):
            future = group.create_task(task)
            future.add_done_callback(stop)


@do
def _connected(
    session: Attachment,
) -> Steps[int, Failure | TimedOut, Environment | Scope]:
    at = yield from project_address(session)
    there = yield from opened(at, session=session)
    yield from _relay(there, at=at, key=session.key)
    return 0


def connect(start: Path, *, environment: ProcessEnvironment) -> int:
    session = attachment(start.absolute(), environment)
    return raised(_connected(session) > run)
