from contextlib import contextmanager
from itertools import chain
from json import dumps
from sqlite3 import Connection
from typing import (
    Annotated,
    Final,
    Literal,
    NamedTuple,
    NewType,
    final,
)
lazy from collections.abc import Callable, Generator, Iterable, Iterator
lazy from pathlib import Path

from pydantic import ConfigDict, Json, TypeAdapter, ValidateAs
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record, stateful
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.collection import (
    DEFAULT_DISCOVERY,
    PytestDiscovery,
    fixture_config,
)
from librarian.core.digests import Digest, content_digest
from librarian.core.edges import Edge, EdgeKind, Evidence, Site, of_kinds
from librarian.core.fixtures import (
    Fixture,
    FixtureRequest,
    RequestKind,
    fixture_edges,
    plugin_imports,
)
from librarian.core.graph import (
    NameLink,
    NameUse,
    SymbolImport,
    edges_from_names,
    edges_to,
    import_rows,
    name_edges,
)
from librarian.core.grouping import group
from librarian.core.holds import Commit
from librarian.core.imports import (
    WHOLE_MODULE,
    Anchor,
    Ecosystem,
    FileImport,
    ImportedPath,
    ImportFilePath,
    ImportUsers,
    ThirdParty,
    UsedBy,
)
from librarian.core.languages import Grammar
from librarian.core.lockfiles import Environment
from librarian.core.packages import PackageName
from librarian.core.resync import ChangedRows, Mentions, Synced, SyncedFilePath
from librarian.core.scip import (
    SymbolHashes,
    exact_symbols,
    links_by_name,
)
from librarian.core.selection import Graph, ImportRows
from librarian.core.symbols import ID_SEPARATOR, SymbolId, SymbolKind
from librarian.core.sync import (
    StoredFile,
    SyncReport,
    changed,
    removed,
    to_read,
    touched,
)
from librarian.core.tree import (
    InvalidPath,
    RepoPath,
    file_tree,
    parse_paths,
)
from librarian.shell.graph_nodes import (
    files_for,
    index_for,
    stored_users,
)
from librarian.shell.history_objects import HistoryError, Object, Roots
from librarian.shell.infrastructure.shared.database import (
    Parameters,
    Schema,
    connect,
    fetch,
    one,
    transaction,
)
from librarian.shell.wire import (
    Listed,
    WireId,
    WirePath,
    WireSymbol,
)
lazy from librarian.core.affects import RecordedTest
lazy from librarian.core.claims import EditSources
lazy from librarian.core.declarations import Literals
lazy from librarian.core.packages import PackageGraph
lazy from librarian.core.recordings import (
    CaseRecording,
    ModuleRecording,
    Recording,
)
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.sync import (
    FileStat,
    ReadFile,
    WorktreeStatus,
)
lazy from librarian.shell.graph_nodes import Files, Resolved
lazy from librarian.shell.history_objects import Store, Update
lazy from librarian.shell.index_inputs import IndexInput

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


NO_UNTRACKED: Final = FrozenOrderedSet[str]()
FIXTURE_NAMES: Final = "fixture_names"
SCHEMA: Final = Schema(
    version="30",
    read="SELECT value FROM graph_meta WHERE key = ?",
    write="INSERT OR REPLACE INTO graph_meta VALUES (?, ?)",
    reset="""
DROP TABLE IF EXISTS graph_files;
DROP TABLE IF EXISTS graph_meta;
DROP TABLE IF EXISTS graph_indexed;
DROP TABLE IF EXISTS graph_versions;
DROP TABLE IF EXISTS graph_symbols;
DROP TABLE IF EXISTS graph_edges;
DROP TABLE IF EXISTS graph_names;
DROP TABLE IF EXISTS graph_literals;
DROP TABLE IF EXISTS graph_position_readers;
DROP TABLE IF EXISTS graph_imports;
DROP TABLE IF EXISTS graph_resolved;
DROP TABLE IF EXISTS graph_file_imports;
DROP TABLE IF EXISTS graph_third_party;
DROP TABLE IF EXISTS graph_modules;
DROP TABLE IF EXISTS graph_fixtures;
DROP TABLE IF EXISTS graph_requests;
DROP TABLE IF EXISTS graph_fixture_edges;
DROP TABLE IF EXISTS graph_recordings;
DROP TABLE IF EXISTS graph_cases;
CREATE TABLE IF NOT EXISTS graph_files (
    path     TEXT PRIMARY KEY,
    hash     TEXT NOT NULL,
    mtime_ns INTEGER NOT NULL,
    size     INTEGER NOT NULL,
    node     TEXT
);
CREATE TABLE IF NOT EXISTS graph_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS graph_versions (
    path TEXT PRIMARY KEY,
    digest TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS graph_indexed (
    id          TEXT PRIMARY KEY,
    header_hash TEXT NOT NULL,
    body_hash   TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS graph_symbols (
    id          TEXT PRIMARY KEY,
    path        TEXT NOT NULL,
    name        TEXT NOT NULL,
    payload     TEXT NOT NULL,
    kind        TEXT AS (json_extract(payload, '$.kind')) STORED,
    header_hash TEXT AS (coalesce(json_extract(payload, '$.signature'), '')),
    body_hash   TEXT AS (coalesce(json_extract(payload, '$.body'), json_extract(payload, '$.content'), '')),
    start_line  INTEGER AS (json_extract(payload, '$.span.start.line')),
    start_column INTEGER AS (json_extract(payload, '$.span.start.column')),
    exact       INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS graph_symbols_path ON graph_symbols(path);
CREATE INDEX IF NOT EXISTS graph_symbols_name ON graph_symbols(name);
CREATE TABLE IF NOT EXISTS graph_edges (
    src  TEXT NOT NULL,
    dst  TEXT NOT NULL,
    kind TEXT NOT NULL,
    path TEXT NOT NULL,
    site TEXT NOT NULL,
    PRIMARY KEY (src, dst, kind, path)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS graph_edges_dst ON graph_edges(dst);
CREATE INDEX IF NOT EXISTS graph_edges_path ON graph_edges(path);
CREATE TABLE IF NOT EXISTS graph_names (
    src  TEXT NOT NULL,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    PRIMARY KEY (src, name)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS graph_names_name ON graph_names(name);
CREATE INDEX IF NOT EXISTS graph_names_path ON graph_names(path);
CREATE TABLE IF NOT EXISTS graph_literals (
    src     TEXT NOT NULL,
    literal TEXT NOT NULL,
    path    TEXT NOT NULL,
    PRIMARY KEY (src, literal)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS graph_literals_path ON graph_literals(path);
CREATE TABLE IF NOT EXISTS graph_position_readers (
    src  TEXT PRIMARY KEY,
    path TEXT NOT NULL
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS graph_position_readers_path
    ON graph_position_readers(path);
CREATE TABLE IF NOT EXISTS graph_imports (
    path   TEXT NOT NULL,
    owner  TEXT NOT NULL,
    target TEXT NOT NULL,
    anchor TEXT NOT NULL,
    users  TEXT,
    deferred TEXT NOT NULL,
    member TEXT NOT NULL,
    PRIMARY KEY (path, owner, target, anchor, deferred, member)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS graph_resolved (
    path TEXT PRIMARY KEY
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS graph_file_imports (
    path   TEXT NOT NULL,
    owner  TEXT NOT NULL,
    target TEXT NOT NULL,
    deferred TEXT NOT NULL,
    member TEXT NOT NULL,
    PRIMARY KEY (path, owner, target, deferred, member)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS graph_third_party (
    path      TEXT NOT NULL,
    ecosystem TEXT NOT NULL,
    name      TEXT NOT NULL,
    users     TEXT,
    PRIMARY KEY (path, ecosystem, name)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS graph_modules (
    module  TEXT NOT NULL,
    package TEXT NOT NULL,
    PRIMARY KEY (module, package)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS graph_fixtures (
    id   TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    path TEXT NOT NULL
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS graph_fixtures_path ON graph_fixtures(path);
CREATE TABLE IF NOT EXISTS graph_requests (
    requester TEXT NOT NULL,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY (requester, name, kind)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS graph_requests_path ON graph_requests(path);
CREATE TABLE IF NOT EXISTS graph_fixture_edges (
    src  TEXT NOT NULL,
    dst  TEXT NOT NULL,
    path TEXT NOT NULL,
    PRIMARY KEY (src, dst)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS graph_fixture_edges_dst ON graph_fixture_edges(dst);
CREATE TABLE IF NOT EXISTS graph_recordings (
    test          TEXT PRIMARY KEY,
    content       TEXT NOT NULL,
    at            TEXT NOT NULL,
    run           TEXT NOT NULL,
    module_body   TEXT NOT NULL,
    module_ran    TEXT NOT NULL,
    module_opened TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS graph_cases (
    test   TEXT NOT NULL,
    name   TEXT NOT NULL,
    symbol TEXT NOT NULL,
    params TEXT,
    body   TEXT NOT NULL,
    ran    TEXT NOT NULL,
    opened TEXT NOT NULL,
    PRIMARY KEY (test, name)
) WITHOUT ROWID;
""",
)
DECLARATIONS: Final = dumps((
    SymbolKind.FUNCTION.value,
    SymbolKind.CLASS.value,
    SymbolKind.CONTRACT.value,
))
UNRESOLVE: Final = FrozenList((
    "DELETE FROM graph_resolved",
    "DELETE FROM graph_file_imports",
    "DELETE FROM graph_third_party",
))
FORGET_RESOLVED: Final = FrozenList((
    "DELETE FROM graph_resolved WHERE path IN (SELECT value FROM json_each(?))",
    "DELETE FROM graph_file_imports WHERE path IN (SELECT value FROM json_each(?))",
    "DELETE FROM graph_third_party WHERE path IN (SELECT value FROM json_each(?))",
))


