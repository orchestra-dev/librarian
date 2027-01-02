from logging import getLogger
from typing import Final
lazy from collections.abc import Callable
lazy from sqlite3 import Connection

from std.codec import Json, Tags, Utf8
from std.result import Ok, Steps, do, raised
from std.schema import Malformed

from librarian.core.digests import Digest, chunks_digest
from librarian.core.scip import Decoded, Document
from librarian.shell.infrastructure.shared.database import selected

type DocumentReader = Callable[[bytes], Decoded[Document]]

DOCUMENT: Final = Json(Document, tags=Tags.OMITTED)
type Payload = tuple[bytes, Digest] | None
TABLE: Final = "CREATE TABLE IF NOT EXISTS scip_documents_v5 (digest BLOB PRIMARY KEY, payload BLOB NOT NULL, proof TEXT NOT NULL) WITHOUT ROWID"


def _document_proof(parser: Digest, *, digest: bytes, payload: bytes) -> Digest:
    return chunks_digest((parser.encode(), digest, payload))


def _cached_document(
    db: Connection,
    *,
    digest: bytes,
    parser: Digest,
) -> Document | None:
    cached = _validated_document(db, digest=digest, parser=parser)
    match cached:
        case Ok():
            return cached.value
        case _:
            pass
    getLogger(__name__).warning(
        "Rebuilding invalid cached SCIP document: %s",
        cached.error.message,
    )
    return None


@do
def _validated_document(
    db: Connection,
    *,
    digest: bytes,
    parser: Digest,
) -> Steps[Document | None, Malformed]:
    row = yield from selected(
        db.execute(
            "SELECT payload, proof FROM scip_documents_v5 WHERE digest = ?",
            (digest,),
        ),
        schema=Payload,
    )
    if row is None:
        return None
    payload, proof = row
    if proof != _document_proof(parser, digest=digest, payload=payload):
        return None
    text = yield from Utf8.parse(payload)
    document = yield from DOCUMENT.parse(text)
    return document


def read_document(
    data: bytes,
    *,
    db: Connection,
    decode: DocumentReader,
    digest: bytes,
    parser: Digest,
) -> Decoded[Document]:
    if cached := _cached_document(db, digest=digest, parser=parser):
        return Ok(cached)
    found = decode(data)
    match found:
        case Ok():
            payload = raised(DOCUMENT.render(found.value)).encode()
            proof = _document_proof(parser, digest=digest, payload=payload)
            _ = db.execute(
                "INSERT OR REPLACE INTO scip_documents_v5 VALUES (?, ?, ?)",
                (digest, payload, proof),
            )
        case _:
            pass
    return found
