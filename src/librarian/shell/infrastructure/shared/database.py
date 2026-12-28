import sqlite3
from contextlib import closing, contextmanager
from functools import partial
from sqlite3 import Connection, OperationalError, Row
from typing import Final, TypeForm, final
lazy from collections.abc import Generator, Iterable
lazy from pathlib import Path

from std.codec import validated
from std.collections import FrozenList
from std.record import record
from std.result import Ok, Result, catching, raised
from std.schema import Malformed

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


def selected[T](
    rows: Iterable[Iterable[object]],
    *,
    schema: TypeForm[T],
) -> Result[T, Malformed]:
    row = next(iter(rows), None)
    return validated(row, schema)


def fetch[T](
    db: Connection,
    *,
    schema: TypeForm[FrozenList[T]],
    sql: str,
    parameters: Parameters = (),
) -> FrozenList[T]:
    cursor = db.execute(sql, FrozenList(parameters))
    rows = map(partial(Row, cursor), cursor)
    records = FrozenList(map(dict, rows))
    return raised(validated(records, schema))


def one[T](
    db: Connection,
    *,
    schema: TypeForm[FrozenList[T]],
    sql: str,
    parameters: Parameters = (),
) -> T:
    (row,) = fetch(db, schema=schema, sql=sql, parameters=parameters)
    return row


def first[T](
    db: Connection,
    *,
    schema: TypeForm[FrozenList[T]],
    sql: str,
    parameters: Parameters = (),
) -> T | None:
    iterator_fetch = iter(
        fetch(db, schema=schema, sql=sql, parameters=parameters)
    )
    return next(iterator_fetch, None)


type Meta = tuple[str] | None


@final
@record
class Schema:
    version: str
    read: str
    write: str
    reset: str

    def get(self, db: Connection, *, key: str) -> str | None:
        rows = db.execute(self.read, (key,))
        found = raised(selected(rows, schema=Meta))
        if found is None:
            return None
        (value,) = found
        return value

    def set(self, db: Connection, *, key: str, value: str) -> None:
        _ = db.execute(self.write, (key, value))

    def _current(self, db: Connection) -> bool:
        version = catching(OperationalError)(self.get)(db, key="schema")
        return version == Ok(self.version)

    def ensure(self, path: Path) -> None:
        with connect(path) as reader:
            if self._current(reader):
                return
        with transaction(path) as db:
            if self._current(db):
                return
            for part in self.reset.split(";"):
                if statement := part.strip():
                    _ = db.execute(statement)
            self.set(db, key="schema", value=self.version)