type StoredIds = Annotated[
    FrozenList[SymbolId], ValidateAs(Json[Listed[WireId]], FrozenList)
]
type StoredPaths = Annotated[
    FrozenList[RepoPath], ValidateAs(Json[Listed[WirePath]], FrozenList)
]


@final
@record
class RecordingRow:
    test: WirePath
    content: Digest
    at: Commit
    module_body: Digest
    module_ran: StoredIds
    module_opened: StoredPaths

    @property
    def module(self) -> ModuleRecording:
        return ModuleRecording(
            path=self.test,
            body=self.module_body,
            symbols=FrozenOrderedSet(self.module_ran),
            opened=FrozenOrderedSet(self.module_opened),
        )


@final
@record
class CaseRow:
    symbol: WireId
    params: str | None
    body: Digest
    ran: StoredIds
    opened: StoredPaths

    @property
    def case(self) -> CaseRecording:
        return CaseRecording(
            test=self.symbol,
            case=self.params,
            body=self.body,
            symbols=FrozenOrderedSet(self.ran),
            opened=FrozenOrderedSet(self.opened),
        )


@final
@record
class Exactness:
    exact: Literal[0, 1]


@final
@record
class NamePair:
    src: WireId
    target: WireId


@final
@record
class EdgeRow:
    src: WireId
    dst: WireId
    kind: EdgeKind
    path: WirePath
    evidence: Evidence = Evidence.SCIP
    site: Site = Site.SIGNATURE

    @property
    def edge(self) -> Edge:
        return Edge(
            src=self.src,
            dst=self.dst,
            kind=self.kind,
            path=self.path,
            evidence=self.evidence,
            site=self.site,
        )


@final
@record
class NameUseRow:
    src: WireId
    path: WirePath

    @property
    def use(self) -> NameUse:
        return NameUse(src=self.src, path=self.path)


@final
@record
class LiteralRow:
    src: WireId
    literal: str


@final
@record
class PositionReaderRow:
    src: WireId


@final
@record
class SymbolImportRow:
    path: WirePath
    target: WireId

    @property
    def symbol_import(self) -> SymbolImport:
        return SymbolImport(path=self.path, target=self.target)


def _import_users(users: Iterable[SymbolId] | None) -> ImportUsers:
    return (
        UsedBy(symbols=FrozenOrderedSet(users))
        if users is not None
        else WHOLE_MODULE
    )


type WireImportUsers = Annotated[
    ImportUsers, ValidateAs(Json[Listed[WireId]] | None, _import_users)
]


@final
@record
class ImportedPathRow:
    owner: WireId
    target: str
    anchor: Anchor
    users: WireImportUsers
    deferred: str
    member: str

    @property
    def imported(self) -> ImportedPath:
        return ImportedPath(
            owner=self.owner,
            target=self.target,
            anchor=self.anchor,
            users=self.users,
            deferred=self.deferred,
            member=self.member,
        )


@final
@record
class FileImportRow:
    owner: WireId
    target: str
    deferred: str
    member: str


@final
@record
class ThirdPartyRow:
    path: ImportFilePath
    ecosystem: Ecosystem
    name: str
    users: WireImportUsers

    @property
    def party(self) -> tuple[str, tuple[ThirdParty, ImportUsers]]:
        return str(self.path), (
            ThirdParty(ecosystem=self.ecosystem, name=self.name),
            self.users,
        )


ImportedModuleName = NewType("ImportedModuleName", str)


@final
@record
class ModuleRow:
    module: ImportedModuleName
    package: PackageName


@final
@record
class FixtureRow:
    id: WireId
    name: str

    @property
    def fixture(self) -> Fixture:
        return Fixture(id=self.id, name=self.name)


@final
@record
class FixtureRequestRow:
    requester: WireId
    name: str
    kind: RequestKind

    @property
    def request(self) -> FixtureRequest:
        return FixtureRequest(
            requester=self.requester, name=self.name, kind=self.kind
        )


