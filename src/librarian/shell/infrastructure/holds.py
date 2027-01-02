from time import time
from typing import Final, Literal, assert_never, final
lazy from collections.abc import Callable, Iterator
lazy from pathlib import Path
lazy from sqlite3 import Connection

from std.codec import Json, Tags, json
from std.collections import FrozenList, FrozenOrderedSet
from std.effect import Steps, do
from std.record import field, record, stateful
from std.result import raised
lazy from std.effect import Effect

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
    Schema,
    fetch,
    transaction,
)
from librarian.shell.wire import (
    WireIntent,
    WireKeyPath,
    WirePath,
    WireSymbol,
    wire_intent,
    wire_symbol,
)
lazy from librarian.core.agents import AgentName, Identity, SessionId
lazy from librarian.core.claims import ClaimPlan, Target
lazy from librarian.core.holds import Commit, HoldId, WorktreeRoot
lazy from librarian.core.keys import Key
lazy from librarian.core.notices import Drift

WARNING: Final = "claim-warning/"
HELD: Final = """
SELECT id, holder, terms, fingerprint, base, worktree, expires_at,
       (SELECT value FROM hold_meta WHERE key = ? || holds.id) AS warning
FROM holds"""

SCHEMA: Final = Schema(
    version="11",
    read="SELECT value FROM hold_meta WHERE key = ?",
    write="INSERT OR REPLACE INTO hold_meta VALUES (?, ?)",
    reset="""
DROP TABLE IF EXISTS holds;
DROP TABLE IF EXISTS notices;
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
""",
)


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
    edits: FrozenList[WireEdit]
    reads: FrozenList[WireReading]
    intent: WireIntent

    @property
    def terms(self) -> Terms:
        return Terms(
            edits=FrozenOrderedSet.of(
                Edit(target=_target(edit.target), aspect=edit.aspect)
                for edit in self.edits
            ),
            reads=FrozenList.of(
                Reading(target=_target(reading.target), aspect=reading.aspect)
                for reading in self.reads
            ),
            intent=self.intent.intent,
        )


