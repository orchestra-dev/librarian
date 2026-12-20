from itertools import accumulate, chain, repeat
from json import dumps
from sqlite3 import Connection, OperationalError
from typing import (
    Annotated,
    Final,
    Literal,
    NewType,
    Protocol,
    assert_never,
    final,
)
lazy from collections.abc import Callable, Iterable, Iterator
lazy from pathlib import Path

from pydantic import ConfigDict, Field, Json, TypeAdapter, ValidateAs
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
from std.result import Ok, catching
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.collection import DEFAULT_DISCOVERY, PytestDiscovery
from librarian.core.digests import Digest
from librarian.core.edges import Edge, EdgeKind, Evidence, Site, of_kinds
from librarian.core.fixtures import (
    Fixture,
    FixtureRequest,
    RequestKind,
    fixture_edges,
)
from librarian.core.graph import (
    NameLink,
    NameUse,
    SymbolImport,
    Walk,
    edges_from_names,
    edges_to,
    import_rows,
    name_edges,
    start_walk,
    step,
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
    WholeModule,
)
from librarian.core.languages import Grammar, parser_for
from librarian.core.lockfiles import Environment
from librarian.core.packages import PackageName
from librarian.core.resync import ChangedRows, Mentions, Synced, SyncedFilePath
from librarian.core.scip import (
    IndexContents,
    SymbolHashes,
    exact_symbols,
    indexed_grammars,
    indexed_hashes,
    links_by_name,
    symbol_hashes,
)
from librarian.core.selection import Graph, ImportRows
from librarian.core.symbols import (
    ID_SEPARATOR,
    Alias,
    Class,
    Constant,
    Contract,
    File,
    Function,
    Position,
    Span,
    SymbolId,
    SymbolKind,
    TopLevel,
    body_of,
    kind_of,
    signature_of,
)
from librarian.core.sync import (
    StoredFile,
    SyncReport,
    changed,
    parsed,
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
from librarian.shell.infrastructure.shared.database import (
    Parameters,
    connect,
    execute_schema,
    fetch,
    first,
    one,
    transaction,
)
from librarian.shell.wire import Listed, WireId, WirePath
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
    ParsedFile,
    ReadFile,
    WorktreeStatus,
)

SCHEMA_VERSION: Final = "25"
FIXTURE_NAMES: Final = "fixture_names"
SCHEMA: Final = """
CREATE TABLE IF NOT EXISTS graph_files (
    path     TEXT PRIMARY KEY,
    hash     TEXT NOT NULL,
    mtime_ns INTEGER NOT NULL,
    size     INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS graph_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS graph_indexed (
    id          TEXT PRIMARY KEY,
    header_hash TEXT NOT NULL,
    body_hash   TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS graph_symbols (
    id          TEXT PRIMARY KEY,
    path        TEXT NOT NULL,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL,
    header_hash TEXT NOT NULL,
    body_hash   TEXT NOT NULL,
    parent      TEXT,
    start_line  INTEGER,
    start_column INTEGER,
    end_line    INTEGER,
    end_column  INTEGER,
    name_line   INTEGER,
    name_column INTEGER,
    initializers TEXT,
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
"""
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
DROP: Final = """
DROP TABLE IF EXISTS graph_files;
DROP TABLE IF EXISTS graph_meta;
DROP TABLE IF EXISTS graph_indexed;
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
DROP TABLE IF EXISTS graph_ran;
DROP TABLE IF EXISTS graph_opened;
"""


@final
@record
class MetaValue:
    value: str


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


class Spanned(Protocol):
    @property
    def start_line(self) -> int: ...

    @property
    def start_column(self) -> int: ...

    @property
    def end_line(self) -> int: ...

    @property
    def end_column(self) -> int: ...


def _span(row: Spanned) -> Span:
    return Span(
        start=Position(line=row.start_line, column=row.start_column),
        end=Position(line=row.end_line, column=row.end_column),
    )


@final
@record
class FileRow:
    kind: Literal[SymbolKind.FILE]
    id: WireId
    parent: None
    start_line: None
    start_column: None
    end_line: None
    end_column: None
    name_line: None
    name_column: None
    signature: Literal[""]
    body: Digest
    initializers: None

    @property
    def symbol(self) -> File:
        return File(path=self.id.path, content=self.body)