@final
@record
class SymbolHashesRow:
    id: WireId
    signature: Digest
    body: Digest

    @property
    def hashes(self) -> SymbolHashes:
        return SymbolHashes(
            id=self.id, signature=self.signature, body=self.body
        )


@final
@record
class RecordedTestRow:
    test: WirePath
    content: Digest
    ran: StoredIds

    @property
    def recorded(self) -> RecordedTest:
        return RecordedTest(
            test=self.test, content=self.content, ran=FrozenOrderedSet(self.ran)
        )


DEFER: Final = ConfigDict(defer_build=True)

type SymbolRows = Listed[tuple[Json[WireSymbol]]]
SYMBOL_ROWS: Final = TypeAdapter[SymbolRows](SymbolRows, config=DEFER)
type NamePairRows = Listed[NamePair]
NAME_PAIRS: Final = TypeAdapter[NamePairRows](NamePairRows, config=DEFER)
type LiteralRows = Listed[LiteralRow]
LITERALS: Final = TypeAdapter[LiteralRows](LiteralRows, config=DEFER)
type PositionReaderRows = Listed[PositionReaderRow]
POSITION_READERS: Final = TypeAdapter[PositionReaderRows](
    PositionReaderRows, config=DEFER
)
type EdgeRows = Listed[EdgeRow]
EDGES: Final = TypeAdapter[EdgeRows](EdgeRows, config=DEFER)
type SymbolImportRows = Listed[SymbolImportRow]
SYMBOL_IMPORTS: Final = TypeAdapter[SymbolImportRows](
    SymbolImportRows, config=DEFER
)
type ImportedPathRows = Listed[ImportedPathRow]
IMPORTED_PATHS: Final = TypeAdapter[ImportedPathRows](
    ImportedPathRows, config=DEFER
)
type FileImportRows = Listed[FileImportRow]
FILE_IMPORTS: Final = TypeAdapter[FileImportRows](FileImportRows, config=DEFER)
type ThirdPartyRows = Listed[ThirdPartyRow]
THIRD_PARTY: Final = TypeAdapter[ThirdPartyRows](ThirdPartyRows, config=DEFER)
type ModuleRows = Listed[ModuleRow]
MODULES: Final = TypeAdapter[ModuleRows](ModuleRows, config=DEFER)
PLUGINS: Final = TypeAdapter[tuple[PackageName, ...]](
    tuple[PackageName, ...], config=DEFER
)
type FixtureRows = Listed[FixtureRow]
FIXTURES: Final = TypeAdapter[FixtureRows](FixtureRows, config=DEFER)
type FixtureRequestRows = Listed[FixtureRequestRow]
FIXTURE_REQUESTS: Final = TypeAdapter[FixtureRequestRows](
    FixtureRequestRows, config=DEFER
)
type NameUseRows = Listed[NameUseRow]
NAME_USES: Final = TypeAdapter[NameUseRows](NameUseRows, config=DEFER)
type StoredFileRows = Listed[StoredFile]
STORED: Final = TypeAdapter[StoredFileRows](StoredFileRows, config=DEFER)
type SymbolHashesRows = Listed[SymbolHashesRow]
HASHES: Final = TypeAdapter[SymbolHashesRows](SymbolHashesRows, config=DEFER)
type RecordingRows = Listed[RecordingRow]
RECORDINGS: Final = TypeAdapter[RecordingRows](RecordingRows, config=DEFER)
type RecordedTestRows = Listed[RecordedTestRow]
RECORDED_TESTS: Final = TypeAdapter[RecordedTestRows](
    RecordedTestRows, config=DEFER
)
type CaseRows = Listed[CaseRow]
CASES: Final = TypeAdapter[CaseRows](CaseRows, config=DEFER)
type ExactnessRows = Listed[Exactness]
EXACTNESS: Final = TypeAdapter[ExactnessRows](ExactnessRows, config=DEFER)


def _paths(paths: Iterable[str]) -> str:
    return dumps(FrozenList(paths))


def _ids(symbol_ids: Iterable[SymbolId]) -> str:
    return _paths(str(symbol_id) for symbol_id in symbol_ids)


def _edges(
    db: Connection, *, sql: str, parameters: Parameters = ()
) -> Iterator[Edge]:
    return (
        row.edge
        for row in fetch(db, adapter=EDGES, sql=sql, parameters=parameters)
    )


def _hashes(
    db: Connection, *, sql: str, parameters: Parameters = ()
) -> Iterator[SymbolHashes]:
    return (
        row.hashes
        for row in fetch(db, adapter=HASHES, sql=sql, parameters=parameters)
    )


def _symbols(
    db: Connection, *, sql: str, parameters: Parameters = ()
) -> Iterator[Symbol]:
    rows = db.execute(sql, FrozenList(parameters))
    return (
        wire.symbol for (wire,) in SYMBOL_ROWS.validate_python(rows.fetchall())
    )


def _by_id(
    db: Connection, *, symbol_ids: Iterable[SymbolId]
) -> OrderedMapping[SymbolId, Symbol]:
    found = _symbols(
        db,
        sql="SELECT s.payload FROM graph_symbols s WHERE s.id IN (SELECT value FROM json_each(?)) ORDER BY s.path, s.start_line, s.start_column, s.id",
        parameters=(_ids(symbol_ids),),
    )
    return FrozenOrderedDict((symbol.id, symbol) for symbol in found)


def _forget(db: Connection, *, paths: Iterable[str]) -> None:
    listed = (_paths(paths),)
    _ = db.execute(
        "DELETE FROM graph_files WHERE path IN (SELECT value FROM json_each(?))",
        listed,
    )
    _ = db.execute(
        "DELETE FROM graph_symbols WHERE path IN (SELECT value FROM json_each(?))",
        listed,
    )
    _ = db.execute(
        "DELETE FROM graph_names WHERE path IN (SELECT value FROM json_each(?))",
        listed,
    )
    _ = db.execute(
        "DELETE FROM graph_literals WHERE path IN (SELECT value FROM json_each(?))",
        listed,
    )
    _ = db.execute(
        "DELETE FROM graph_position_readers WHERE path IN (SELECT value FROM json_each(?))",
        listed,
    )
    _ = db.execute(
        "DELETE FROM graph_imports WHERE path IN (SELECT value FROM json_each(?))",
        listed,
    )
    for statement in FORGET_RESOLVED:
        _ = db.execute(statement, listed)
    _ = db.execute(
        "DELETE FROM graph_fixtures WHERE path IN (SELECT value FROM json_each(?))",
        listed,
    )
    _ = db.execute(
        "DELETE FROM graph_requests WHERE path IN (SELECT value FROM json_each(?))",
        listed,
    )


