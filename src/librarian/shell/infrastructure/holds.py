from dataclasses import field
from sqlite3 import OperationalError
from time import time
from typing import Annotated, Final, Literal, assert_never, final
lazy from collections.abc import Callable, Iterator
lazy from pathlib import Path
lazy from sqlite3 import Connection

from pydantic import Field, PlainValidator, TypeAdapter
from std.collections import FrozenList, FrozenOrderedSet
from std.record import record, stateful
from std.result import Ok, catching

from librarian.core.agents import Named, Session, Subagent, name_of
from librarian.core.claims import (
    DEFAULT_MAX_PER_AGENT,
    DEFAULT_TTL,
    ClaimResult,
    Edit,
    Held,
    Module,
    Reading,
    Terms,
)
from librarian.core.holds import Aspect
from librarian.core.notices import Notice
from librarian.core.settings import Setting
from librarian.core.tree import classify
from librarian.shell.infrastructure.shared.database import (
    Parameters,
    execute_schema,
    fetch,
    first,
    transaction,
)
from librarian.shell.wire import (
    Listed,
    WireIntent,
    WireKeyPath,
    WirePath,
    WireSymbol,
    wire_intent,
    wire_symbol,
)
lazy from librarian.core.agents import Identity, SessionId
lazy from librarian.core.claims import ClaimPlan, Target
lazy from librarian.core.holds import AgentName, Commit, HoldId, WorktreeRoot
lazy from librarian.core.keys import Key
lazy from librarian.core.notices import Drift

SCHEMA_VERSION: Final = "11"
SCHEMA: Final = """
CREATE TABLE IF NOT EXISTS hold_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS holds (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    agent       TEXT NOT NULL,
    holder      TEXT NOT NULL,
    terms       TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    base        TEXT,
    worktree    TEXT NOT NULL,
    created_at  REAL NOT NULL,
    expires_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS holds_agent ON holds(agent);
CREATE TABLE IF NOT EXISTS notices (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    hold       INTEGER NOT NULL,
    agent      TEXT NOT NULL,
    message    TEXT NOT NULL,
    created_at REAL NOT NULL
);
"""
DROP: Final = """
DROP TABLE IF EXISTS leases;
DROP TABLE IF EXISTS holds;
DROP TABLE IF EXISTS notices;
DROP TABLE IF EXISTS callers;
"""


@final
@record
class WireModule:
    path: WirePath


@final
@record
class WireSetting:
    file: WirePath
    key: WireKeyPath


type WireTarget = WireSymbol | WireModule | WireSetting


def _target(target: WireTarget) -> Target:
    match target:
        case WireModule(path=path):
            return Module(path=path)
        case WireSetting(file=file, key=key):
            return Setting(file=classify(file), path=key)
        case symbol:
            return symbol.symbol


def _wire_target(target: Target) -> WireTarget:
    match target:
        case Module(path=path):
            return WireModule(path=path)
        case Setting(file=file, path=key):
            return WireSetting(file=file.path, key=key)
        case symbol:
            return wire_symbol(symbol)


@final
@record
class WireEdit:
    target: WireTarget
    aspect: Aspect


@final
@record
class WireReading:
    target: WireTarget
    aspect: Aspect


@final
@record
class WireTerms:
    edits: Listed[WireEdit]
    reads: Listed[WireReading]
    intent: WireIntent

    @property
    def terms(self) -> Terms:
        return Terms(
            edits=FrozenOrderedSet(
                Edit(target=_target(edit.target), aspect=edit.aspect)
                for edit in self.edits
            ),
            reads=FrozenList(
                Reading(target=_target(reading.target), aspect=reading.aspect)
                for reading in self.reads
            ),
            intent=self.intent.intent,
        )


def _wire_terms(terms: Terms) -> WireTerms:
    return WireTerms(
        edits=FrozenList(
            WireEdit(target=_wire_target(edit.target), aspect=edit.aspect)
            for edit in terms.edits
        ),
        reads=FrozenList(
            WireReading(
                target=_wire_target(reading.target), aspect=reading.aspect
            )
            for reading in terms.reads
        ),
        intent=wire_intent(terms.intent),
    )


@final
@record
class WireNamed:
    kind: Literal["named"]
    name: AgentName
    session: SessionId | None = None

    @property
    def identity(self) -> Named:
        return Named(name=self.name, session=self.session)


