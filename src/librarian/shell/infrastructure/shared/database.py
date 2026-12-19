import sqlite3
from contextlib import closing, contextmanager
from sqlite3 import Connection, Cursor, Row
from typing import Final
lazy from collections.abc import Generator, Iterable
lazy from pathlib import Path

from std.collections import FrozenList
lazy from pydantic import TypeAdapter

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


def execute_schema(db: Connection, script: str) -> None:
    for part in script.split(";"):
        if statement := part.strip():
            _ = db.execute(statement)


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
