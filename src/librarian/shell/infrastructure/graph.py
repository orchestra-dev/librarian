from abc import ABC, abstractmethod
from contextlib import AbstractContextManager, ExitStack, contextmanager
from itertools import chain
from json import dumps
from sqlite3 import Connection, DatabaseError
from typing import (
    Final,
    Literal,
    NamedTuple,
    NewType,
    final,
    override,
)
lazy from collections.abc import Callable, Generator, Iterable, Iterator
lazy from pathlib import Path

from std.codec import Json, Tags, json, validated
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.consumers import related
from std.record import record, stateful
from std.result import FailureError, catching, raised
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
from librarian.core.scip import links_by_name
from librarian.core.selection import Graph, ImportRows
from librarian.core.symbols import ID_SEPARATOR, SymbolId, SymbolKind
from librarian.core.sync import (
    NO_PARSES,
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
    parse_path,
    parse_paths,
)
from librarian.shell.claim_graph.resolution import ClaimResolution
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
    read_only,
    selected,
    snapshot_stamp,
    transaction,
)
from librarian.shell.syntax import parser_digest
from librarian.shell.wire import (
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
    ParsedFiles,
    ReadChanges,
    ReadFile,
    WorktreeStatus,
)
lazy from librarian.shell.graph_nodes import Files, Resolved
lazy from librarian.shell.history_objects import Store, Update
lazy from librarian.shell.index_inputs import IndexInput

type References = FrozenList[tuple[str, Digest]]
type Target = tuple[Digest] | None
type Payload = tuple[bytes] | None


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
        rows = self.db.execute(
            "SELECT name,target FROM history_roots ORDER BY name"
        ).fetchall()
        references = raised(validated(rows, References))
        return FrozenOrderedDict.of_pairs(references)

    def target(self, name: str) -> Digest | None:
        rows = self.db.execute(
            "SELECT target FROM history_roots WHERE name=?", (name,)
        )
        row = raised(selected(rows, schema=Target))
        if row is None:
            return None
        [target] = row
        return target

    def read(self, key: Digest) -> bytes:
        rows = self.db.execute(
            "SELECT data FROM history_objects WHERE id=?", (key,)
        )
        row = raised(selected(rows, schema=Payload))
        if row is None:
            raise HistoryError(reason=f"Missing history object {key}")
        [data] = row
        return Object(id=key, data=data).checked()

    @contextmanager
    def writing(self) -> Generator[None]:
        if not self.db.in_transaction:
            with self.db:
                _ = self.db.execute("BEGIN IMMEDIATE")
                yield
            return
        _ = self.db.execute("SAVEPOINT publication")
        try:
            with ExitStack() as rollback:
                _ = rollback.callback(
                    self.db.execute, "ROLLBACK TO publication"
                )
                yield
                _ = rollback.pop_all()
        finally:
            _ = self.db.execute("RELEASE publication")

    def _put(self, item: Object) -> Digest:
        inserted = self.db.execute(
            "INSERT INTO history_objects VALUES (?,?) ON CONFLICT(id) DO NOTHING",
            (item.id, item.checked()),
        )
        if not inserted.rowcount:
            _ = self.read(item.id)
        return item.id

    def publish(
        self,
        updates: Iterable[Update],
        *,
        objects: Iterable[Object],
    ) -> None:
        changes = FrozenList.of(updates)
        with self.writing():
            for update in changes:
                update.check(self.target(update.name))
            targets = FrozenOrderedSet.of(change.target for change in changes)
            verified = FrozenOrderedSet.of(
                key for key in map(self._put, objects) if key in targets
            )
            for missing in targets - verified:
                _ = self.read(missing)
            _ = self.db.executemany(
                "INSERT INTO history_roots VALUES (?,?) ON CONFLICT(name) DO UPDATE SET target=excluded.target",
                ((change.name, change.target) for change in changes),
            )


FIXTURE_NAMES: Final = "fixture_names"
SOURCE_PARSER: Final = "source_parser"
INDEX_PARSER: Final = "index_parser"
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
DECLARATIONS: Final = raised(
    Json.render((
        SymbolKind.FUNCTION.value,
        SymbolKind.CLASS.value,
        SymbolKind.CONTRACT.value,
    ))
)
UNRESOLVE: Final = FrozenList(
    "DELETE FROM graph_resolved",
    "DELETE FROM graph_file_imports",
    "DELETE FROM graph_third_party",
)
FORGET_RESOLVED: Final = FrozenList(
    "DELETE FROM graph_resolved WHERE path IN (SELECT value FROM json_each(?))",
    "DELETE FROM graph_file_imports WHERE path IN (SELECT value FROM json_each(?))",
    "DELETE FROM graph_third_party WHERE path IN (SELECT value FROM json_each(?))",
)


