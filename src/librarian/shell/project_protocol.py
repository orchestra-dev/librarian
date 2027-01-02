from pathlib import Path
from typing import Final

from std.codec import Json, decode, encode
from std.collections import FrozenList
from std.consumers import taken
from std.effect import Scope, Steps, do
from std.network import Connection, connected
from std.record import record
from std.result import Err
from std.schema import Malformed
from std.stream import step
lazy from std.network import Unix

from librarian.core.index_request import Analysis

PENDING_REPOSITORY: Final = "LIBRARIAN_PENDING_CLAIM_GIT_DIR"
CLOSED: Final = "The other side closed the project connection"


@record
class Attachment:
    key: str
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


@record
class Worker:
    key: str


@record
class Ready:
    pass


@record
class Output:
    line: str


@record
class Exit:
    status: int


type Message = Attachment | Worker | Ready | Analysis | Output | Exit
type Failure = OSError | Malformed

MESSAGE: Final = Json(Message)


@step
def ended(text: str) -> str:
    return f"{text}\n"


said: Final = encode(MESSAGE) >> ended


@do
def heard(there: Connection) -> Steps[Message, Failure]:
    match (yield from there.lines ^ taken(1) ^ FrozenList):
        case [line]:
            message = yield from line >> decode(MESSAGE)
            return message
        case _:
            closed = yield from Err(ConnectionError(CLOSED))
            return closed


@do
def joined(
    at: Unix,
    *,
    hello: Attachment | Worker,
) -> Steps[Connection, Failure, Scope]:
    there = yield from at >> connected
    _ = yield from hello >> said >> there.wire
    _ = yield from heard(there)
    return there
