from contextlib import contextmanager
from functools import partial
from hashlib import sha256
from typing import Final
lazy from collections.abc import Callable, Generator
lazy from pathlib import Path
lazy from sqlite3 import Connection

from pydantic import TypeAdapter, ValidationError
from std.result import Ok

from librarian.core.scip import Decoded, Document, document
from librarian.shell.infrastructure.shared.database import transaction

DOCUMENT: Final = TypeAdapter(Document)
PAYLOAD: Final = TypeAdapter[tuple[bytes] | None](tuple[bytes] | None)
TABLE: Final = "CREATE TABLE IF NOT EXISTS scip_documents_v1 (digest BLOB PRIMARY KEY, payload BLOB NOT NULL) WITHOUT ROWID"


def _decoded(row: tuple[bytes]) -> Document | None:
    (payload,) = row
    try:
        return DOCUMENT.validate_json(payload)
    except ValidationError:
        return None


def _read(data: bytes, *, db: Connection) -> Decoded[Document]:
    key = (sha256(data).digest(),)
    _ = db.execute("INSERT OR IGNORE INTO used VALUES (?)", key)
    row = PAYLOAD.validate_python(
        db.execute(
            "SELECT payload FROM scip_documents_v1 WHERE digest = ?", key
        ).fetchone()
    )
    if row is not None and (cached := _decoded(row)) is not None:
        return Ok(cached)
    found = document(data)
    if isinstance(found, Ok):
        _ = db.execute(
            "INSERT OR REPLACE INTO scip_documents_v1 VALUES (?, ?)",
            (*key, DOCUMENT.dump_json(found.value)),
        )
    return found


@contextmanager
def document_reader(
    path: Path | None,
) -> Generator[Callable[[bytes], Decoded[Document]]]:
    if path is None:
        yield document
        return
    with transaction(path) as db:
        _ = db.execute(TABLE)
        _ = db.execute(
            "CREATE TEMP TABLE used (digest BLOB PRIMARY KEY) WITHOUT ROWID"
        )

        try:
            yield partial(_read, db=db)
        finally:
            _ = db.execute(
                "DELETE FROM scip_documents_v1 WHERE digest NOT IN (SELECT digest FROM used)"
            )
