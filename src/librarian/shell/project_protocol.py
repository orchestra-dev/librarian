from contextlib import ExitStack, contextmanager
from os import close, geteuid
from pathlib import Path
from socket import (
    AF_UNIX,
    CMSG_LEN,
    MSG_CMSG_CLOEXEC,
    MSG_CTRUNC,
    MSG_TRUNC,
    SCM_RIGHTS,
    SO_PEERCRED,
    SOCK_SEQPACKET,
    SOCK_STREAM,
    SOL_SOCKET,
    fromfd,
    send_fds,
    socket,
)
from struct import Struct
from sys import byteorder
from typing import Final, final
lazy from collections.abc import Generator, Iterable

from anyio import wait_readable
from std import effect
from std.codec import Json, Utf8
from std.record import record
from std.result import Ok, raised
lazy from std.codec import Codec

from librarian.core.index_request import Analysis

PENDING_REPOSITORY: Final = "LIBRARIAN_PENDING_CLAIM_GIT_DIR"
STARTED: Final = b"connected"
PEER: Final = Struct("iII")
FD_SIZE: Final = 4
MAX_PACKET: Final = 65536
INVALID: Final = "Incomplete local project connection"
WRONG_USER: Final = "The project connection requires the same user"


@final
@record
class Attachment:
    start: Path
    agent: str | None
    session: str | None
    state: str | None
    cache: str | None
    ceiling: str | None
    database: str | None
    index: str | None
    search: str
    pending_repository: str | None


@final
@record
class Output:
    line: str


@final
@record
class Exit:
    status: int


BOOT: Final = Json(str, preserve_type=False)
ATTACH: Final = Json(Attachment, preserve_type=False)
ANALYZE: Final = Json(Analysis, preserve_type=False)
RESULT: Final = Json(Output | Exit, preserve_type=False)


@effect.catching(OSError)
async def readable(source: socket) -> socket:
    await wait_readable(source)
    return source


def accepted(pair: tuple[socket, object]) -> socket:
    channel, _ = pair
    return channel


def _same_user(fields: Iterable[object]) -> bool:
    _, uid, _ = fields
    return uid == geteuid()


def checked_peer(channel: socket) -> None:
    caller = channel.getsockopt(SOL_SOCKET, SO_PEERCRED, PEER.size)
    if not _same_user(PEER.unpack(caller)):
        raise PermissionError(WRONG_USER)


def decoded[T](data: bytes, *, schema: Codec[str, T]) -> T | None:
    match Utf8.parse(data):
        case Ok(text):
            match schema.parse(text):
                case Ok(packet):
                    return packet
                case _:
                    return None
        case _:
            return None


def send[T](
    channel: socket,
    payload: T,
    *,
    schema: Codec[str, T],
    peer: socket,
) -> None:
    data = raised(schema.render(payload)).encode()
    if len(data) > MAX_PACKET or send_fds(
        channel, (data,), (peer.fileno(),)
    ) != len(data):
        raise ConnectionError(INVALID)


@contextmanager
def receive[T](
    channel: socket,
    *,
    schema: Codec[str, T],
) -> Generator[tuple[T, int] | None]:
    data, controls, flags = channel.recvmsg(
        MAX_PACKET, CMSG_LEN(FD_SIZE), MSG_CMSG_CLOEXEC
    )[:3]
    if not data and not controls:
        yield None
        return
    match controls:
        case [(level, kind, packed)] if (
            level == SOL_SOCKET
            and kind == SCM_RIGHTS
            and len(packed) == FD_SIZE
        ):
            descriptor = int.from_bytes(
                packed, byteorder=byteorder, signed=True
            )
        case _:
            raise ConnectionError(INVALID)
    with ExitStack() as cleanup:
        _ = cleanup.callback(close, descriptor)
        if flags & (MSG_TRUNC | MSG_CTRUNC):
            raise ConnectionError(INVALID)
        payload = decoded(data, schema=schema)
        if payload is None:
            raise ConnectionError(INVALID)
        yield payload, descriptor


@effect.catching(OSError)
async def activated(name: str) -> socket:
    with socket(AF_UNIX, SOCK_SEQPACKET) as start:
        start.connect(bytes.fromhex(name))
        checked_peer(start)
        await wait_readable(start)
        with receive(start, schema=BOOT) as packet:
            match packet:
                case (ready, descriptor) if ready == STARTED.decode():
                    return fromfd(descriptor, AF_UNIX, SOCK_SEQPACKET)
                case _:
                    raise ConnectionError(INVALID)


@effect.catching(OSError)
async def attached(channel: socket) -> tuple[Attachment, socket] | None:
    await wait_readable(channel)
    with receive(channel, schema=ATTACH) as packet:
        if packet is None:
            return None
        attachment, descriptor = packet
        return attachment, fromfd(descriptor, AF_UNIX, SOCK_STREAM)