@final
@record
class WireSession:
    kind: Literal["session"]
    id: SessionId

    @property
    def identity(self) -> Session:
        return Session(id=self.id)


@final
@record
class WireSubagent:
    kind: Literal["subagent"]
    session: SessionId
    agent: str

    @property
    def identity(self) -> Subagent:
        return Subagent(session=self.session, agent=self.agent)


type WireIdentity = Annotated[
    WireNamed | WireSession | WireSubagent, Field(discriminator="kind")
]


def wire_identity(agent: Identity) -> WireNamed | WireSession | WireSubagent:
    match agent:
        case Named(name=name, session=session):
            return WireNamed(kind="named", name=name, session=session)
        case Session(id=session):
            return WireSession(kind="session", id=session)
        case Subagent(session=session, agent=subagent):
            return WireSubagent(
                kind="subagent", session=session, agent=subagent
            )
        case _:
            assert_never(agent)


IDENTITY: Final = TypeAdapter[WireIdentity](WireIdentity)
TERMS: Final = TypeAdapter(WireTerms)


type StoredIdentity = Annotated[
    WireIdentity,
    PlainValidator(IDENTITY.validate_json, json_schema_input_type=str),
]
type StoredTerms = Annotated[
    WireTerms, PlainValidator(TERMS.validate_json, json_schema_input_type=str)
]


@final
@record
class HeldRow:
    id: HoldId
    holder: StoredIdentity
    terms: StoredTerms
    fingerprint: Key
    base: Commit | None
    worktree: WorktreeRoot
    expires_at: float

    @property
    def held(self) -> Held:
        return Held(
            id=self.id,
            holder=self.holder.identity,
            terms=self.terms.terms,
            fingerprint=self.fingerprint,
            base=self.base,
            worktree=self.worktree,
            expires_at=self.expires_at,
        )


type HeldRows = Listed[HeldRow]
HOLDS: Final = TypeAdapter[HeldRows](HeldRows)
type NoticeRows = Listed[Notice]
NOTICES: Final = TypeAdapter[NoticeRows](NoticeRows)


def _holder(agent: Identity) -> str:
    return IDENTITY.dump_json(wire_identity(agent)).decode()


@final
@record
class MetaValue:
    value: str


type MetaRows = Listed[MetaValue]
META: Final = TypeAdapter[MetaRows](MetaRows)


def _holds(
    db: Connection, *, sql: str, parameters: Parameters = ()
) -> Iterator[Held]:
    return (
        row.held
        for row in fetch(db, adapter=HOLDS, sql=sql, parameters=parameters)
    )


@catching(OperationalError)
def _schema(db: Connection) -> MetaValue | None:
    return first(
        db,
        adapter=META,
        sql="SELECT value FROM hold_meta WHERE key = 'schema'",
    )


def _version(db: Connection) -> str | None:
    match _schema(db):
        case Ok(MetaValue(value=value)):
            return value
        case _:
            return None


def _purge(db: Connection, *, now: float) -> None:
    _ = db.execute("DELETE FROM holds WHERE expires_at <= ?", (now,))
    _ = db.execute(
        "DELETE FROM notices WHERE hold NOT IN (SELECT id FROM holds)"
    )


def _terms(terms: Terms) -> str:
    return TERMS.dump_json(_wire_terms(terms)).decode()


def _revise(db: Connection, *, old: Held, new: Held | None) -> bool:
    match new:
        case None:
            _ = db.execute("DELETE FROM holds WHERE id = ?", (old.id,))
            return True
        case _ if new != old:
            _ = db.execute(
                "UPDATE holds SET terms = ?, fingerprint = ? WHERE id = ?",
                (_terms(new.terms), new.fingerprint, old.id),
            )
            return True
        case _:
            return False