def _mark_exact(db: Connection, *, paths: str) -> None:
    symbols = FrozenList(
        _hashes(
            db,
            sql="SELECT id, header_hash AS signature, body_hash AS body FROM graph_symbols WHERE path IN (SELECT value FROM json_each(?))",
            parameters=(paths,),
        )
    )
    ids = _ids(symbol.id for symbol in symbols)
    indexed = FrozenList(
        _hashes(
            db,
            sql="SELECT id, header_hash AS signature, body_hash AS body FROM graph_indexed WHERE id IN (SELECT value FROM json_each(?))",
            parameters=(ids,),
        )
    )
    _ = db.execute(
        "UPDATE graph_symbols SET exact = id IN (SELECT value FROM json_each(?)) WHERE id IN (SELECT value FROM json_each(?))",
        (_ids(exact_symbols(symbols, indexed=indexed)), ids),
    )


def _update_stats(db: Connection, *, files: Iterable[ReadFile]) -> None:
    _ = db.executemany(
        "UPDATE graph_files SET mtime_ns = ?, size = ? WHERE path = ?",
        ((file.stat.mtime_ns, file.stat.size, file.path) for file in files),
    )


def _insert(
    db: Connection,
    *,
    files: OrderedSequence[ReadFile],
    found: Files,
) -> None:
    rows = found.rows
    _ = db.executemany(
        "INSERT OR REPLACE INTO graph_symbols (id, path, name, payload, exact) VALUES (?, ?, ?, ?, 0)",
        (
            (row.symbol, file.path, row.name, row.payload)
            for file in rows
            for row in file.symbols
        ),
    )
    _ = db.executemany(
        "INSERT OR IGNORE INTO graph_names VALUES (?, ?, ?)",
        ((*row, file.path) for file in rows for row in file.names),
    )
    _ = db.executemany(
        "INSERT OR IGNORE INTO graph_literals VALUES (?, ?, ?)",
        ((*row, file.path) for file in rows for row in file.literals),
    )
    _ = db.executemany(
        "INSERT OR IGNORE INTO graph_position_readers VALUES (?, ?)",
        ((row, file.path) for file in rows for row in file.readers),
    )
    _ = db.executemany(
        "INSERT OR IGNORE INTO graph_imports VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            (
                file.path,
                row.owner,
                row.target,
                row.anchor,
                row.users,
                row.deferred,
                row.member,
            )
            for file in rows
            for row in file.imports
        ),
    )
    _ = db.executemany(
        "INSERT OR REPLACE INTO graph_fixtures VALUES (?, ?, ?)",
        ((*row, file.path) for file in rows for row in file.fixtures),
    )
    _ = db.executemany(
        "INSERT OR IGNORE INTO graph_requests VALUES (?, ?, ?, ?)",
        (
            (row.requester, row.name, file.path, row.kind)
            for file in rows
            for row in file.requests
        ),
    )
    _ = db.executemany(
        "INSERT INTO graph_files VALUES (?, ?, ?, ?, ?)",
        (
            (
                file.path,
                file.hash,
                file.stat.mtime_ns,
                file.stat.size,
                found.nodes.get(file.path),
            )
            for file in files
        ),
    )
    _mark_exact(db, paths=_paths(file.path for file in files))


def _stored(db: Connection) -> OrderedMapping[str, StoredFile]:
    return FrozenOrderedDict(
        (file.path, file)
        for file in fetch(
            db,
            adapter=STORED,
            sql="SELECT path, hash, mtime_ns, size FROM graph_files",
        )
    )


def _fixture_edges(
    db: Connection, *, collection: PytestDiscovery
) -> FrozenList[Edge]:
    match parse_paths(FrozenList(_stored(db))):
        case InvalidPath():
            return FrozenList()
        case paths:
            requests = fetch(
                db,
                adapter=FIXTURE_REQUESTS,
                sql="SELECT requester, name, kind FROM graph_requests",
            )
            fixtures = fetch(
                db, adapter=FIXTURES, sql="SELECT id, name FROM graph_fixtures"
            )
            return FrozenList(
                fixture_edges(
                    FrozenList(row.request for row in requests),
                    fixtures=FrozenList(row.fixture for row in fixtures),
                    tree=file_tree(paths),
                    collection=collection,
                    inherited=FrozenList(
                        _edges(
                            db,
                            sql=SCIP_EDGES + " AND e.kind = ?",
                            parameters=(EdgeKind.IMPLEMENTS.value,),
                        )
                    ),
                )
            )


def _fixture_rows(
    db: Connection, *, paths: Iterable[str]
) -> tuple[FrozenList[FixtureRow], FrozenList[FixtureRequestRow]]:
    listed = (_paths(paths),)
    return (
        fetch(
            db,
            adapter=FIXTURES,
            sql="SELECT id, name FROM graph_fixtures WHERE path IN (SELECT value FROM json_each(?)) ORDER BY id",
            parameters=listed,
        ),
        fetch(
            db,
            adapter=FIXTURE_REQUESTS,
            sql="SELECT requester, name, kind FROM graph_requests WHERE path IN (SELECT value FROM json_each(?)) ORDER BY requester, name, kind",
            parameters=listed,
        ),
    )


def _link_fixtures(db: Connection, *, collection: PytestDiscovery) -> None:
    _ = db.execute("DELETE FROM graph_fixture_edges")
    _ = db.executemany(
        "INSERT OR IGNORE INTO graph_fixture_edges VALUES (?, ?, ?)",
        (
            (str(edge.src), str(edge.dst), str(edge.path))
            for edge in _fixture_edges(db, collection=collection)
        ),
    )


FIXTURE_USES_FROM: Final = "SELECT src, dst, ? AS kind, path, ? AS evidence FROM graph_fixture_edges WHERE src = ?"
FIXTURE_USES: Final = (
    "SELECT src, dst, ? AS kind, path, ? AS evidence FROM graph_fixture_edges"
)
FIXTURE_USES_TO: Final = "SELECT src, dst, ? AS kind, path, ? AS evidence FROM graph_fixture_edges WHERE dst = ?"


def _stored_symbols(
    db: Connection, *, within: str | None
) -> FrozenList[Symbol]:
    return FrozenList(
        _symbols(
            db,
            sql="SELECT s.payload FROM graph_symbols s WHERE ? IS NULL OR s.path IN (SELECT value FROM json_each(?)) ORDER BY s.path, s.start_line, s.start_column, s.id",
            parameters=(within, within),
        )
    )


SCIP_EDGES: Final = "SELECT e.src, e.dst, e.kind, e.path, e.site FROM graph_edges e JOIN graph_symbols s ON s.id = e.src WHERE s.exact = 1"
SCIP_EDGES_TOUCHING: Final = "SELECT e.src, e.dst, e.kind, e.path, e.site FROM graph_edges e JOIN graph_symbols s ON s.id = e.src WHERE s.exact = 1 AND s.path IN (SELECT value FROM json_each(?)) UNION SELECT e.src, e.dst, e.kind, e.path, e.site FROM json_each(?) c CROSS JOIN graph_edges e ON e.dst >= c.value || ? AND e.dst < c.value || ? JOIN graph_symbols s ON s.id = e.src WHERE s.exact = 1"
NAMED: Final = "SELECT n.src, s.id AS target FROM graph_names n JOIN graph_symbols f ON f.id = n.src JOIN graph_symbols s ON s.name = n.name WHERE f.exact = 0 AND s.kind IN (SELECT value FROM json_each(?))"
AFTER_SEPARATOR: Final = ":;"
GRAMMARS: Final = "grammars"
IN_IDS: Final = " IN (SELECT value FROM json_each(?))"


