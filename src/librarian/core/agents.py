from typing import Final, NewType, assert_never, final

from std.record import record

from librarian.core.holds import AgentName

AGENT_ENV: Final = "LIBRARIAN_AGENT"
SESSION_ENV: Final = "CLAUDE_CODE_SESSION_ID"

SessionId = NewType("SessionId", str)
ToolUseId = NewType("ToolUseId", str)


@final
@record
class Named:
    name: AgentName
    session: SessionId | None = None


@final
@record
class Session:
    id: SessionId


@final
@record
class Subagent:
    session: SessionId
    agent: str


type Committer = Named | Session
type Identity = Named | Session | Subagent


def committer(*, named: str | None, session: str | None) -> Committer | None:
    if named:
        return Named(name=AgentName(named))
    if session:
        return Session(id=SessionId(session))
    return None


def identity(
    *,
    named: str | None,
    session: str | None,
    agent: str | None,
) -> Identity | None:
    match committer(named=named, session=session):
        case Session(id=found) if agent:
            return Subagent(session=found, agent=agent)
        case found:
            return found


def session_of(agent: Identity) -> SessionId | None:
    match agent:
        case (
            Session(id=session)
            | Subagent(session=session)
            | Named(session=session)
        ):
            return session
        case _:
            assert_never(agent)


def name_of(agent: Identity) -> AgentName:
    match agent:
        case Named(name=name):
            return name
        case Session(id=session):
            return AgentName(session)
        case Subagent(session=session, agent=subagent):
            return AgentName(f"{session}/{subagent}")
        case _:
            assert_never(agent)
