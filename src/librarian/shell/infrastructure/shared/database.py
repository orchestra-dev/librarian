import sqlite3
from contextlib import closing, contextmanager
from sqlite3 import Connection, Cursor, OperationalError, Row
from typing import Final, final
lazy from collections.abc import Generator, Iterable
lazy from pathlib import Path

from pydantic import TypeAdapter
from std.collections import FrozenList
from std.record import record
from std.result import Ok, catching

type Parameters = Iterable[str | int | float | None]
TIMEOUT: Final = 60


@contextmanager
def connect(path: Path) -> Generator[Connection]:
    with closing(
        sqlite3.connect(path, isolation_level=None, timeout=TIMEOUT)
    ) as db:
        _ = db.execute("PRAGMA journal_mode=WAL").fetchall()
        yield db


@contextmanager
def transaction(path: Path) -> Generator[Connection]:
    with connect(path) as db, db:
        _ = db.execute("BEGIN IMMEDIATE")
        yield db


def _fetched(cursor: Cursor) -> Iterable[Iterable[object]]:
    return cursor.fetchall()


def fetch[T](
    db: Connection,
    *,
    adapter: TypeAdapter[FrozenList[T]],
    sql: str,
    parameters: Parameters = (),
) -> FrozenList[T]:
    cursor = db.execute(sql, FrozenList(parameters))
    rows = (Row(cursor, FrozenList(row)) for row in _fetched(cursor))
    return adapter.validate_python(FrozenList(map(dict, rows)))


def one[T](
    db: Connection,
    *,
    adapter: TypeAdapter[FrozenList[T]],
    sql: str,
    parameters: Parameters = (),
) -> T:
    (row,) = fetch(db, adapter=adapter, sql=sql, parameters=parameters)
    return row


def first[T](
    db: Connection,
    *,
    adapter: TypeAdapter[FrozenList[T]],
    sql: str,
    parameters: Parameters = (),
) -> T | None:
    return next(
        iter(fetch(db, adapter=adapter, sql=sql, parameters=parameters)), None
    )


META: Final = TypeAdapter[tuple[str] | None](tuple[str] | None)


@final
@record
class Schema:
    version: str
    read: str
    write: str
    reset: str

    def get(self, db: Connection, *, key: str) -> str | None:
        found = META.validate_python(db.execute(self.read, (key,)).fetchone())
        if found is None:
            return None
        (value,) = found
        return value

    def set(self, db: Connection, *, key: str, value: str) -> None:
        _ = db.execute(self.write, (key, value))

    def ensure(self, path: Path) -> None:
        with transaction(path) as db:
            version = catching(OperationalError)(self.get)(db, key="schema")
            if version == Ok(self.version):
                return
            for part in self.reset.split(";"):
                if statement := part.strip():
                    _ = db.execute(statement)
            self.set(db, key="schema", value=self.version)