def _touching(db: Connection, *, within: str | None) -> FrozenList[Edge]:
    match within:
        case None:
            return FrozenList(_edges(db, sql=SCIP_EDGES))
        case paths:
            return FrozenList(
                _edges(
                    db,
                    sql=SCIP_EDGES_TOUCHING,
                    parameters=(paths, paths, ID_SEPARATOR, AFTER_SEPARATOR),
                )
            )


def _grammars(db: Connection) -> OrderedSet[Grammar]:
    if not (found := SCHEMA.get(db, key=GRAMMARS)):
        return FrozenOrderedSet()
    return FrozenOrderedSet(Grammar(each) for each in found.split())


def _named(
    db: Connection, *, sources: str | None = None
) -> OrderedSequence[Edge]:
    indexed = _grammars(db)
    sql = NAMED + " AND n.src" + IN_IDS if sources is not None else NAMED
    pairs = FrozenList(
        pair
        for pair in fetch(
            db,
            adapter=NAME_PAIRS,
            sql=sql,
            parameters=(DECLARATIONS, sources)
            if sources is not None
            else (DECLARATIONS,),
        )
        if links_by_name(pair.src.path, indexed=indexed)
    )
    targets = _by_id(
        db,
        symbol_ids=FrozenOrderedSet(pair.target for pair in pairs),
    )
    return name_edges(
        FrozenList(
            NameLink(src=pair.src, target=target)
            for pair in pairs
            if (target := targets.get(pair.target)) is not None
        )
    )


def _literals(db: Connection, *, within: str | None) -> Literals:
    rows = fetch(
        db,
        adapter=LITERALS,
        sql="SELECT src, literal FROM graph_literals WHERE ? IS NULL OR path IN (SELECT value FROM json_each(?)) ORDER BY src, literal",
        parameters=(within, within),
    )
    return FrozenOrderedDict.of(
        group(FrozenList((row.src, row.literal) for row in rows))
    )


def _position_readers(
    db: Connection, *, within: str | None
) -> OrderedSet[SymbolId]:
    rows = fetch(
        db,
        adapter=POSITION_READERS,
        sql="SELECT src FROM graph_position_readers WHERE ? IS NULL OR path IN (SELECT value FROM json_each(?)) ORDER BY src",
        parameters=(within, within),
    )
    return FrozenOrderedSet(row.src for row in rows)


def _mentions(db: Connection, *, within: str | None) -> Mentions:
    return Mentions(
        literals=_literals(db, within=within),
        position_readers=FrozenOrderedSet(_position_readers(db, within=within)),
    )


def _fixture_uses(db: Connection) -> FrozenList[Edge]:
    return FrozenList(
        _edges(
            db,
            sql=FIXTURE_USES,
            parameters=(EdgeKind.CALL.value, Evidence.FIXTURE.value),
        )
    )


def _direct_uses(db: Connection, *, sources: EditSources) -> Graph:
    definitions = (
        _stored_symbols(db, within=_paths(map(str, sources.modules)))
        if sources.modules
        else ()
    )
    seeds = sources.symbols | FrozenOrderedSet(
        symbol.id for symbol in definitions
    )
    ids = _ids(seeds)
    scip = _edges(
        db,
        sql=SCIP_EDGES + " AND e.src" + IN_IDS,
        parameters=(ids,),
    )
    fixtures = _edges(
        db,
        sql=FIXTURE_USES + " WHERE src" + IN_IDS,
        parameters=(EdgeKind.CALL.value, Evidence.FIXTURE.value, ids),
    )
    edges = FrozenList(chain(scip, _named(db, sources=ids), fixtures))
    found = _by_id(db, symbol_ids=chain(seeds, (edge.dst for edge in edges)))
    return Graph.of(symbols=FrozenList(found.values()), edges=edges)


def _file_imports(
    db: Connection, *, within: str, packages: PackageGraph
) -> ImportRows:
    names = fetch(
        db,
        adapter=SYMBOL_IMPORTS,
        sql="SELECT DISTINCT n.path, s.id AS target FROM graph_names n JOIN graph_symbols f ON f.id = n.src JOIN graph_symbols s ON s.name = n.name WHERE f.exact = 0 AND s.kind IN (SELECT value FROM json_each(?)) AND n.path IN (SELECT value FROM json_each(?))",
        parameters=(DECLARATIONS, within),
    )
    return import_rows(
        FrozenList(_imported(db, within=within)),
        names=FrozenList(row.symbol_import for row in names),
        files=FrozenList(_stored(db)),
        packages=packages,
    )


def _imported(db: Connection, *, within: str) -> Iterator[ImportedPath]:
    rows = fetch(
        db,
        adapter=IMPORTED_PATHS,
        sql="SELECT owner, target, anchor, users, deferred, member FROM graph_imports WHERE path IN (SELECT value FROM json_each(?))",
        parameters=(within,),
    )
    return (row.imported for row in rows)


def _unresolve(db: Connection) -> None:
    for statement in UNRESOLVE:
        _ = db.execute(statement)


def _resolution_key(packages: PackageGraph) -> str:
    return dumps((
        FrozenList(map(str, packages.python_roots)),
        FrozenList(
            (name, str(package.root.path), FrozenList(package.entries.items()))
            for name, package in packages.packages.items()
        ),
    ))


def _unresolved(db: Connection) -> OrderedSequence[str]:
    return FrozenList(
        file.path
        for file in fetch(
            db,
            adapter=STORED,
            sql="SELECT path, hash, mtime_ns, size FROM graph_files WHERE path NOT IN (SELECT path FROM graph_resolved)",
        )
    )


def _cache_imports(
    db: Connection, *, key: str, stale: OrderedSequence[str], rows: ImportRows
) -> None:
    if SCHEMA.get(db, key="packages") != key:
        _unresolve(db)
        SCHEMA.set(db, key="packages", value=key)
    _ = db.executemany(
        "INSERT OR IGNORE INTO graph_resolved VALUES (?)",
        ((path,) for path in stale),
    )
    _ = db.executemany(
        "INSERT OR IGNORE INTO graph_file_imports VALUES (?, ?, ?, ?, ?)",
        (
            (
                str(row.owner.path),
                str(row.owner),
                row.target,
                row.deferred,
                row.member,
            )
            for row in rows.files
        ),
    )
    _ = db.executemany(
        "INSERT OR IGNORE INTO graph_third_party VALUES (?, ?, ?, ?)",
        (
            (path, party.ecosystem.value, party.name, stored_users(users))
            for path, parties in rows.third_party.items()
            for party, users in parties.items()
        ),
    )


