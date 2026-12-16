from dataclasses import field
from pathlib import Path
from time import time
from typing import Final, assert_never, final
lazy from collections.abc import Callable, Iterator

from pydantic import TypeAdapter
from std.record import record, stateful

from librarian.core.agents import Named, Session, Subagent
from librarian.core.holds import AgentName
from librarian.core.writes import Caller
from librarian.shell.infrastructure.shared.database import (
    connect,
    fetch,
    first,
    transaction,
)
from librarian.shell.wire import Listed
lazy from librarian.core.agents import Identity, SessionId, ToolUseId
lazy from librarian.shell.process_environment import EnvironmentVariables

STATE_ENV: Final = "XDG_STATE_HOME"
STATE_DEFAULT: Final = Path(".local", "state")
CALLERS_DATABASE: Final = Path("librarian", "callers.db")
CALLER_TTL: Final = 3600.0
SCHEMA: Final = """
CREATE TABLE IF NOT EXISTS callers (
    tool_use_id TEXT PRIMARY KEY,
    session     TEXT,
    agent       TEXT,
    cwd         TEXT,
    recorded_at REAL
);
"""


def callers_path(environment: EnvironmentVariables) -> Path:
    state = environment.get(STATE_ENV)
    root = Path(state) if state else Path.home() / STATE_DEFAULT
    return root / CALLERS_DATABASE


@final
@record
class Columns:
    session: str | None
    agent: str | None


def _columns(agent: Identity) -> Columns:
    match agent:
        case Named(name=name):
            return Columns(session=None, agent=name)
        case Session(id=session):
            return Columns(session=session, agent=None)
        case Subagent(session=session, agent=subagent):
            return Columns(session=session, agent=subagent)
        case _:
            assert_never(agent)


@final
@record
class CallerRow:
    tool_use_id: ToolUseId
    session: SessionId | None
    agent: str | None
    cwd: str

    @property
    def recorded(self) -> Caller | None:
        match self.session, self.agent:
            case None, str() as name:
                agent = Named(name=AgentName(name))
            case str() as session, None:
                agent = Session(id=session)
            case str() as session, str() as subagent:
                agent = Subagent(session=session, agent=subagent)
            case _:
                return None
        return Caller(tool_use=self.tool_use_id, cwd=self.cwd, agent=agent)


type CallerRows = Listed[CallerRow]
CALLERS: Final = TypeAdapter[CallerRows](CallerRows)


@final
@stateful
class CallerStore:
    path: Path
    clock: Callable[[], float] = field(default=time)

    def __post_init__(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with connect(self.path) as db:
            _ = db.executescript(SCHEMA)

    def record_caller(self, caller: Caller) -> None:
        now = self.clock()
        columns = _columns(caller.agent)
        with transaction(self.path) as db:
            _ = db.execute(
                "DELETE FROM callers WHERE recorded_at <= ?",
                (now - CALLER_TTL,),
            )
            _ = db.execute(
                "INSERT OR REPLACE INTO callers VALUES (?, ?, ?, ?, ?)",
                (
                    caller.tool_use,
                    columns.session,
                    columns.agent,
                    caller.cwd,
                    now,
                ),
            )

    def caller(self, tool_use: ToolUseId) -> Caller | None:
        with transaction(self.path) as db:
            found = first(
                db,
                adapter=CALLERS,
                sql="DELETE FROM callers WHERE tool_use_id = ? AND recorded_at > ? RETURNING tool_use_id, session, agent, cwd",
                parameters=(tool_use, self.clock() - CALLER_TTL),
            )
            return found.recorded if found is not None else None

    def recent(self, session: SessionId) -> Iterator[Caller]:
        with connect(self.path) as db:
            found = fetch(
                db,
                adapter=CALLERS,
                sql="SELECT tool_use_id, session, agent, cwd FROM callers WHERE session = ? AND recorded_at > ? ORDER BY recorded_at DESC",
                parameters=(session, self.clock() - CALLER_TTL),
            )
        return (caller for row in found if (caller := row.recorded) is not None)