@final
@record
class TopLevelRow:
    kind: Literal[SymbolKind.TOPLEVEL]
    id: WireId
    parent: None
    start_line: int
    start_column: int
    end_line: int
    end_column: int
    name_line: None
    name_column: None
    signature: Literal[""]
    body: Digest
    initializers: StoredIds

    @property
    def symbol(self) -> TopLevel:
        return TopLevel(
            path=self.id.path,
            span=_span(self),
            body=self.body,
            initializers=self.initializers,
        )


@final
@record
class FunctionRow:
    kind: Literal[SymbolKind.FUNCTION]
    id: WireId
    parent: WireId | None
    start_line: int
    start_column: int
    end_line: int
    end_column: int
    name_line: int
    name_column: int
    signature: Digest
    body: Digest
    initializers: None

    @property
    def symbol(self) -> Function:
        return Function(
            id=self.id,
            parent=self.parent,
            span=_span(self),
            name_at=Position(line=self.name_line, column=self.name_column),
            signature=self.signature,
            body=self.body,
        )


@final
@record
class ClassRow:
    kind: Literal[SymbolKind.CLASS]
    id: WireId
    parent: WireId | None
    start_line: int
    start_column: int
    end_line: int
    end_column: int
    name_line: int
    name_column: int
    signature: Digest
    body: Digest
    initializers: None

    @property
    def symbol(self) -> Class:
        return Class(
            id=self.id,
            parent=self.parent,
            span=_span(self),
            name_at=Position(line=self.name_line, column=self.name_column),
            signature=self.signature,
            body=self.body,
        )


@final
@record
class ContractRow:
    kind: Literal[SymbolKind.CONTRACT]
    id: WireId
    parent: WireId | None
    start_line: int
    start_column: int
    end_line: int
    end_column: int
    name_line: int
    name_column: int
    signature: Digest
    body: Literal[""]
    initializers: None

    @property
    def symbol(self) -> Contract:
        return Contract(
            id=self.id,
            parent=self.parent,
            span=_span(self),
            name_at=Position(line=self.name_line, column=self.name_column),
            signature=self.signature,
        )


@final
@record
class ConstantRow:
    kind: Literal[SymbolKind.CONSTANT]
    id: WireId
    parent: None
    start_line: int
    start_column: int
    end_line: int
    end_column: int
    name_line: int
    name_column: int
    signature: Digest
    body: Digest
    initializers: None

    @property
    def symbol(self) -> Constant:
        return Constant(
            id=self.id,
            span=_span(self),
            name_at=Position(line=self.name_line, column=self.name_column),
            signature=self.signature,
            body=self.body,
        )


@final
@record
class AliasRow:
    kind: Literal[SymbolKind.ALIAS]
    id: WireId
    parent: None
    start_line: int
    start_column: int
    end_line: int
    end_column: int
    name_line: int
    name_column: int
    signature: Digest
    body: Literal[""]
    initializers: None

    @property
    def symbol(self) -> Alias:
        return Alias(
            id=self.id,
            span=_span(self),
            name_at=Position(line=self.name_line, column=self.name_column),
            signature=self.signature,
        )


type SymbolRow = Annotated[
    FileRow
    | TopLevelRow
    | FunctionRow
    | ClassRow
    | ContractRow
    | ConstantRow
    | AliasRow,
    Field(discriminator="kind"),
]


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


def _stored_users(users: ImportUsers) -> str | None:
    match users:
        case WholeModule():
            return None
        case UsedBy(symbols=symbols):
            return dumps(FrozenList(map(str, symbols)))
        case _:
            assert_never(users)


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


@final
@record
class Placement:
    parent: SymbolId | None
    span: Span | None
    name_at: Position | None


UNPLACED: Final = Placement(parent=None, span=None, name_at=None)


def _placement(symbol: Symbol) -> Placement:
    match symbol:
        case (
            Function(parent=parent, span=span, name_at=name_at)
            | Class(parent=parent, span=span, name_at=name_at)
            | Contract(parent=parent, span=span, name_at=name_at)
        ):
            return Placement(parent=parent, span=span, name_at=name_at)
        case (
            Constant(span=span, name_at=name_at)
            | Alias(span=span, name_at=name_at)
        ):
            return Placement(parent=None, span=span, name_at=name_at)
        case TopLevel(span=span):
            return Placement(parent=None, span=span, name_at=None)
        case File():
            return UNPLACED
        case _:
            assert_never(symbol)