def _resolved_rows(db: Connection) -> ImportRows:
    parties = fetch(
        db,
        adapter=THIRD_PARTY,
        sql="SELECT path, ecosystem, name, users FROM graph_third_party ORDER BY path, ecosystem, name",
    )
    files = fetch(
        db,
        adapter=FILE_IMPORTS,
        sql="SELECT owner, target, deferred, member FROM graph_file_imports ORDER BY path, owner, target, deferred, member",
    )
    return ImportRows(
        files=FrozenList(
            FileImport(
                owner=row.owner,
                target=row.target,
                deferred=row.deferred,
                member=row.member,
            )
            for row in files
        ),
        third_party=FrozenOrderedDict(
            (path, FrozenOrderedDict(found))
            for path, found in group(
                FrozenList(row.party for row in parties)
            ).items()
        ),
    )


class _ImportOrder(NamedTuple):
    path: ImportFilePath
    owner: str
    target: str
    deferred: str
    member: str


def _import_order(row: FileImport) -> _ImportOrder:
    return _ImportOrder(
        path=ImportFilePath(str(row.owner.path)),
        owner=str(row.owner),
        target=row.target,
        deferred=row.deferred,
        member=row.member,
    )


def _combined_imports(cached: ImportRows, *, fresh: ImportRows) -> ImportRows:
    return ImportRows(
        files=FrozenList(
            sorted(chain(cached.files, fresh.files), key=_import_order)
        ),
        third_party=FrozenOrderedDict(
            sorted((cached.third_party | fresh.third_party).items())
        ),
    )


def _environment(
    db: Connection, *, listing: OrderedSequence[str], digest: Digest
) -> Environment | None:
    plugins = SCHEMA.get(db, key="plugins")
    if SCHEMA.get(db, key="environment") != digest or plugins is None:
        return None
    modules = fetch(
        db,
        adapter=MODULES,
        sql="SELECT module, package FROM graph_modules ORDER BY module, package",
    )
    return Environment(
        listing=FrozenList(listing),
        modules=FrozenOrderedDict.of(
            group(FrozenList((str(row.module), row.package) for row in modules))
        ),
        plugins=FrozenOrderedSet(PLUGINS.validate_json(plugins)),
    )


def _keep_environment(
    db: Connection, *, environment: Environment, digest: Digest
) -> None:
    _ = db.execute("DELETE FROM graph_modules")
    _ = db.executemany(
        "INSERT INTO graph_modules VALUES (?, ?)",
        (
            (module, package)
            for module, packages in environment.modules.items()
            for package in packages
        ),
    )
    SCHEMA.set(db, key="plugins", value=dumps(FrozenList(environment.plugins)))
    SCHEMA.set(db, key="environment", value=digest)


def _case_name(case: CaseRecording) -> str:
    return (
        f"{case.test}[{case.case}]" if case.case is not None else str(case.test)
    )


RECORDING_SQL: Final = "SELECT test, content, at, module_body, module_ran, module_opened FROM graph_recordings WHERE test = ?"
RUN_SQL: Final = "SELECT test, content, at, module_body, module_ran, module_opened FROM graph_recordings WHERE run = ? ORDER BY test"
CASES_SQL: Final = "SELECT symbol, params, body, ran, opened FROM graph_cases WHERE test = ? ORDER BY name"
PRUNE_CASES: Final = "DELETE FROM graph_cases WHERE test = ? AND NOT EXISTS (SELECT 1 FROM graph_symbols s WHERE s.id = graph_cases.symbol AND s.body_hash = graph_cases.body)"


def _recorded(db: Connection, *, row: RecordingRow) -> Recording:
    cases = fetch(db, adapter=CASES, sql=CASES_SQL, parameters=(str(row.test),))
    return Recording(
        test=row.test,
        content=row.content,
        commit=row.at,
        module=row.module,
        cases=FrozenList(each.case for each in cases),
    )


@final
@record
class _Resolution:
    path: SyncedFilePath
    digest: Digest


PROJECTION_FILES: Final = TypeAdapter(
    FrozenList[tuple[SyncedFilePath, Digest, Digest | None]]
)
type ResolutionRows = Listed[_Resolution]
RESOLUTIONS: Final = TypeAdapter[ResolutionRows](ResolutionRows, config=DEFER)


def _resolutions(db: Connection) -> OrderedMapping[SyncedFilePath, Digest]:
    return FrozenOrderedDict(
        (row.path, row.digest)
        for row in fetch(
            db,
            adapter=RESOLUTIONS,
            sql="SELECT path, digest FROM graph_versions ORDER BY path",
        )
    )


def _replace_index(db: Connection, *, store: Store, resolved: Resolved) -> None:
    before = _resolutions(db)
    after = resolved.index.files
    changed = FrozenOrderedSet(
        path
        for path in chain(before, after)
        if before.get(path) != after.get(path)
    )
    bounds = FrozenList(
        (path + ID_SEPARATOR, path + AFTER_SEPARATOR) for path in changed
    )
    _ = db.executemany(
        "DELETE FROM graph_edges WHERE src >= ? AND src < ?", bounds
    )
    _ = db.executemany(
        "DELETE FROM graph_indexed WHERE id >= ? AND id < ?", bounds
    )
    paths = _paths(changed)
    listed = (paths,)
    _ = db.execute(
        "DELETE FROM graph_versions WHERE path IN (SELECT value FROM json_each(?))",
        listed,
    )
    fresh = FrozenList(
        resolved.file(store, path, digest=digest)
        for path, digest in after.items()
        if path in changed
    )
    _ = db.executemany(
        "INSERT OR IGNORE INTO graph_edges VALUES (?, ?, ?, ?, ?)",
        (
            (row.source, row.target, row.kind, row.path, row.site)
            for file in fresh
            for row in file.references
        ),
    )
    _ = db.executemany(
        "INSERT OR REPLACE INTO graph_indexed VALUES (?, ?, ?)",
        (
            (row.symbol, row.signature, row.body)
            for file in fresh
            for row in file.definitions
        ),
    )
    _ = db.executemany(
        "INSERT INTO graph_versions VALUES (?, ?)",
        ((path, digest) for path, digest in after.items() if path in changed),
    )
    for statement in FORGET_RESOLVED:
        _ = db.execute(statement, listed)
    _mark_exact(db, paths=paths)


def _synced(db: Connection) -> Synced:
    files = PROJECTION_FILES.validate_python(
        db.execute(
            "SELECT path, hash, node FROM graph_files ORDER BY path"
        ).fetchall()
    )
    root = SCHEMA.get(db, key="index_root")
    fixtures = SCHEMA.get(db, key=FIXTURE_NAMES)
    return Synced(
        index=SCHEMA.get(db, key="stamp"),
        resolutions=FrozenOrderedDict.of(_resolutions(db)),
        files=FrozenOrderedDict((path, digest) for path, digest, _ in files),
        fixture_config=Digest(fixtures) if fixtures is not None else None,
        projection=content_digest(dumps((root, fixtures, files)).encode())
        if root is not None and fixtures is not None
        else None,
    )


