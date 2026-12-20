from typing import Final, final
lazy from collections.abc import Iterable
lazy from sqlite3 import Connection

from pydantic import TypeAdapter
from std.collections import FrozenList, FrozenOrderedDict
from std.record import stateful

from librarian.core.digests import Digest
from librarian.shell.history_objects import HistoryError, Object, Roots
lazy from librarian.shell.history_objects import Update

REFERENCES: Final = TypeAdapter(FrozenList[tuple[str, Digest]])
TARGET: Final = TypeAdapter(tuple[Digest] | None)
PAYLOAD: Final = TypeAdapter(tuple[bytes] | None)


@final
@stateful
class SQLiteHistory:
    db: Connection

    def __post_init__(self) -> None:
        _ = self.db.execute("PRAGMA foreign_keys=ON")
        _ = self.db.execute(
            "CREATE TABLE IF NOT EXISTS history_objects (id TEXT PRIMARY KEY, data BLOB NOT NULL) WITHOUT ROWID"
        )
        _ = self.db.execute(
            "CREATE TABLE IF NOT EXISTS history_roots (name TEXT PRIMARY KEY, target TEXT NOT NULL REFERENCES history_objects(id)) WITHOUT ROWID"
        )

    def roots(self) -> Roots:
        return FrozenOrderedDict(
            REFERENCES.validate_python(
                self.db.execute(
                    "SELECT name,target FROM history_roots ORDER BY name"
                ).fetchall()
            )
        )

    def target(self, name: str) -> Digest | None:
        row = TARGET.validate_python(
            self.db.execute(
                "SELECT target FROM history_roots WHERE name=?", (name,)
            ).fetchone()
        )
        if row is None:
            return None
        (target,) = row
        return target

    def read(self, key: Digest) -> bytes:
        row = PAYLOAD.validate_python(
            self.db.execute(
                "SELECT data FROM history_objects WHERE id=?", (key,)
            ).fetchone()
        )
        if row is None:
            raise HistoryError(reason=f"Missing history object {key}")
        (data,) = row
        return Object(id=key, data=data).checked()

    def publish(
        self, updates: Iterable[Update], *, objects: Iterable[Object]
    ) -> None:
        changes = FrozenList(updates)
        with self.db:
            _ = self.db.execute("BEGIN IMMEDIATE")
            for update in changes:
                update.check(self.target(update.name))
            for item in objects:
                inserted = self.db.execute(
                    "INSERT INTO history_objects VALUES (?,?) ON CONFLICT(id) DO NOTHING",
                    (item.id, item.checked()),
                )
                if not inserted.rowcount:
                    _ = self.read(item.id)
            for change in changes:
                _ = self.read(change.target)
            _ = self.db.executemany(
                "INSERT INTO history_roots VALUES (?,?) ON CONFLICT(name) DO UPDATE SET target=excluded.target",
                ((change.name, change.target) for change in changes),
            )