def _row(symbol: Symbol, *, path: RepoPath) -> FrozenList[str | int | None]:
    placement = _placement(symbol)
    parent, span, name_at = placement.parent, placement.span, placement.name_at
    return FrozenList((
        str(symbol.id),
        str(path),
        symbol.id.name,
        kind_of(symbol).value,
        signature_of(symbol),
        body_of(symbol),
        str(parent) if parent is not None else None,
        span.start.line if span is not None else None,
        span.start.column if span is not None else None,
        span.end.line if span is not None else None,
        span.end.column if span is not None else None,
        name_at.line if name_at is not None else None,
        name_at.column if name_at is not None else None,
        dumps(FrozenList(map(str, symbol.initializers)))
        if isinstance(symbol, TopLevel)
        else None,
    ))


DEFER: Final = ConfigDict(defer_build=True)

type SymbolRows = Listed[SymbolRow]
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
type MetaValueRows = Listed[MetaValue]
META_VALUES: Final = TypeAdapter[MetaValueRows](MetaValueRows, config=DEFER)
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
    return (
        row.symbol
        for row in fetch(
            db, adapter=SYMBOL_ROWS, sql=sql, parameters=parameters
        )
    )


def _by_id(
    db: Connection, *, symbol_ids: Iterable[SymbolId]
) -> OrderedMapping[SymbolId, Symbol]:
    found = _symbols(
        db,
        sql="SELECT s.id, s.kind, s.parent, s.start_line, s.start_column, s.end_line, s.end_column, s.name_line, s.name_column, s.initializers, s.header_hash AS signature, s.body_hash AS body FROM graph_symbols s WHERE s.id IN (SELECT value FROM json_each(?)) ORDER BY s.path, s.start_line, s.start_column, s.id",
        parameters=(_ids(symbol_ids),),
    )
    return FrozenOrderedDict((symbol.id, symbol) for symbol in found)


def _meta(db: Connection, *, key: str) -> str | None:
    found = first(
        db,
        adapter=META_VALUES,
        sql="SELECT value FROM graph_meta WHERE key = ?",
        parameters=(key,),
    )
    return found.value if found else None


@catching(OperationalError)
def _schema_version(db: Connection) -> str | None:
    return _meta(db, key="schema")


def schema_version(db: Connection) -> str | None:
    found = _schema_version(db)
    return found.value if isinstance(found, Ok) else None


def _migrate(path: Path) -> None:
    with transaction(path) as db:
        if schema_version(db) == SCHEMA_VERSION:
            return
        execute_schema(db, DROP + SCHEMA)
        _ = db.execute(
            "INSERT OR REPLACE INTO graph_meta VALUES ('schema', ?)",
            (SCHEMA_VERSION,),
        )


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


def _mark_exact(
    db: Connection, *, symbols: OrderedSequence[SymbolHashes]
) -> None:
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


def _owned_literals(contents: ParsedFile) -> Iterator[tuple[SymbolId, str]]:
    for src, literals in contents.literals.items():
        for literal in literals:
            yield src, literal