@final
@stateful
class PinnedGraph:
    db: Connection
    path: Path
    root: Synced

    def stored_symbols(self) -> FrozenList[Symbol]:
        return _stored_symbols(self.db, within=None)

    def mentions(self) -> Mentions:
        return _mentions(self.db, within=None)

    def symbol_edges(self) -> FrozenList[Edge]:
        db = self.db
        return FrozenList(
            chain(_touching(db, within=None), _named(db), _fixture_uses(db))
        )

    def source_imports(
        self, targets: OrderedSet[str]
    ) -> Iterable[ImportedPath]:
        rows = fetch(
            self.db,
            adapter=IMPORTED_PATHS,
            sql="SELECT owner, target, anchor, users, deferred, member FROM graph_imports WHERE anchor = ? AND target IN (SELECT value FROM json_each(?)) ORDER BY owner, target",
            parameters=(Anchor.SOURCES.value, _paths(targets)),
        )
        plugins = fetch(
            self.db,
            adapter=FIXTURE_REQUESTS,
            sql="SELECT requester, name, kind FROM graph_requests WHERE kind = ? ORDER BY requester, name",
            parameters=(RequestKind.PLUGIN.value,),
        )
        return chain(
            (row.imported for row in rows),
            plugin_imports(plugin.request for plugin in plugins),
        )

    def file_imports(self, packages: PackageGraph) -> ImportRows:
        key = _resolution_key(packages)
        compatible = SCHEMA.get(self.db, key="packages") == key
        stale = (
            _unresolved(self.db)
            if compatible
            else FrozenList[str](self.root.files)
        )
        cached = (
            _resolved_rows(self.db)
            if compatible
            else ImportRows(files=FrozenList(), third_party=FrozenOrderedDict())
        )
        if not stale:
            return cached
        fresh = _file_imports(self.db, within=_paths(stale), packages=packages)
        with transaction(self.path) as writer:
            if _synced(writer) == self.root:
                _cache_imports(writer, key=key, stale=stale, rows=fresh)
        return _combined_imports(cached, fresh=fresh)

    def changed_rows(
        self, paths: OrderedSet[RepoPath], *, packages: PackageGraph
    ) -> ChangedRows:
        within = _paths(str(path) for path in paths)
        db = self.db
        return ChangedRows(
            paths=FrozenOrderedSet(paths),
            imports=_file_imports(db, within=within, packages=packages),
            symbols=_stored_symbols(db, within=within),
            mentions=_mentions(db, within=within),
            touching=_touching(db, within=within),
            fixtures=_fixture_uses(db),
            guesses=FrozenOrderedSet(_named(db)),
        )