type StoredIds = json.Text[FrozenList[WireId]]
type StoredPaths = json.Text[FrozenList[WirePath]]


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
            symbols=FrozenOrderedSet.of(self.module_ran),
            opened=FrozenOrderedSet.of(self.module_opened),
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
            symbols=FrozenOrderedSet.of(self.ran),
            opened=FrozenOrderedSet.of(self.opened),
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
        UsedBy(symbols=FrozenOrderedSet.of(users))
        if users is not None
        else WHOLE_MODULE
    )


type WireImportUsers = StoredIds | None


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
            users=_import_users(self.users),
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
            _import_users(self.users),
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
class RecordedTestRow:
    test: WirePath
    content: Digest
    ran: StoredIds

    @property
    def recorded(self) -> RecordedTest:
        return RecordedTest(
            test=self.test,
            content=self.content,
            ran=FrozenOrderedSet.of(self.ran),
        )


type SymbolRows = FrozenList[tuple[json.Text[WireSymbol]]]
type NamePairRows = FrozenList[NamePair]
type LiteralRows = FrozenList[LiteralRow]
type PositionReaderRows = FrozenList[PositionReaderRow]
type EdgeRows = FrozenList[EdgeRow]
type SymbolImportRows = FrozenList[SymbolImportRow]
type ImportedPathRows = FrozenList[ImportedPathRow]
type FileImportRows = FrozenList[FileImportRow]
type ThirdPartyRows = FrozenList[ThirdPartyRow]
type ModuleRows = FrozenList[ModuleRow]
PLUGINS: Final = Json(tuple[PackageName, ...], tags=Tags.OMITTED)
type FixtureRows = FrozenList[FixtureRow]
type FixtureRequestRows = FrozenList[FixtureRequestRow]
type NameUseRows = FrozenList[NameUseRow]
type StoredFileRows = FrozenList[StoredFile]
type MarkedSymbols = FrozenList[tuple[WireId]]
type RecordingRows = FrozenList[RecordingRow]
type RecordedTestRows = FrozenList[RecordedTestRow]
type CaseRows = FrozenList[CaseRow]
type ExactnessRows = FrozenList[Exactness]


def _paths(names: Iterable[str]) -> str:
    listed = FrozenList.of(names)
    return raised(Json.render(listed))


def _ids(symbol_ids: Iterable[SymbolId]) -> str:
    return _paths(str(symbol_id) for symbol_id in symbol_ids)


def _edges(
    db: Connection,
    *,
    sql: str,
    parameters: Parameters = (),
) -> Iterator[Edge]:
    return (
        row.edge
        for row in fetch(db, schema=EdgeRows, sql=sql, parameters=parameters)
    )


def _symbols(
    db: Connection,
    *,
    sql: str,
    parameters: Parameters = (),
) -> Iterator[Symbol]:
    rows = db.execute(sql, FrozenList.of(parameters))
    records = rows.fetchall()
    symbols = raised(validated(records, SymbolRows))
    return (wire.symbol for [wire] in symbols)


def _by_id(
    db: Connection,
    *,
    symbol_ids: Iterable[SymbolId],
) -> OrderedMapping[SymbolId, Symbol]:
    found = _symbols(
        db,
        sql="SELECT s.payload FROM graph_symbols s WHERE s.id IN (SELECT value FROM json_each(?)) ORDER BY s.path, s.start_line, s.start_column, s.id",
        parameters=(_ids(symbol_ids),),
    )
    return FrozenOrderedDict.of_pairs((symbol.id, symbol) for symbol in found)


def _replaced_paths(
    prior: OrderedMapping[str, StoredFile],
    *,
    stored: OrderedMapping[str, StoredFile],
    gone: OrderedSequence[str],
    fresh: OrderedSequence[ReadFile],
) -> str | None:
    paths = (
        FrozenList(*gone, *(file.path for file in fresh))
        if stored
        else FrozenList.of(prior)
    )
    return _paths(paths) if paths else None


def _forget(db: Connection, *, encoded: str) -> None:
    listed = (encoded,)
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


def _mark_exact(db: Connection, *, encoded: str) -> None:
    rows = db.execute(
        """
        UPDATE graph_symbols AS target
        SET exact = CASE
            WHEN i.id IS NULL THEN 0
            WHEN typeof(i.header_hash) = 'text' AND typeof(i.body_hash) = 'text'
            THEN i.header_hash = s.header_hash AND i.body_hash = s.body_hash
        END
        FROM graph_symbols AS s LEFT JOIN graph_indexed AS i ON i.id = s.id
        WHERE s.path IN (SELECT value FROM json_each(?)) AND target.rowid = s.rowid
        RETURNING id
        """,
        (encoded,),
    )
    marked = rows.fetchall()
    _ = raised(validated(marked, MarkedSymbols))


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
    _mark_exact(db, encoded=_paths(file.path for file in files))


def _stored(db: Connection) -> OrderedMapping[str, StoredFile]:
    return FrozenOrderedDict.of_pairs(
        (file.path, file)
        for file in fetch(
            db,
            schema=StoredFileRows,
            sql="SELECT path, hash, mtime_ns, size FROM graph_files",
        )
    )