def _wire_terms(terms: Terms) -> WireTerms:
    return WireTerms(
        edits=FrozenList.of(
            WireEdit(target=_wire_target(edit.target), aspect=edit.aspect)
            for edit in terms.edits
        ),
        reads=FrozenList.of(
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


type WireIdentity = WireNamed | WireSession | WireSubagent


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


IDENTITY: Final = Json(WireIdentity, tags=Tags.OMITTED)
TERMS: Final = Json(WireTerms, tags=Tags.OMITTED)


type StoredIdentity = json.Text[WireIdentity]
type StoredTerms = json.Text[WireTerms]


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
    warning: str | None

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
            warning=self.warning,
        )


type HeldRows = FrozenList[HeldRow]
type NoticeRows = FrozenList[Notice]


def _holder(agent: Identity) -> str:
    wire = wire_identity(agent)
    return raised(IDENTITY.render(wire))


def _holds(
    db: Connection,
    *,
    sql: str,
    parameters: Parameters = (),
) -> Iterator[Held]:
    return (
        row.held
        for row in fetch(db, schema=HeldRows, sql=sql, parameters=parameters)
    )


def _purge(db: Connection, *, now: float) -> None:
    _ = db.execute("DELETE FROM holds WHERE expires_at <= ?", (now,))
    _ = db.execute(
        "DELETE FROM hold_meta WHERE key GLOB ? AND key NOT IN (SELECT ? || id FROM holds)",
        (f"{WARNING}*", WARNING),
    )
    _ = db.execute(
        "DELETE FROM notices WHERE hold NOT IN (SELECT id FROM holds)"
    )


def _terms(terms: Terms) -> str:
    wire = _wire_terms(terms)
    return raised(TERMS.render(wire))


def _revise(db: Connection, *, old: Held, new: Held | None) -> bool:
    match new:
        case None:
            _ = db.execute("DELETE FROM holds WHERE id = ?", (old.id,))
            if old.warning is not None:
                _ = db.execute(
                    "DELETE FROM hold_meta WHERE key = ?",
                    (f"{WARNING}{old.id}",),
                )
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
        SCHEMA.ensure(self.path)

    @do
    def claiming[E](
        self,
        agent: Identity,
        *,
        plan: Callable[[FrozenList[Held], int], Effect[ClaimPlan, E]],
        base: Commit | None,
        worktree: WorktreeRoot,
    ) -> Steps[ClaimResult, E]:
        now = self.clock()
        with transaction(self.path) as db:
            _purge(db, now=now)
            live = _holds(
                db,
                sql=HELD,
                parameters=(WARNING,),
            )
            planned = yield from plan(FrozenList.of(live), self.max_per_agent)
            match planned.grant:
                case None:
                    return ClaimResult(
                        granted=FrozenList(),
                        conflicts=planned.conflicts,
                        error=planned.error,
                        warning=planned.warning,
                    )
                case grant:
                    [granted] = _holds(
                        db,
                        sql="INSERT INTO holds(agent, holder, terms, fingerprint, base, worktree, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id, holder, terms, fingerprint, base, worktree, expires_at, ? AS warning",
                        parameters=(
                            name_of(agent),
                            _holder(agent),
                            _terms(grant.terms),
                            grant.fingerprint,
                            base,
                            worktree,
                            now,
                            now + self.ttl,
                            planned.warning,
                        ),
                    )
                    if planned.warning is not None:
                        SCHEMA.set(
                            db,
                            key=f"{WARNING}{granted.id}",
                            value=planned.warning,
                        )
                    return ClaimResult(
                        granted=FrozenList(granted),
                        conflicts=FrozenList(),
                        error=None,
                        warning=planned.warning,
                    )

    def renew(
        self,
        agent: AgentName,
        *,
        renewable: Callable[[Held], bool],
    ) -> int:
        now = self.clock()
        with transaction(self.path) as db:
            _purge(db, now=now)
            mine = _holds(
                db,
                sql=HELD + " WHERE agent = ?",
                parameters=(WARNING, agent),
            )
            extended = FrozenList.of(
                held.id for held in mine if renewable(held)
            )
            _ = db.executemany(
                "UPDATE holds SET expires_at = ? WHERE id = ?",
                ((now + self.ttl, hold) for hold in extended),
            )
            return len(extended)

    def release(
        self,
        agent: AgentName,
        *,
        revise: Callable[[Held], Held | None],
    ) -> int:
        with transaction(self.path) as db:
            _purge(db, now=self.clock())
            mine = _holds(
                db,
                sql=HELD + " WHERE agent = ?",
                parameters=(WARNING, agent),
            )
            return sum(_revise(db, old=held, new=revise(held)) for held in mine)

    def holds_for(self, agent: AgentName) -> FrozenList[Held]:
        with transaction(self.path) as db:
            _purge(db, now=self.clock())
            return FrozenList.of(
                _holds(
                    db,
                    sql=HELD + " WHERE agent = ? ORDER BY id",
                    parameters=(WARNING, agent),
                )
            )

    def active(self) -> FrozenList[Held]:
        with transaction(self.path) as db:
            _purge(db, now=self.clock())
            return FrozenList.of(
                _holds(
                    db,
                    sql=HELD + " ORDER BY agent, id",
                    parameters=(WARNING,),
                )
            )

    def drift(self, plan: Callable[[FrozenList[Held]], Drift]) -> int:
        now = self.clock()
        with transaction(self.path) as db:
            _purge(db, now=now)
            items_holds = FrozenList.of(
                _holds(
                    db,
                    sql=HELD,
                    parameters=(WARNING,),
                )
            )
            found = plan(items_holds)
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
                schema=NoticeRows,
                sql="SELECT id, hold, agent, message FROM notices WHERE agent = ? ORDER BY id",
                parameters=(agent,),
            )
            _ = db.execute("DELETE FROM notices WHERE agent = ?", (agent,))
            return found
