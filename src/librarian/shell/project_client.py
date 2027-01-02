from asyncio import TaskGroup, get_running_loop, timeout
from errno import EADDRINUSE
from functools import partial
from hashlib import sha256
from os import defpath, devnull, fsencode, fstat, geteuid, read, write
from pathlib import Path
from secrets import token_hex
from select import PIPE_BUF
from socket import AF_UNIX, SOCK_SEQPACKET, socket, socketpair
from stat import S_ISFIFO, S_ISSOCK
from sys import executable
from typing import Final
lazy from asyncio import Task

from anyio import wait_readable, wait_writable
from std import blocking, effect
from std.collections import FrozenList, FrozenOrderedDict
from std.command import Argv, detached, executed
from std.result import Err, Ok, catching, raised, value

from librarian.core.agents import AGENT_ENV, SESSION_ENV
from librarian.shell.project_jobs import accept_jobs
from librarian.shell.project_protocol import (
    ATTACH,
    BOOT,
    INVALID,
    PENDING_REPOSITORY,
    STARTED,
    Attachment,
    accepted,
    checked_peer,
    readable,
    send,
)
from librarian.shell.runtime import run
lazy from librarian.shell.process_environment import ProcessEnvironment

HOST: Final = "librarian.shell.interfaces.project"
SYSTEMD: Final = "/usr/bin/systemd-run"
_OPEN: Final = catching(ConnectionRefusedError)(socket.connect)
_BIND: Final = catching(OSError)(socket.bind)
_RECV: Final = catching(ConnectionResetError)(socket.recv)


def _path(name: str | None) -> str | None:
    return str(Path(name).absolute()) if name else name


def attachment(start: Path, environment: ProcessEnvironment) -> Attachment:
    return Attachment(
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


async def project_address(session: Attachment) -> bytes:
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
    return f"\0librarian-{geteuid()}-{name.hexdigest()}".encode()


async def _launch(activation: str) -> None:
    direct = FrozenList(executable, "-I", "-B", "-m", HOST, activation)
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


async def _activate(listener: socket) -> None:
    with socket(AF_UNIX, SOCK_SEQPACKET) as start:
        name = b"\0librarian-start-" + token_hex(16).encode()
        start.bind(name)
        start.listen(1)
        await _launch(name.hex())
        _ = raised(await readable(start))
        with accepted(start.accept()) as host:
            checked_peer(host)
            send(host, STARTED.decode(), schema=BOOT, peer=listener)


async def _open(channel: socket, address: bytes) -> None:
    while isinstance(_OPEN(channel, address), Err):
        with socket(AF_UNIX, SOCK_SEQPACKET) as listener:
            match _BIND(listener, address):
                case Err(error) if error.errno == EADDRINUSE:
                    continue
                case Err(error):
                    raise error
                case _:
                    listener.listen()
                    channel.connect(address)
                    await _activate(listener)
                    return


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


async def _input(wire: socket) -> None:
    while block := await _read_input():
        await get_running_loop().sock_sendall(wire, block)


async def _write_output(chunk: bytes) -> int:
    if _pollable(fstat(1).st_mode):
        return raised(await _delivered(chunk))
    deliver = partial(write, 1, chunk)
    return value(await blocking.call(deliver))


async def _output(wire: socket) -> None:
    while block := await get_running_loop().sock_recv(wire, 65536):
        for offset in range(0, len(block), PIPE_BUF):
            chunk = block[offset : offset + PIPE_BUF]
            if await _write_output(chunk) != len(chunk):
                raise ConnectionError(INVALID)


async def _relay(channel: socket, session: Attachment) -> None:
    wire, remote = socketpair()
    with wire:
        with remote:
            send(channel, session, schema=ATTACH, peer=remote)
        wire.settimeout(0.0)
        async with TaskGroup() as group:

            def stop(_task: Task[None]) -> None:
                group.cancel()

            for task in (_input(wire), _output(wire), accept_jobs(channel)):
                future = group.create_task(task)
                future.add_done_callback(stop)


@effect.effect
async def _connected(session: Attachment) -> Ok[int]:
    address = await project_address(session)
    for _ in range(2):
        with socket(AF_UNIX, SOCK_SEQPACKET) as channel:
            async with timeout(30):
                await _open(channel, address)
                checked_peer(channel)
                _ = raised(await readable(channel))
                ready = _RECV(channel, len(STARTED) + 1)
            if ready == Ok(STARTED):
                await _relay(channel, session)
                return Ok(0)
    raise ConnectionError(INVALID)


def connect(start: Path, *, environment: ProcessEnvironment) -> int:
    session = attachment(start.absolute(), environment)
    return value(_connected(session) > run)