def _fixture_edges(
    db: Connection,
    *,
    collection: PytestDiscovery,
) -> FrozenList[Edge]:
    requests = fetch(
        db,
        schema=FixtureRequestRows,
        sql="SELECT requester, name, kind FROM graph_requests",
    )
    if not requests:
        return FrozenList()
    items_stored = FrozenList.of(_stored(db))
    match parse_paths(items_stored):
        case InvalidPath():
            return FrozenList()
        case paths:
            fixtures = fetch(
                db,
                schema=FixtureRows,
                sql="SELECT id, name FROM graph_fixtures",
            )
            inherited = FrozenList.of(
                _edges(
                    db,
                    sql=SCIP_EDGES + " AND e.kind = ?",
                    parameters=(EdgeKind.IMPLEMENTS.value,),
                )
            )
            input_fixture_edges = fixture_edges(
                FrozenList.of(row.request for row in requests),
                fixtures=FrozenList.of(row.fixture for row in fixtures),
                tree=file_tree(paths),
                collection=collection,
                inherited=inherited,
            )
            return FrozenList.of(input_fixture_edges)


def _fixture_rows(
    db: Connection,
    *,
    encoded: str,
) -> tuple[FrozenList[FixtureRow], FrozenList[FixtureRequestRow]]:
    listed = (encoded,)
    return (
        fetch(
            db,
            schema=FixtureRows,
            sql="SELECT id, name FROM graph_fixtures WHERE path IN (SELECT value FROM json_each(?)) ORDER BY id",
            parameters=listed,
        ),
        fetch(
            db,
            schema=FixtureRequestRows,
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
CALLER_IDS: Final = """
WITH targets(id) AS (SELECT value FROM json_each(?)),
     names(name, only_target) AS (
        SELECT name, CASE WHEN count(*) = 1 THEN min(id) END
        FROM graph_symbols
        WHERE id IN targets AND kind IN (SELECT value FROM json_each(?))
        GROUP BY name
     )
SELECT e.src FROM graph_edges e JOIN graph_symbols s ON s.id = e.src
WHERE e.dst IN targets AND s.exact = 1
UNION
SELECT f.src FROM graph_fixture_edges f JOIN graph_symbols s ON s.id = f.src
WHERE f.dst IN targets
UNION
SELECT n.src FROM names JOIN graph_names n USING (name)
JOIN graph_symbols s ON s.id = n.src
WHERE s.exact = 0 AND n.src IS NOT names.only_target
AND n.path IN (SELECT value FROM json_each(?))
"""


def _stored_symbols(
    db: Connection,
    *,
    within: str | None,
) -> FrozenList[Symbol]:
    query = "SELECT s.payload FROM graph_symbols s"
    scope = " WHERE s.path IN (SELECT value FROM json_each(?))"
    order = " ORDER BY s.path, s.start_line, s.start_column, s.id"
    return FrozenList.of(
        _symbols(
            db,
            sql=query + scope + order if within is not None else query + order,
            parameters=(within,) if within is not None else (),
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
            return FrozenList.of(_edges(db, sql=SCIP_EDGES))
        case paths:
            return FrozenList.of(
                _edges(
                    db,
                    sql=SCIP_EDGES_TOUCHING,
                    parameters=(paths, paths, ID_SEPARATOR, AFTER_SEPARATOR),
                )
            )


def _grammars(db: Connection) -> OrderedSet[Grammar]:
    if not (found := SCHEMA.get(db, key=GRAMMARS)):
        return FrozenOrderedSet()
    return FrozenOrderedSet.of(Grammar(each) for each in found.split())


def _eligible(db: Connection, paths: Iterable[RepoPath]) -> str:
    indexed = _grammars(db)
    return _paths(
        str(path) for path in paths if links_by_name(path, indexed=indexed)
    )


def _named(
    db: Connection,
    *,
    paths: Iterable[RepoPath],
    sources: str | None = None,
) -> OrderedSequence[Edge]:
    scope = _eligible(db, paths)
    query = NAMED + " AND n.path" + IN_IDS
    from_sources = " AND n.src" + IN_IDS if sources is not None else ""
    pairs = fetch(
        db,
        schema=NamePairRows,
        sql=query + from_sources,
        parameters=(
            item for item in (DECLARATIONS, scope, sources) if item is not None
        ),
    )
    found = _by_id(
        db,
        symbol_ids=FrozenOrderedSet.of(pair.target for pair in pairs),
    )
    return name_edges(
        FrozenList.of(
            NameLink(src=pair.src, target=target)
            for pair in pairs
            if (target := found.get(pair.target)) is not None
        )
    )


def _literals(db: Connection, *, within: str | None) -> Literals:
    rows = fetch(
        db,
        schema=LiteralRows,
        sql="SELECT src, literal FROM graph_literals WHERE ? IS NULL OR path IN (SELECT value FROM json_each(?)) ORDER BY src, literal",
        parameters=(within, within),
    )
    grouped = FrozenList.of((row.src, row.literal) for row in rows) ^ related()
    return FrozenOrderedDict.of(grouped)


def _position_readers(
    db: Connection,
    *,
    within: str | None,
) -> OrderedSet[SymbolId]:
    rows = fetch(
        db,
        schema=PositionReaderRows,
        sql="SELECT src FROM graph_position_readers WHERE ? IS NULL OR path IN (SELECT value FROM json_each(?)) ORDER BY src",
        parameters=(within, within),
    )
    return FrozenOrderedSet.of(row.src for row in rows)


def _mentions(db: Connection, *, within: str | None) -> Mentions:
    return Mentions(
        literals=_literals(db, within=within),
        position_readers=FrozenOrderedSet.of(
            _position_readers(db, within=within)
        ),
    )


def _fixture_uses(db: Connection) -> FrozenList[Edge]:
    return FrozenList.of(
        _edges(
            db,
            sql=FIXTURE_USES,
            parameters=(EdgeKind.CALL.value, Evidence.FIXTURE.value),
        )
    )


def _direct_uses(db: Connection, *, sources: EditSources) -> Graph:
    modules = map(str, sources.modules)
    definitions = (
        _stored_symbols(db, within=_paths(modules)) if sources.modules else ()
    )
    seeds = sources.symbols | FrozenOrderedSet.of(
        symbol.id for symbol in definitions
    )
    ids = _ids(seeds)
    exact_and_uncertified_partial_rust = _edges(
        db,
        sql="""
        SELECT e.src, e.dst, e.kind, e.path, e.site,
            CASE WHEN s.exact = 1 THEN ? ELSE ? END AS evidence
        FROM graph_edges e JOIN graph_symbols s ON s.id = e.src
        WHERE e.src IN (SELECT value FROM json_each(?))
          AND (s.exact = 1 OR (s.path GLOB '*.rs'
              AND NOT EXISTS (SELECT 1 FROM graph_indexed i WHERE i.id = s.id)))
        """,
        parameters=(Evidence.SCIP.value, Evidence.NAME.value, ids),
    )
    fixtures = _edges(
        db,
        sql=FIXTURE_USES + " WHERE src" + IN_IDS,
        parameters=(EdgeKind.CALL.value, Evidence.FIXTURE.value, ids),
    )
    names = _named(db, paths=(seed.path for seed in seeds), sources=ids)
    combined_scip = chain(exact_and_uncertified_partial_rust, names, fixtures)
    edges = FrozenList.of(combined_scip)
    found = _by_id(db, symbol_ids=chain(seeds, (edge.dst for edge in edges)))
    symbols = FrozenList.of(found.values())
    return Graph.of(symbols=symbols, edges=edges)


def _file_imports(
    db: Connection,
    *,
    within: str,
    packages: PackageGraph,
) -> ImportRows:
    names = fetch(
        db,
        schema=SymbolImportRows,
        sql="SELECT DISTINCT n.path, s.id AS target FROM graph_names n JOIN graph_symbols f ON f.id = n.src JOIN graph_symbols s ON s.path = n.path AND s.name = n.name WHERE f.exact = 0 AND s.kind IN (SELECT value FROM json_each(?)) AND n.path IN (SELECT value FROM json_each(?))",
        parameters=(DECLARATIONS, within),
    )
    items_imported = FrozenList.of(_imported(db, within=within))
    files = FrozenList.of(_stored(db))
    return import_rows(
        items_imported,
        names=FrozenList.of(row.symbol_import for row in names),
        files=files,
        packages=packages,
    )


def _imported(db: Connection, *, within: str) -> Iterator[ImportedPath]:
    rows = fetch(
        db,
        schema=ImportedPathRows,
        sql="SELECT owner, target, anchor, users, deferred, member FROM graph_imports WHERE path IN (SELECT value FROM json_each(?))",
        parameters=(within,),
    )
    return (row.imported for row in rows)


def _unresolve(db: Connection) -> None:
    for statement in UNRESOLVE:
        _ = db.execute(statement)


def _resolution_key(packages: PackageGraph) -> str:
    return dumps((
        FrozenList.of(map(str, packages.python_roots)),
        FrozenList.of(
            (
                name,
                str(package.root.path),
                FrozenList.of(package.entries.items()),
            )
            for name, package in packages.packages.items()
        ),
    ))


def _unresolved(db: Connection) -> OrderedSequence[str]:
    return FrozenList.of(
        file.path
        for file in fetch(
            db,
            schema=StoredFileRows,
            sql="SELECT path, hash, mtime_ns, size FROM graph_files WHERE path NOT IN (SELECT path FROM graph_resolved)",
        )
    )


def _cache_imports(
    db: Connection,
    *,
    key: str,
    stale: OrderedSequence[str],
    rows: ImportRows,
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
        schema=ThirdPartyRows,
        sql="SELECT path, ecosystem, name, users FROM graph_third_party ORDER BY path, ecosystem, name",
    )
    files = fetch(
        db,
        schema=FileImportRows,
        sql="SELECT owner, target, deferred, member FROM graph_file_imports ORDER BY path, owner, target, deferred, member",
    )
    return ImportRows(
        files=FrozenList.of(
            FileImport(
                owner=row.owner,
                target=row.target,
                deferred=row.deferred,
                member=row.member,
            )
            for row in files
        ),
        third_party=FrozenOrderedDict.of_pairs(
            (path, FrozenOrderedDict.of_pairs(found))
            for path, found in (
                FrozenList.of(row.party for row in parties) ^ related()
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
    ordered = sorted(chain(cached.files, fresh.files), key=_import_order)
    ordered_items = sorted((cached.third_party | fresh.third_party).items())
    return ImportRows(
        files=FrozenList.of(ordered),
        third_party=FrozenOrderedDict.of_pairs(ordered_items),
    )


def _environment(
    db: Connection,
    *,
    listing: OrderedSequence[str],
    digest: Digest,
) -> Environment | None:
    plugins = SCHEMA.get(db, key="plugins")
    if SCHEMA.get(db, key="environment") != digest or plugins is None:
        return None
    modules = fetch(
        db,
        schema=ModuleRows,
        sql="SELECT module, package FROM graph_modules ORDER BY module, package",
    )
    packages = FrozenList.of((str(row.module), row.package) for row in modules)
    names = raised(PLUGINS.parse(plugins))
    return Environment(
        listing=FrozenList.of(listing),
        modules=FrozenOrderedDict.of(packages ^ related()),
        plugins=FrozenOrderedSet.of(names),
    )


def _keep_environment(
    db: Connection,
    *,
    environment: Environment,
    digest: Digest,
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
    plugins = FrozenList.of(environment.plugins)
    encoded = raised(PLUGINS.render(plugins))
    SCHEMA.set(db, key="plugins", value=encoded)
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
    cases = fetch(
        db, schema=CaseRows, sql=CASES_SQL, parameters=(str(row.test),)
    )
    return Recording(
        test=row.test,
        content=row.content,
        commit=row.at,
        module=row.module,
        cases=FrozenList.of(each.case for each in cases),
    )


@final
@record
class _Resolution:
    path: SyncedFilePath
    digest: Digest


class ProjectionFile(NamedTuple):
    path: SyncedFilePath
    digest: Digest
    node: Digest | None


type ProjectionFiles = FrozenList[ProjectionFile]
type ResolutionRows = FrozenList[_Resolution]


def _resolutions(db: Connection) -> OrderedMapping[SyncedFilePath, Digest]:
    return FrozenOrderedDict.of_pairs(
        (row.path, row.digest)
        for row in fetch(
            db,
            schema=ResolutionRows,
            sql="SELECT path, digest FROM graph_versions ORDER BY path",
        )
    )


def _replace_index(db: Connection, *, store: Store, resolved: Resolved) -> None:
    before = _resolutions(db)
    after = resolved.index.files
    changed = FrozenOrderedSet.of(
        path
        for path in chain(before, after)
        if before.get(path) != after.get(path)
    )
    bounds = FrozenList.of(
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
    fresh = FrozenList.of(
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
    _mark_exact(db, encoded=paths)


def _synced(db: Connection) -> Synced:
    rows = db.execute(
        "SELECT path, hash, node FROM graph_files ORDER BY path"
    ).fetchall()
    files = raised(validated(rows, ProjectionFiles))
    root = SCHEMA.get(db, key="index_root")
    fixtures = SCHEMA.get(db, key=FIXTURE_NAMES)
    source = SCHEMA.get(db, key=SOURCE_PARSER)
    parser = (
        Digest(source)
        if source
        and (root is None or source == SCHEMA.get(db, key=INDEX_PARSER))
        else None
    )
    return Synced(
        index=SCHEMA.get(db, key="stamp"),
        parser=parser,
        resolutions=FrozenOrderedDict.of(_resolutions(db)),
        files=FrozenOrderedDict.of_pairs(
            (file.path, file.digest) for file in files
        ),
        fixture_config=Digest(fixtures) if fixtures is not None else None,
        projection=content_digest(
            dumps((parser, root, fixtures, files)).encode()
        )
        if parser is not None and root is not None and fixtures is not None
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

    def definitions(self, targets: EditSources) -> OrderedSequence[Symbol]:
        symbols = _by_id(self.db, symbol_ids=targets.symbols)
        if not targets.modules:
            return FrozenList.of(symbols.values())
        within = _paths(map(str, targets.modules))
        members = _stored_symbols(self.db, within=within)
        return FrozenList(
            *members,
            *(
                symbol
                for sid, symbol in symbols.items()
                if sid.path not in targets.modules
            ),
        )

    def direct_uses(self, sources: EditSources) -> Graph:
        return _direct_uses(self.db, sources=sources)

    def covered(self, targets: OrderedSet[SymbolId]) -> OrderedSet[SymbolId]:
        rows = self.db.execute(
            "SELECT id FROM graph_symbols WHERE exact = 1 AND id IN (SELECT value FROM json_each(?))",
            (_ids(targets),),
        )
        found = rows.fetchall()
        marked = raised(validated(found, MarkedSymbols))
        return FrozenOrderedSet.of(symbol for [symbol] in marked)

    def mentions(self) -> Mentions:
        return _mentions(self.db, within=None)

    def _paths(self) -> Iterator[RepoPath]:
        return (
            path
            for name in self.root.files
            if isinstance(path := parse_path(name), RepoPath)
        )

    def _guesses(self) -> OrderedSequence[Edge]:
        return _named(self.db, paths=self._paths())

    def caller_ids(
        self,
        targets: OrderedSequence[SymbolId],
    ) -> Iterator[SymbolId]:
        paths = _eligible(self.db, self._paths())
        rows = self.db.execute(CALLER_IDS, (_ids(targets), DECLARATIONS, paths))
        found = rows.fetchall()
        marked = raised(validated(found, MarkedSymbols))
        return (symbol for [symbol] in marked)

    def symbol_edges(self) -> FrozenList[Edge]:
        db = self.db
        combined_touching = chain(
            _touching(db, within=None), self._guesses(), _fixture_uses(db)
        )
        return FrozenList.of(combined_touching)

    def source_imports(
        self,
        targets: OrderedSet[str],
    ) -> Iterable[ImportedPath]:
        rows = fetch(
            self.db,
            schema=ImportedPathRows,
            sql="SELECT owner, target, anchor, users, deferred, member FROM graph_imports WHERE anchor = ? AND target IN (SELECT value FROM json_each(?)) ORDER BY owner, target",
            parameters=(Anchor.SOURCES.value, _paths(targets)),
        )
        plugins = fetch(
            self.db,
            schema=FixtureRequestRows,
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
            else FrozenList.of(self.root.files)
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
        self,
        paths: OrderedSet[RepoPath],
        *,
        packages: PackageGraph,
    ) -> ChangedRows:
        within = _paths(str(path) for path in paths)
        db = self.db
        return ChangedRows(
            paths=FrozenOrderedSet.of(paths),
            imports=_file_imports(db, within=within, packages=packages),
            symbols=_stored_symbols(db, within=within),
            mentions=_mentions(db, within=within),
            touching=_touching(db, within=within),
            fixtures=_fixture_uses(db),
            guesses=FrozenOrderedSet.of(self._guesses()),
        )


class _GraphQueries(ABC):
    path: Path
    nodes: Path

    def is_exact(self, symbol_id: SymbolId) -> bool:
        with connect(self.path) as db:
            found = one(
                db,
                schema=ExactnessRows,
                sql="SELECT COALESCE(MAX(exact), 0) AS exact FROM graph_symbols WHERE id = ?",
                parameters=(str(symbol_id),),
            )
        return found.exact == 1

    def symbols_by_id(
        self,
        symbol_ids: Iterable[SymbolId],
    ) -> OrderedMapping[SymbolId, Symbol]:
        with connect(self.path) as db:
            return _by_id(db, symbol_ids=symbol_ids)

    def edges_to(
        self,
        symbol_id: SymbolId,
        *,
        kinds: Iterable[EdgeKind] | None = None,
    ) -> FrozenList[Edge]:
        with connect(self.path) as db:
            scip = _edges(
                db,
                sql="SELECT e.src, e.dst, e.kind, e.path, e.site FROM graph_edges e JOIN graph_symbols s ON s.id = e.src WHERE e.dst = ? AND s.exact = 1",
                parameters=(str(symbol_id),),
            )
            names = fetch(
                db,
                schema=NameUseRows,
                sql="SELECT n.src, n.path FROM graph_names n JOIN graph_symbols s ON s.id = n.src WHERE n.name = ? AND s.exact = 0",
                parameters=(symbol_id.name,),
            )
            indexed = _grammars(db)
        return edges_to(
            symbol_id,
            scip=FrozenList(
                *scip, *self._fixture_uses(FIXTURE_USES_TO, symbol_id=symbol_id)
            ),
            names=FrozenList.of(
                row.use
                for row in names
                if links_by_name(row.use.path, indexed=indexed)
            ),
            target=self.symbols_by_id((symbol_id,)).get(symbol_id),
            kinds=FrozenList.of(kinds) if kinds is not None else None,
        )

    def _fixture_uses(
        self,
        sql: str,
        *,
        symbol_id: SymbolId,
    ) -> FrozenList[Edge]:
        with connect(self.path) as db:
            return FrozenList.of(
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
            return FrozenList.of(
                _edges(
                    db,
                    sql="SELECT src, dst, kind, path, site FROM graph_edges WHERE src = ?",
                    parameters=(str(symbol_id),),
                )
            )

    def _named_targets(self, symbol_id: SymbolId) -> FrozenList[Symbol]:
        with connect(self.path) as db:
            return FrozenList.of(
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
        self,
        symbol_id: SymbolId,
        *,
        kinds: Iterable[EdgeKind] | None = None,
    ) -> FrozenList[Edge]:
        return of_kinds(
            FrozenList(
                *self._resolved_from(symbol_id),
                *self._fixture_uses(FIXTURE_USES_FROM, symbol_id=symbol_id),
            ),
            kinds=FrozenList.of(kinds) if kinds is not None else None,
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

    def file_imports(self, packages: PackageGraph) -> ImportRows:
        with self.pinned() as graph:
            return graph.file_imports(packages)

    def changed_rows(
        self,
        paths: OrderedSet[RepoPath],
        *,
        packages: PackageGraph,
    ) -> ChangedRows:
        with self.pinned() as graph:
            return graph.changed_rows(paths, packages=packages)

    @abstractmethod
    def pinned(self) -> AbstractContextManager[PinnedGraph]: ...


@final
@stateful
class GraphUpdate:
    db: Connection
    history: SQLiteHistory
    parser: Digest | None
    claim_cache: Path | None = None

    def _stamp(self, stamp: str | None) -> str | None:
        return (
            f"{self.parser}/{stamp}"
            if self.parser and stamp is not None
            else None
        )

    def load_index(
        self,
        stamp: str,
        *,
        contents: Callable[[], IndexInput],
    ) -> bool:
        db = self.db
        previous = self._previous()
        if previous == stamp:
            return False
        current = self._stamp(stamp)
        if (
            previous is None
            and self.claim_cache is not None
            and self.parser is not None
            and current is not None
        ):
            cache = ClaimResolution(path=self.claim_cache, parser=self.parser)
            resolved = cache.resolve(
                self.history, stamp=current, source=contents()
            )
        else:
            resolved = index_for(
                self.history,
                current,
                contents=contents,
                previous=self._stamp(previous),
            )
        _replace_index(db, store=self.history, resolved=resolved)
        SCHEMA.set(db, key="stamp", value=stamp)
        SCHEMA.set(db, key="index_root", value=resolved.id)
        SCHEMA.set(db, key=INDEX_PARSER, value=self.parser or "")
        SCHEMA.set(db, key=GRAMMARS, value=resolved.index.grammars)
        _ = db.execute("DELETE FROM graph_meta WHERE key = ?", (FIXTURE_NAMES,))
        return True

    def _insert_files(
        self,
        *,
        files: OrderedSequence[ReadFile],
        status: WorktreeStatus | None,
        prepared: ParsedFiles,
    ) -> int:
        if not files:
            return 0
        found = files_for(
            self.history,
            files,
            status=status,
            prepared=prepared,
            parser=self.parser,
        )
        _insert(self.db, files=files, found=found)
        return found.parsed

    def _previous(self) -> str | None:
        db = self.db
        if self.parser and self.parser == SCHEMA.get(db, key=INDEX_PARSER):
            return SCHEMA.get(db, key="stamp")
        return None

    def wants_index(self, stamp: str) -> bool:
        previous = self._previous()
        current = self._stamp(stamp)
        cached = previous is None and self.claim_cache is not None
        return previous != stamp and (
            current is None
            or cached
            or not self.history.target(f"indexes/2/{current}")
        )

    def _kept(
        self,
        prior: OrderedMapping[str, StoredFile],
    ) -> OrderedMapping[str, StoredFile]:
        if self.parser and self.parser == SCHEMA.get(
            self.db, key=SOURCE_PARSER
        ):
            return prior
        return FrozenOrderedDict()

    def unread(
        self,
        present: OrderedMapping[str, FileStat],
        *,
        status: WorktreeStatus | None = None,
    ) -> OrderedMapping[str, FileStat]:
        stored = self._kept(_stored(self.db))
        return to_read(stored, present=present, status=status)

    def _retained(
        self,
        prior: OrderedMapping[str, StoredFile],
    ) -> OrderedMapping[str, StoredFile]:
        kept = self._kept(prior)
        if not kept:
            SCHEMA.set(self.db, key=SOURCE_PARSER, value=self.parser or "")
        return kept

    def store(
        self,
        present: OrderedMapping[str, FileStat],
        *,
        read: ReadChanges,
        prepared: ParsedFiles = NO_PARSES,
        collection: PytestDiscovery = DEFAULT_DISCOVERY,
        status: WorktreeStatus | None = None,
    ) -> SyncReport:
        db = self.db
        prior = _stored(db)
        gone = removed(prior, present=present)
        stored = self._retained(prior)
        incoming = read(to_read(stored, present=present, status=status))
        fresh = changed(stored, read=incoming)
        encoded = _replaced_paths(prior, stored=stored, gone=gone, fresh=fresh)
        reshaped = (
            not stored
            or bool(gone)
            or any(file.path not in stored for file in fresh)
        )
        names = fixture_config(collection)
        relink = reshaped or SCHEMA.get(db, key=FIXTURE_NAMES) != names
        before = (
            _fixture_rows(db, encoded=encoded)
            if encoded is not None and not relink
            else None
        )
        if encoded is not None:
            _forget(db, encoded=encoded)
        _update_stats(db, files=touched(stored, read=incoming))
        parsed_count = self._insert_files(
            files=fresh, status=status, prepared=prepared
        )
        if reshaped:
            _unresolve(db)
        if relink or (
            encoded is not None and _fixture_rows(db, encoded=encoded) != before
        ):
            _link_fixtures(db, collection=collection)
            SCHEMA.set(db, key=FIXTURE_NAMES, value=names)
        return SyncReport(
            files=len(present), parsed=parsed_count, removed=len(gone)
        )


def parser_changed() -> HistoryError:
    return HistoryError(reason="Parser changed during graph update")


@contextmanager
def updating(store: GraphStore) -> Generator[GraphUpdate]:
    parser = parser_digest()
    with store.update(parser) as writer:
        try:
            yield writer
        finally:
            if parser is not None and parser != parser_digest():
                raise parser_changed()


@final
@record
class GraphStore(_GraphQueries):
    path: Path
    nodes: Path
    claim_cache: Path | None = None

    @classmethod
    def open(cls, path: Path) -> GraphStore:
        database = path.with_stem(f"{path.stem}.graph-v{SCHEMA.version}")
        SCHEMA.ensure(database)
        return cls(
            path=database,
            nodes=database.with_stem(f"{database.stem}.nodes"),
        )

    @contextmanager
    def update(self, parser: Digest | None) -> Generator[GraphUpdate]:
        with transaction(self.path) as db, connect(self.nodes) as objects:
            history = SQLiteHistory(db=objects)
            with history.writing():
                yield GraphUpdate(
                    db=db,
                    history=history,
                    parser=parser,
                    claim_cache=self.claim_cache,
                )

    def direct_uses(self, sources: EditSources) -> Graph:
        with connect(self.path) as db, db:
            _ = db.execute("BEGIN")
            return _direct_uses(db, sources=sources)

    def environment(
        self,
        listing: Iterable[str],
        *,
        digest: Digest,
        scan: Callable[[], Environment],
    ) -> Environment:
        with transaction(self.path) as db:
            match _environment(
                db, listing=FrozenList.of(listing), digest=digest
            ):
                case None:
                    scanned = scan()
                    _keep_environment(db, environment=scanned, digest=digest)
                    return scanned
                case kept:
                    return kept

    @override
    @contextmanager
    def pinned(self) -> Generator[PinnedGraph]:
        with connect(self.path) as db:
            _ = db.execute("BEGIN")
            yield PinnedGraph(db=db, path=self.path, root=_synced(db))

    def snapshot_stamp(self) -> str | None:
        return snapshot_stamp(self.path)

    @catching(DatabaseError, FailureError, OSError, ValueError)
    def read_snapshot(
        self,
        session: ExitStack,
        *,
        stamp: str,
    ) -> PinnedGraph | None:
        if self.snapshot_stamp() != stamp:
            return None
        db = session.enter_context(read_only(self.path))
        root = _synced(db)
        if self.snapshot_stamp() != stamp:
            return None
        return PinnedGraph(db=db, path=self.path, root=root)

    def synced(self) -> Synced:
        with self.pinned() as graph:
            return graph.root

    def index_stamp(self) -> str | None:
        with connect(self.path) as db:
            return SCHEMA.get(db, key="stamp")

    def record(self, run: str, *, recordings: Iterable[Recording]) -> None:
        entries = FrozenList.of(recordings)
        cases = FrozenList.of(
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
                db, schema=RecordingRows, sql=query, parameters=(str(run),)
            )
            return FrozenList.of(_recorded(db, row=row) for row in recorded)

    def recorded_tests(
        self,
        symbol_ids: Iterable[SymbolId],
    ) -> OrderedSequence[RecordedTest]:
        with connect(self.path) as db:
            found = fetch(
                db,
                schema=RecordedTestRows,
                sql="SELECT r.test, r.content, (SELECT json_group_array(DISTINCT j.value) FROM (SELECT c.ran FROM graph_cases c WHERE c.test = r.test UNION ALL SELECT r.module_ran) AS each_run, json_each(each_run.ran) j WHERE j.value IN (SELECT value FROM json_each(?))) AS ran FROM graph_recordings r ORDER BY r.test",
                parameters=(_ids(symbol_ids),),
            )
        return FrozenList.of(row.recorded for row in found)