def _insert(db: Connection, *, files: Iterable[ReadFile]) -> None:
    found = FrozenList(
        (path, parsed(path, data=file.data, parsers=parser_for))
        for file in files
        if isinstance(path := parse_path(file.path), RepoPath)
    )
    _ = db.executemany(
        "INSERT OR REPLACE INTO graph_symbols VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
        (
            _row(symbol, path=path)
            for path, contents in found
            for symbol in contents.symbols
        ),
    )
    _ = db.executemany(
        "INSERT OR IGNORE INTO graph_names VALUES (?, ?, ?)",
        (
            (str(row.src), row.name, str(row.path))
            for _, contents in found
            for row in contents.names
        ),
    )
    _ = db.executemany(
        "INSERT OR IGNORE INTO graph_literals VALUES (?, ?, ?)",
        (
            (str(src), literal, str(path))
            for path, contents in found
            for src, literal in _owned_literals(contents)
        ),
    )
    _ = db.executemany(
        "INSERT OR IGNORE INTO graph_position_readers VALUES (?, ?)",
        (
            (str(src), str(path))
            for path, contents in found
            for src in contents.position_readers
        ),
    )
    _ = db.executemany(
        "INSERT OR IGNORE INTO graph_imports VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            (
                str(path),
                str(row.owner),
                row.target,
                row.anchor.value,
                _stored_users(row.users),
                row.deferred,
                row.member,
            )
            for path, contents in found
            for row in contents.imports
        ),
    )
    _ = db.executemany(
        "INSERT OR REPLACE INTO graph_fixtures VALUES (?, ?, ?)",
        (
            (str(fixture.id), fixture.name, str(path))
            for path, contents in found
            for fixture in contents.fixtures
        ),
    )
    _ = db.executemany(
        "INSERT OR IGNORE INTO graph_requests VALUES (?, ?, ?, ?)",
        (
            (
                str(request.requester),
                request.name,
                str(path),
                request.kind.value,
            )
            for path, contents in found
            for request in contents.requests
        ),
    )
    _ = db.executemany(
        "INSERT INTO graph_files VALUES (?, ?, ?, ?)",
        (
            (file.path, file.hash, file.stat.mtime_ns, file.stat.size)
            for file in files
        ),
    )
    _mark_exact(
        db,
        symbols=symbol_hashes(
            FrozenList(
                symbol for _, contents in found for symbol in contents.symbols
            )
        ),
    )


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
            sql="SELECT s.id, s.kind, s.parent, s.start_line, s.start_column, s.end_line, s.end_column, s.name_line, s.name_column, s.initializers, s.header_hash AS signature, s.body_hash AS body FROM graph_symbols s WHERE ? IS NULL OR s.path IN (SELECT value FROM json_each(?)) ORDER BY s.path, s.start_line, s.start_column, s.id",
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
    found = _meta(db, key=GRAMMARS) or ""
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
    return dumps(
        FrozenList(
            (name, str(package.root.path), FrozenList(package.entries.items()))
            for name, package in packages.packages.items()
        )
    )


def _set_meta(db: Connection, *, key: str, value: str) -> None:
    _ = db.execute(
        "INSERT OR REPLACE INTO graph_meta VALUES (?, ?)", (key, value)
    )


