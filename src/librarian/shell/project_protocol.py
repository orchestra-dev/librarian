from contextlib import ExitStack, contextmanager
from os import close, geteuid
from pathlib import Path
from socket import (
    CMSG_LEN,
    MSG_CMSG_CLOEXEC,
    MSG_CTRUNC,
    MSG_TRUNC,
    SCM_RIGHTS,
    SO_PEERCRED,
    SOL_SOCKET,
    send_fds,
    socket,
)
from struct import Struct
from sys import byteorder
from typing import Final, final
lazy from collections.abc import Generator, Iterable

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


def accepted(pair: tuple[socket, object]) -> socket:
    channel, _address = pair
    return channel


def _same_user(fields: Iterable[object]) -> bool:
    _pid, uid, _gid = fields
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