@final
@stateful
class HoldStore:
    path: Path
    ttl: float = DEFAULT_TTL
    max_per_agent: int = DEFAULT_MAX_PER_AGENT
    clock: Callable[[], float] = field(default=time)

    def __post_init__(self) -> None:
        with transaction(self.path) as db:
            if _version(db) == SCHEMA_VERSION:
                return
            execute_schema(db, DROP + SCHEMA)
            _ = db.execute(
                "INSERT OR REPLACE INTO hold_meta VALUES ('schema', ?)",
                (SCHEMA_VERSION,),
            )

    def claim(
        self,
        agent: Identity,
        *,
        plan: Callable[[FrozenList[Held], int], ClaimPlan],
        base: Commit | None,
        worktree: WorktreeRoot,
    ) -> ClaimResult:
        now = self.clock()
        with transaction(self.path) as db:
            _purge(db, now=now)
            live = _holds(
                db,
                sql="SELECT id, holder, terms, fingerprint, base, worktree, expires_at FROM holds",
            )
            planned = plan(FrozenList(live), self.max_per_agent)
            match planned.grant:
                case None:
                    return ClaimResult(
                        granted=FrozenList(),
                        conflicts=planned.conflicts,
                        error=planned.error,
                    )
                case grant:
                    granted = _holds(
                        db,
                        sql="INSERT INTO holds(agent, holder, terms, fingerprint, base, worktree, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id, holder, terms, fingerprint, base, worktree, expires_at",
                        parameters=(
                            name_of(agent),
                            _holder(agent),
                            _terms(grant.terms),
                            grant.fingerprint,
                            base,
                            worktree,
                            now,
                            now + self.ttl,
                        ),
                    )
                    return ClaimResult(
                        granted=FrozenList(granted),
                        conflicts=FrozenList(),
                        error=None,
                    )

    def renew(
        self, agent: AgentName, *, renewable: Callable[[Held], bool]
    ) -> int:
        now = self.clock()
        with transaction(self.path) as db:
            _purge(db, now=now)
            mine = _holds(
                db,
                sql="SELECT id, holder, terms, fingerprint, base, worktree, expires_at FROM holds WHERE agent = ?",
                parameters=(agent,),
            )
            extended = FrozenList(held.id for held in mine if renewable(held))
            _ = db.executemany(
                "UPDATE holds SET expires_at = ? WHERE id = ?",
                ((now + self.ttl, hold) for hold in extended),
            )
            return len(extended)

    def release(
        self, agent: AgentName, *, revise: Callable[[Held], Held | None]
    ) -> int:
        with transaction(self.path) as db:
            _purge(db, now=self.clock())
            mine = _holds(
                db,
                sql="SELECT id, holder, terms, fingerprint, base, worktree, expires_at FROM holds WHERE agent = ?",
                parameters=(agent,),
            )
            return sum(_revise(db, old=held, new=revise(held)) for held in mine)

    def holds_for(self, agent: AgentName) -> FrozenList[Held]:
        with transaction(self.path) as db:
            _purge(db, now=self.clock())
            return FrozenList(
                _holds(
                    db,
                    sql="SELECT id, holder, terms, fingerprint, base, worktree, expires_at FROM holds WHERE agent = ? ORDER BY id",
                    parameters=(agent,),
                )
            )

    def active(self) -> FrozenList[Held]:
        with transaction(self.path) as db:
            _purge(db, now=self.clock())
            return FrozenList(
                _holds(
                    db,
                    sql="SELECT id, holder, terms, fingerprint, base, worktree, expires_at FROM holds ORDER BY agent, id",
                )
            )

    def drift(self, plan: Callable[[FrozenList[Held]], Drift]) -> int:
        now = self.clock()
        with transaction(self.path) as db:
            _purge(db, now=now)
            found = plan(
                FrozenList(
                    _holds(
                        db,
                        sql="SELECT id, holder, terms, fingerprint, base, worktree, expires_at FROM holds",
                    )
                )
            )
            _ = db.executemany(
                "INSERT INTO notices(hold, agent, message, created_at) VALUES (?, ?, ?, ?)",
                (
                    (message.hold, message.agent, message.text, now)
                    for message in found.messages
                ),
            )
            _ = db.executemany(
                "UPDATE holds SET fingerprint = ?, base = ? WHERE id = ?",
                (
                    (rebased.fingerprint, rebased.base, rebased.hold)
                    for rebased in found.rebased
                ),
            )
            return len(found.messages)

    def notices(self, agent: AgentName) -> FrozenList[Notice]:
        with transaction(self.path) as db:
            found = fetch(
                db,
                adapter=NOTICES,
                sql="SELECT id, hold, agent, message FROM notices WHERE agent = ? ORDER BY id",
                parameters=(agent,),
            )
            _ = db.execute("DELETE FROM notices WHERE agent = ?", (agent,))
            return found