def _resolve(db: Connection, *, packages: PackageGraph) -> None:
    key = _resolution_key(packages)
    if _meta(db, key="packages") != key:
        _unresolve(db)
        _set_meta(db, key="packages", value=key)
    stale = FrozenList(
        file.path
        for file in fetch(
            db,
            adapter=STORED,
            sql="SELECT path, hash, mtime_ns, size FROM graph_files WHERE path NOT IN (SELECT path FROM graph_resolved)",
        )
    )
    if not stale:
        return
    rows = _file_imports(db, within=_paths(stale), packages=packages)
    _ = db.executemany(
        "INSERT INTO graph_resolved VALUES (?)", ((path,) for path in stale)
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
            (path, party.ecosystem.value, party.name, _stored_users(users))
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


def _environment(
    db: Connection, *, listing: OrderedSequence[str], digest: Digest
) -> Environment | None:
    plugins = _meta(db, key="plugins")
    if _meta(db, key="environment") != digest or plugins is None:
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
    _set_meta(db, key="plugins", value=dumps(FrozenList(environment.plugins)))
    _set_meta(db, key="environment", value=digest)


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
class GraphStore:
    path: Path

    @classmethod
    def open(cls, path: Path) -> GraphStore:
        database = path.with_stem(f"{path.stem}.graph-v{SCHEMA_VERSION}")
        _migrate(database)
        return cls(path=database)

    def load_index(
        self, stamp: str, *, contents: Callable[[], IndexContents]
    ) -> bool:
        with connect(self.path) as db:
            if _meta(db, key="stamp") == stamp:
                return False
        loaded = contents()
        with transaction(self.path) as db:
            _ = db.execute("DELETE FROM graph_edges")
            _ = db.execute("DELETE FROM graph_indexed")
            _ = db.executemany(
                "INSERT OR IGNORE INTO graph_edges VALUES (?, ?, ?, ?, ?)",
                (
                    (
                        str(edge.src),
                        str(edge.dst),
                        edge.kind.value,
                        str(edge.path),
                        edge.site.value,
                    )
                    for edge in loaded.edges
                ),
            )
            _ = db.executemany(
                "INSERT OR REPLACE INTO graph_indexed VALUES (?, ?, ?)",
                (
                    (str(hashes.id), hashes.signature, hashes.body)
                    for hashes in indexed_hashes(loaded.meta)
                ),
            )
            _ = db.execute(
                "INSERT OR REPLACE INTO graph_meta VALUES ('stamp', ?)",
                (stamp,),
            )
            _set_meta(
                db,
                key=GRAMMARS,
                value=" ".join(indexed_grammars(loaded.meta)),
            )
            _unresolve(db)
            _ = db.execute(
                "DELETE FROM graph_meta WHERE key = ?", (FIXTURE_NAMES,)
            )
            _mark_exact(
                db,
                symbols=FrozenList(
                    _hashes(
                        db,
                        sql="SELECT id, header_hash AS signature, body_hash AS body FROM graph_symbols",
                    )
                ),
            )
        return True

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
            _insert(db, files=fresh)
            reshaped = bool(gone) or any(
                file.path not in stored for file in fresh
            )
            if reshaped:
                _unresolve(db)
            names = dumps(
                FrozenList(
                    (
                        str(root),
                        settings.functions,
                        settings.files,
                        settings.paths,
                        settings.skipped,
                        FrozenList(map(str, settings.ignored)),
                        settings.ignored_globs,
                    )
                    for root, settings in collection.settings.items()
                )
            )
            if (
                reshaped
                or _meta(db, key=FIXTURE_NAMES) != names
                or _fixture_rows(db, paths=paths) != before
            ):
                _link_fixtures(db, collection=collection)
                _set_meta(db, key=FIXTURE_NAMES, value=names)
            return SyncReport(
                files=len(present), parsed=len(fresh), removed=len(gone)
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
                    sql="SELECT s.id, s.kind, s.parent, s.start_line, s.start_column, s.end_line, s.end_column, s.name_line, s.name_column, s.initializers, s.header_hash AS signature, s.body_hash AS body FROM graph_names n JOIN graph_symbols s ON s.name = n.name WHERE n.src = ? AND s.kind IN (SELECT value FROM json_each(?))",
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
        with connect(self.path) as db:
            return FrozenList(
                chain(_touching(db, within=None), _named(db), _fixture_uses(db))
            )

    def direct_uses(self, sources: EditSources) -> Graph:
        with connect(self.path) as db, db:
            _ = db.execute("BEGIN")
            return _direct_uses(db, sources=sources)

    def file_imports(self, packages: PackageGraph) -> ImportRows:
        with transaction(self.path) as db:
            _resolve(db, packages=packages)
            return _resolved_rows(db)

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

    def synced(self) -> Synced:
        with connect(self.path) as db:
            return Synced(
                index=_meta(db, key="stamp"),
                files=FrozenOrderedDict(
                    (SyncedFilePath(path), Digest(file.hash))
                    for path, file in _stored(db).items()
                ),
            )

    def changed_rows(
        self, paths: OrderedSet[RepoPath], *, packages: PackageGraph
    ) -> ChangedRows:
        within = _paths(str(path) for path in paths)
        with connect(self.path) as db:
            return ChangedRows(
                paths=FrozenOrderedSet(paths),
                imports=_file_imports(db, within=within, packages=packages),
                symbols=_stored_symbols(db, within=within),
                mentions=_mentions(db, within=within),
                touching=_touching(db, within=within),
                fixtures=_fixture_uses(db),
                guesses=FrozenOrderedSet(_named(db)),
            )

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

    def impact(
        self,
        symbol_ids: Iterable[SymbolId],
        *,
        depth: int | None = None,
        kinds: Iterable[EdgeKind] | None = None,
    ) -> FrozenOrderedDict[SymbolId, int]:
        selected_kinds = FrozenList(kinds) if kinds is not None else None

        def advance(walk: Walk, _: None) -> Walk:
            return step(
                walk,
                uses=FrozenOrderedDict(
                    (sid, self.edges_to(sid, kinds=selected_kinds))
                    for sid in walk.frontier
                ),
                depth=depth,
            )

        walks = accumulate(
            repeat(None),
            advance,
            initial=start_walk(FrozenList(symbol_ids), depth=depth),
        )
        return next(walk for walk in walks if not walk.frontier).reached