@final
@record
class GraphStore:
    path: Path
    nodes: Path

    @classmethod
    def open(cls, path: Path) -> GraphStore:
        database = path.with_stem(f"{path.stem}.graph-v{SCHEMA.version}")
        SCHEMA.ensure(database)
        return cls(
            path=database, nodes=database.with_stem(f"{database.stem}.nodes")
        )

    def load_index(
        self, stamp: str, *, contents: Callable[[], IndexInput]
    ) -> bool:
        with connect(self.path) as db:
            if SCHEMA.get(db, key="stamp") == stamp:
                return False
        with transaction(self.path) as db, connect(self.nodes) as objects:
            store = SQLiteHistory(db=objects)
            resolved = index_for(
                store,
                stamp,
                contents=contents,
                previous=SCHEMA.get(db, key="stamp"),
            )
            _replace_index(db, store=store, resolved=resolved)
            SCHEMA.set(db, key="stamp", value=stamp)
            SCHEMA.set(db, key="index_root", value=resolved.id)
            SCHEMA.set(db, key=GRAMMARS, value=resolved.index.grammars)
            _ = db.execute(
                "DELETE FROM graph_meta WHERE key = ?", (FIXTURE_NAMES,)
            )
        return True

    def _insert_files(
        self,
        db: Connection,
        *,
        files: OrderedSequence[ReadFile],
        untracked: OrderedSet[str],
    ) -> int:
        if not files:
            return 0
        with connect(self.nodes) as objects:
            found = files_for(
                SQLiteHistory(db=objects), files, untracked=untracked
            )
        _insert(db, files=files, found=found)
        return found.parsed

    def stale(
        self,
        present: OrderedMapping[str, FileStat],
        *,
        status: WorktreeStatus | None = None,
    ) -> OrderedMapping[str, FileStat]:
        with connect(self.path) as db:
            return to_read(_stored(db), present=present, status=status)

    def store(
        self,
        present: OrderedMapping[str, FileStat],
        *,
        read: Iterable[ReadFile],
        collection: PytestDiscovery = DEFAULT_DISCOVERY,
        untracked: OrderedSet[str] = NO_UNTRACKED,
    ) -> SyncReport:
        with transaction(self.path) as db:
            stored = _stored(db)
            gone = removed(stored, present=present)
            incoming = FrozenList(read)
            fresh = changed(stored, read=incoming)
            paths = FrozenList((*gone, *(file.path for file in fresh)))
            before = _fixture_rows(db, paths=paths)
            _forget(db, paths=paths)
            _update_stats(db, files=touched(stored, read=incoming))
            parsed_count = self._insert_files(
                db, files=fresh, untracked=untracked
            )
            reshaped = bool(gone) or any(
                file.path not in stored for file in fresh
            )
            if reshaped:
                _unresolve(db)
            names = fixture_config(collection)
            if (
                reshaped
                or SCHEMA.get(db, key=FIXTURE_NAMES) != names
                or _fixture_rows(db, paths=paths) != before
            ):
                _link_fixtures(db, collection=collection)
                SCHEMA.set(db, key=FIXTURE_NAMES, value=names)
            return SyncReport(
                files=len(present), parsed=parsed_count, removed=len(gone)
            )

    def is_exact(self, symbol_id: SymbolId) -> bool:
        with connect(self.path) as db:
            found = one(
                db,
                adapter=EXACTNESS,
                sql="SELECT COALESCE(MAX(exact), 0) AS exact FROM graph_symbols WHERE id = ?",
                parameters=(str(symbol_id),),
            )
        return found.exact == 1

    def symbols_by_id(
        self, symbol_ids: Iterable[SymbolId]
    ) -> OrderedMapping[SymbolId, Symbol]:
        with connect(self.path) as db:
            return _by_id(db, symbol_ids=symbol_ids)

    def edges_to(
        self, symbol_id: SymbolId, *, kinds: Iterable[EdgeKind] | None = None
    ) -> FrozenList[Edge]:
        with connect(self.path) as db:
            scip = _edges(
                db,
                sql="SELECT e.src, e.dst, e.kind, e.path, e.site FROM graph_edges e JOIN graph_symbols s ON s.id = e.src WHERE e.dst = ? AND s.exact = 1",
                parameters=(str(symbol_id),),
            )
            names = fetch(
                db,
                adapter=NAME_USES,
                sql="SELECT n.src, n.path FROM graph_names n JOIN graph_symbols s ON s.id = n.src WHERE n.name = ? AND s.exact = 0",
                parameters=(symbol_id.name,),
            )
            indexed = _grammars(db)
        return edges_to(
            symbol_id,
            scip=FrozenList((
                *scip,
                *self._fixture_uses(FIXTURE_USES_TO, symbol_id=symbol_id),
            )),
            names=FrozenList(
                row.use
                for row in names
                if links_by_name(row.use.path, indexed=indexed)
            ),
            target=self.symbols_by_id((symbol_id,)).get(symbol_id),
            kinds=FrozenList(kinds) if kinds is not None else None,
        )

    def _fixture_uses(
        self, sql: str, *, symbol_id: SymbolId
    ) -> FrozenList[Edge]:
        with connect(self.path) as db:
            return FrozenList(
                _edges(
                    db,
                    sql=sql,
                    parameters=(
                        EdgeKind.CALL.value,
                        Evidence.FIXTURE.value,
                        str(symbol_id),
                    ),
                )
            )

    def _scip_from(self, symbol_id: SymbolId) -> FrozenList[Edge]:
        with connect(self.path) as db:
            return FrozenList(
                _edges(
                    db,
                    sql="SELECT src, dst, kind, path, site FROM graph_edges WHERE src = ?",
                    parameters=(str(symbol_id),),
                )
            )

    def _named_targets(self, symbol_id: SymbolId) -> FrozenList[Symbol]:
        with connect(self.path) as db:
            return FrozenList(
                _symbols(
                    db,
                    sql="SELECT s.payload FROM graph_names n JOIN graph_symbols s ON s.name = n.name WHERE n.src = ? AND s.kind IN (SELECT value FROM json_each(?))",
                    parameters=(str(symbol_id), DECLARATIONS),
                )
            )

    def _links_by_name(self, symbol_id: SymbolId) -> bool:
        with connect(self.path) as db:
            return links_by_name(symbol_id.path, indexed=_grammars(db))

    def _resolved_from(self, symbol_id: SymbolId) -> FrozenList[Edge]:
        if self.is_exact(symbol_id):
            return self._scip_from(symbol_id)
        if self._links_by_name(symbol_id):
            return edges_from_names(
                symbol_id, targets=self._named_targets(symbol_id), kinds=None
            )
        return FrozenList()

    def edges_from(
        self, symbol_id: SymbolId, *, kinds: Iterable[EdgeKind] | None = None
    ) -> FrozenList[Edge]:
        return of_kinds(
            FrozenList((
                *self._resolved_from(symbol_id),
                *self._fixture_uses(FIXTURE_USES_FROM, symbol_id=symbol_id),
            )),
            kinds=FrozenList(kinds) if kinds is not None else None,
        )

    def stored_symbols(self) -> FrozenList[Symbol]:
        with connect(self.path) as db:
            return _stored_symbols(db, within=None)

    def mentions(self) -> Mentions:
        with connect(self.path) as db:
            return _mentions(db, within=None)

    def symbol_edges(self) -> FrozenList[Edge]:
        with self.pinned() as graph:
            return graph.symbol_edges()

    def direct_uses(self, sources: EditSources) -> Graph:
        with connect(self.path) as db, db:
            _ = db.execute("BEGIN")
            return _direct_uses(db, sources=sources)

    def file_imports(self, packages: PackageGraph) -> ImportRows:
        with self.pinned() as graph:
            return graph.file_imports(packages)

    def environment(
        self,
        listing: Iterable[str],
        *,
        digest: Digest,
        scan: Callable[[], Environment],
    ) -> Environment:
        with transaction(self.path) as db:
            match _environment(db, listing=FrozenList(listing), digest=digest):
                case None:
                    scanned = scan()
                    _keep_environment(db, environment=scanned, digest=digest)
                    return scanned
                case kept:
                    return kept

    @contextmanager
    def pinned(self) -> Generator[PinnedGraph]:
        with connect(self.path) as db:
            _ = db.execute("BEGIN")
            yield PinnedGraph(db=db, path=self.path, root=_synced(db))

    def synced(self) -> Synced:
        with self.pinned() as graph:
            return graph.root

    def changed_rows(
        self, paths: OrderedSet[RepoPath], *, packages: PackageGraph
    ) -> ChangedRows:
        with self.pinned() as graph:
            return graph.changed_rows(paths, packages=packages)

    def record(self, run: str, *, recordings: Iterable[Recording]) -> None:
        entries = FrozenList(recordings)
        cases = FrozenList(
            (str(each.test), _case_name(case), case)
            for each in entries
            for case in each.cases
        )
        with transaction(self.path) as db:
            _ = db.executemany(
                "INSERT OR REPLACE INTO graph_recordings VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    (
                        str(each.test),
                        each.content,
                        each.commit,
                        run,
                        each.module.body,
                        _ids(each.module.symbols),
                        _paths(map(str, each.module.opened)),
                    )
                    for each in entries
                ),
            )
            _ = db.executemany(
                PRUNE_CASES, ((str(each.test),) for each in entries)
            )
            _ = db.executemany(
                "INSERT OR REPLACE INTO graph_cases VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    (
                        test,
                        name,
                        str(case.test),
                        case.case,
                        case.body,
                        _ids(case.symbols),
                        _paths(map(str, case.opened)),
                    )
                    for test, name, case in cases
                ),
            )

    def shared_of(self, run: str | RepoPath) -> FrozenList[Recording]:
        query = RECORDING_SQL if isinstance(run, RepoPath) else RUN_SQL
        with connect(self.path) as db:
            recorded = fetch(
                db, adapter=RECORDINGS, sql=query, parameters=(str(run),)
            )
            return FrozenList(_recorded(db, row=row) for row in recorded)

    def recorded_tests(
        self, symbol_ids: Iterable[SymbolId]
    ) -> OrderedSequence[RecordedTest]:
        with connect(self.path) as db:
            found = fetch(
                db,
                adapter=RECORDED_TESTS,
                sql="SELECT r.test, r.content, (SELECT json_group_array(DISTINCT j.value) FROM (SELECT c.ran FROM graph_cases c WHERE c.test = r.test UNION ALL SELECT r.module_ran) AS each_run, json_each(each_run.ran) j WHERE j.value IN (SELECT value FROM json_each(?))) AS ran FROM graph_recordings r ORDER BY r.test",
                parameters=(_ids(symbol_ids),),
            )
        return FrozenList(row.recorded for row in found)
