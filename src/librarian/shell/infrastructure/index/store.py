from contextlib import AbstractContextManager, nullcontext
from functools import lru_cache, partial
from itertools import chain
from logging import getLogger
from pathlib import Path, PurePosixPath
from re import fullmatch
from sqlite3 import DatabaseError
from stat import S_ISREG
from subprocess import CalledProcessError, SubprocessError
from sys import executable
from typing import Final, Protocol, assert_never, final, override
lazy from collections.abc import Callable, Iterable, Iterator
lazy from sqlite3 import Connection

from std.codec import Json, Utf8
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.command import CommandFailed, detached
from std.effect import effect
from std.files import read, renamed, unlinked, write
from std.record import change, record, replace, stateful, to
from std.result import (
    Err,
    FailureError,
    Ok,
    Steps,
    catching,
    do,
    raised,
    value,
)
from std.schema import Malformed
lazy from std.result import Result

from librarian.core.dependencies import Dependency
from librarian.core.digests import (
    Digest,
    chunks_digest,
    content_digest,
    source_chunks,
)
from librarian.core.graph import NO_INDEX
from librarian.core.incremental import (
    AnalysisEnvironment,
    AnalysisIdentity,
    CommandRefresh,
    IndexChange,
    IndexPublication,
    PythonPatch,
    SourceSnapshots,
    analysis_identity,
    covers_inputs,
    known_columns,
    proposed,
    revision,
)
from librarian.core.index_parts import (
    NO_VALIDATIONS,
    CheckedProducts,
    CommandProofs,
    ValidatedDocuments,
    supports_documents,
)
from librarian.core.index_view import (
    IndexFailure,
    IndexStage,
    IndexState,
    IndexStatus,
    ordered_files,
)
from librarian.core.indexers import (
    NO_ENVIRONMENT,
    UNNAMED,
    FailedBuild,
    PythonEnvironment,
    compatible_index,
    dependency_identity,
    dependency_plan,
    indexer_pins,
)
from librarian.core.resync import IndexPolicy
from librarian.core.scip import (
    NO_CONTENTS,
    Decoded,
    Document,
    IndexContents,
    IndexManifest,
    IndexMeta,
    IndexUpdate,
    decode_index,
    document,
    document_blobs,
    index_meta,
    indexable,
    syntax_errors,
    unchanged,
)
from librarian.shell.file_reads import (
    FILE_BYTES,
    FILE_LSTAT,
    file_stamp,
    glob_paths,
    read_all,
    read_values,
)
from librarian.shell.history_objects import HistoryError, Object
from librarian.shell.index_command import REBUILD
from librarian.shell.index_inputs import (
    NO_INPUTS,
    DocumentBlob,
    Documents,
    IndexDocuments,
    IndexInput,
    ParsedInputs,
)
from librarian.shell.index_progress import record_stage, report
from librarian.shell.index_wire import (
    ANALYSIS,
    SNAPSHOT,
    DependencyIndex,
    EncodedMeta,
    StoredMeta,
    WireSnapshot,
    analysis_bytes,
    decoded_meta,
    dependency_bytes,
    dependency_manifest,
)
from librarian.shell.infrastructure.index.activity import IndexMonitor
from librarian.shell.infrastructure.index.commands import (
    ENVIRONMENT,
    INDEX,
    PACKAGES,
    ChangedProjectError,
    Indexer,
    IndexerError,
    ProcessIndexer,
    RustAnalyzerVersionError,
    staging_for,
)
from librarian.shell.infrastructure.index.inputs import stage_dependency
from librarian.shell.infrastructure.index.payload import (
    IndexPayload,
    InvalidAnalysisError,
    PayloadVersion,
    open_payload,
)
from librarian.shell.infrastructure.index.proofs import (
    GENERATION,
    PROOF_SUFFIX,
    CommandStore,
)
from librarian.shell.infrastructure.shared.database import selected, transaction
from librarian.shell.infrastructure.shared.files import (
    available,
    cache_home,
    ensure_directory,
    ensure_parents,
    read_optional,
    resolved,
    stat_optional,
    waiting,
)
from librarian.shell.process_environment import EnvironmentVariables
from librarian.shell.runtime import run
from librarian.shell.syntax import parser_digest
from librarian.shell.tracked_files import attempted_inputs
from librarian.shell.version import VERSION
lazy from librarian.core.indexers import Build, BuildSources, IndexPlan
lazy from librarian.core.scip import IndexRevision
lazy from librarian.core.sync import ParsedFiles
lazy from librarian.shell.infrastructure.index.runtime import ProjectedIndex

type DocumentReader = Callable[[bytes], Decoded[Document]]

DOCUMENT: Final = Json(Document, preserve_type=False)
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


def _read_document(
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


SOURCE: Final = "source"
STAMP_SEPARATOR: Final = ";"
META_FILE: Final = "index.scip.json"
STAGING: Final = "index.tmp"
LOCK: Final = "index.lock"
DEPENDENCY_CACHE: Final = "librarian/deps"


@final
@record
class Detached:
    arguments: FrozenList[str]
    log: Path


type Launch = Callable[[Detached], None]


def launch_detached(request: Detached) -> None:
    match detached(request.arguments, log=request.log) > run:
        case Err(error=OSError() as error):
            raise error
        case Err(error=CommandFailed() as failure):
            raise SubprocessError(failure.stderr)
        case _:
            pass


def unwrapped[T](decoded: Decoded[T]) -> T:
    match decoded:
        case Ok(value):
            return value
        case Err(failure):
            raise ValueError(failure.message)
        case _:
            assert_never(decoded)


@final
@record
class IndexPart:
    data: bytes
    stored: StoredMeta
    prefix: str = ""

    def versions(self) -> Iterator[DocumentBlob]:
        return (
            DocumentBlob(node=Object.of(blob), prefix=self.prefix)
            for blob in unwrapped(document_blobs(self.data))
        )


@final
@stateful
class _IndexReader:
    database: Path | None
    decode: DocumentReader
    retained: FrozenOrderedSet[Digest]
    snapshots: FrozenOrderedDict[Digest, Object]

    def snapshot(self, digest: Digest) -> WireSnapshot:
        match self.snapshots.get(digest):
            case None:
                raise HistoryError(reason=f"Missing parsed snapshot {digest}")
            case node:
                text = raised(Utf8.parse(node.data))
                return raised(SNAPSHOT.parse(text))

    def read(self, nodes: OrderedSequence[Object]) -> Documents:
        if (
            self.database is not None
            and (parser := parser_digest()) is not None
        ):
            loaded = self._cached(nodes, database=self.database, parser=parser)
            match loaded:
                case Ok():
                    return loaded.value
                case _:
                    pass
            getLogger(__name__).warning(
                "Unable to use SCIP document cache %s: %s",
                self.database,
                loaded.error,
            )
        return FrozenOrderedDict(
            (node.id, unwrapped(self.decode(node.data))) for node in nodes
        )

    @catching(DatabaseError)
    def _cached(
        self,
        nodes: OrderedSequence[Object],
        *,
        database: Path,
        parser: Digest,
    ) -> Documents:
        with transaction(database) as db:
            _ = db.execute(TABLE)
            _ = db.execute(
                "CREATE TEMP TABLE used (digest BLOB PRIMARY KEY) WITHOUT ROWID"
            )
            _ = db.executemany(
                "INSERT INTO used VALUES (?)",
                ((bytes.fromhex(key),) for key in self.retained),
            )
            _ = db.execute(
                "DELETE FROM scip_documents_v5 WHERE digest NOT IN (SELECT digest FROM used)"
            )
            documents = ((node, bytes.fromhex(node.id)) for node in nodes)
            return FrozenOrderedDict(
                (
                    node.id,
                    unwrapped(
                        _read_document(
                            node.data,
                            db=db,
                            decode=self.decode,
                            digest=digest,
                            parser=parser,
                        )
                    ),
                )
                for node, digest in documents
            )


NO_MOUNTS: Final = FrozenList[IndexPart]()


def index_documents(
    local: IndexPart,
    *,
    mounted: OrderedSequence[IndexPart] = NO_MOUNTS,
    database: Path | None = None,
    decode: DocumentReader = document,
    parsed: ParsedInputs = NO_INPUTS,
) -> IndexDocuments:
    parts = (local, *mounted)
    versions = FrozenList(
        version for part in parts for version in part.versions()
    )
    reader = _IndexReader(
        database=database,
        decode=decode,
        retained=FrozenOrderedSet(version.node.id for version in versions),
        snapshots=FrozenOrderedDict(
            (node.id, node) for part in parts for node in part.stored.snapshots
        ),
    )
    return IndexDocuments(
        versions=versions,
        meta=local.stored.meta.with_files(
            FrozenList(ref for part in parts for ref in part.stored.meta.files)
        ),
        stored=reader.snapshot,
        read=reader.read,
        parsed=parsed,
    )


@lru_cache(maxsize=128)
def _digest(path: Path, _stamp: str) -> Digest | None:
    data = read_optional(path)
    return content_digest(data) if data is not None else None


def _matches(path: Path, *, digest: Digest | None) -> bool:
    found = stat_optional(path)
    return (
        digest is not None
        and found is not None
        and S_ISREG(found.st_mode)
        and _digest(path, file_stamp(found)) == digest
    )


@final
@record
class Reference:
    identity: Digest
    generation: Digest
    parser: Digest | None


@final
@record
class Catalog:
    commit: str | None = None
    recent: FrozenList[Reference] = FrozenList()
    failed: FailedBuild | None = None

    def selected(self, entry: Reference, *, commit: str | None) -> Catalog:
        others = (ref for ref in self.recent if ref.identity != entry.identity)
        return Catalog(
            commit=commit,
            recent=FrozenList((entry, *others))[:RETAINED],
        )


@final
@record
class _FailureReport:
    stamp: str
    problem: IndexFailure


@final
@record
class _FailedInputs:
    stamp: str
    digest: Digest


RETAINED: Final = 4
CATALOG: Final = Json(Catalog, preserve_type=False)
FAILURE_REPORT: Final = Json(_FailureReport, preserve_type=False)
FAILED_INPUTS: Final = Json(_FailedInputs, preserve_type=False)
SNAPSHOTS: Final = "snapshots"


@final
@record
class _Verified:
    stamp: str
    node: Object


type VerifiedFiles = OrderedMapping[str, _Verified]


@catching(OSError)
def _snapshot_file(path: Path, *, previous: VerifiedFiles) -> _Verified:
    found = raised(FILE_LSTAT(path))
    if not S_ISREG(found.st_mode):
        raise InvalidAnalysisError(path)
    stamp = file_stamp(found)
    known = previous.get(path.name)
    if known is not None and known.stamp == stamp:
        return known
    data = raised(FILE_BYTES(path))
    node = Object.of(data)
    after = raised(FILE_LSTAT(path))
    if node.id != path.name or file_stamp(after) != stamp:
        raise InvalidAnalysisError(path)
    return _Verified(stamp=stamp, node=node)


@effect
async def _write_snapshots(
    root: Path,
    additions: OrderedSequence[Object],
) -> Ok[None]:
    for item in additions:
        path = root / item.id
        raised(await (item.data >> write(bytes, mode="replace") >> path))
    return Ok(None)


@final
class _Snapshots:
    def __init__(self, directory: Path) -> None:
        self.root = directory / SNAPSHOTS
        self.previous: VerifiedFiles = FrozenOrderedDict()

    def _observed(self, keys: Iterable[Digest]) -> VerifiedFiles:
        read_file = partial(_snapshot_file, previous=self.previous)
        return read_values(self.root, keys, reader=read_file)

    def _required(self, meta: IndexManifest) -> StoredMeta:
        keys = FrozenOrderedSet(ref.digest for ref in meta.files)
        if not all(fullmatch(GENERATION, key) for key in keys):
            raise InvalidAnalysisError(self.root)
        found = self._observed(keys)
        self.previous = found
        snapshots = FrozenList(
            file.node
            for ref in meta.files
            if (file := found.get(ref.digest)) is not None
        )
        if len(snapshots) != len(meta.files):
            raise InvalidAnalysisError(self.root)
        return StoredMeta(meta=meta, snapshots=snapshots)

    def stored(self, meta: IndexManifest) -> StoredMeta | None:
        match catching(OSError)(self._required)(meta):
            case Ok(stored):
                return stored
            case _:
                return None

    def install(self, items: OrderedSequence[Object]) -> None:
        if not items:
            return
        ensure_directory(self.root.parent)
        ensure_directory(self.root)
        additions = FrozenOrderedSet(item.id for item in items)
        found = self._observed(additions)
        if missing := FrozenList(
            item for item in items if item.id not in found
        ):
            value(_write_snapshots(self.root, missing) > run)
        if found:
            self.previous = FrozenOrderedDict.of(self.previous) | found

    def publish(self, meta: IndexUpdate) -> EncodedMeta:
        encoded = EncodedMeta.of(meta)
        self.install(encoded.additions)
        _ = self._required(encoded.manifest)
        return encoded


@final
@record
class _Selected:
    meta: IndexManifest
    dependencies: FrozenList[DependencyIndex]


@final
@record
class Published:
    entry: Reference
    parsed: ParsedInputs = NO_INPUTS


@final
@stateful
class Analysis:
    entry: Reference
    payload: IndexPayload
    stored: StoredMeta
    dependencies: FrozenList[DependencyIndex]
    parsed: ParsedInputs = NO_INPUTS

    @property
    def data(self) -> bytes:
        return raised(self.payload.validated() > run)

    @override
    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Analysis)
            and self.entry == other.entry
            and self.stored == other.stored
            and self.dependencies == other.dependencies
            and self.parsed == other.parsed
        )

    @override
    def __hash__(self) -> int:
        return hash(self.entry)


@final
@record
class _AnalysisRead:
    path: Path
    entry: Reference
    commit: str | None
    stamp: str


@do
def _analysis(request: _AnalysisRead) -> Steps[_Selected | None, Malformed]:
    path = request.path
    entry = request.entry
    payload = read_optional(path)
    if payload is None or content_digest(payload) != entry.generation:
        return None
    text = yield from Utf8.parse(payload)
    wire = yield from ANALYSIS.parse(text)
    if wire.identity != entry.identity:
        return None
    revision = wire.meta.revision
    if revision is not None and revision.context.parser != entry.parser:
        return None
    return _Selected(
        meta=replace(wire.meta, commit=request.commit),
        dependencies=FrozenList(each.indexed for each in wire.dependencies),
    )


@final
class AnalysisStore:
    def __init__(self, *, path: Path) -> None:
        self.path: Final = path
        self.directory: Final = path.with_name(f"{path.name}.analyses-v5")
        self.catalog_path: Final = self.directory / "catalog.json"
        self.failure_path: Final = self.directory / "failure.json"
        self.inputs_path: Final = self.directory / "failed-inputs.json"
        self.lock_path: Final = path.with_name(f"{path.name}.lock")
        self.log_path: Final = path.with_name(f"{path.name}.log")
        self.monitor: Final = IndexMonitor(
            path=path.with_name(f"{path.name}.claim.json")
        )
        self._read = lru_cache(maxsize=1)(_analysis)
        self._verified: PayloadVersion | None = None
        self.snapshots: Final = _Snapshots(self.directory)

    def catalog(self) -> Catalog:
        found = self.catalog_path >> read(CATALOG) > run
        return found.value if isinstance(found, Ok) else Catalog()

    def failure_stamp(self, catalog: Catalog) -> str | None:
        if catalog.failed is None:
            return None
        found = stat_optional(self.catalog_path)
        return file_stamp(found) if found is not None else None

    def superseded(self, catalog: Catalog, *, stamp: str | None) -> bool:
        return catalog != self.catalog() or self.failure_stamp(catalog) != stamp

    def reported(
        self,
        stamp: str | None,
    ) -> tuple[IndexFailure | None, Digest | None]:
        if stamp is None:
            return None, None
        report = self.failure_path >> read(FAILURE_REPORT) > run
        inputs = self.inputs_path >> read(FAILED_INPUTS) > run
        return (
            report.value.problem
            if isinstance(report, Ok) and report.value.stamp == stamp
            else None,
            inputs.value.digest
            if isinstance(inputs, Ok) and inputs.value.stamp == stamp
            else None,
        )

    def failure(
        self,
        failed: FailedBuild,
        *,
        problem: IndexFailure,
        inputs: Digest | None,
    ) -> None:
        ensure_directory(self.directory)
        revised_catalog = change(self.catalog(), to(Catalog, failed=failed))
        self._save(revised_catalog)
        stamp = self.failure_stamp(revised_catalog)
        if stamp is None:
            return
        report = _FailureReport(stamp=stamp, problem=problem)
        _ = (
            report >> write(FAILURE_REPORT, mode="replace") >> self.failure_path
            > run
        )
        if inputs is None:
            return
        recorded = _FailedInputs(stamp=stamp, digest=inputs)
        _ = (
            recorded >> write(FAILED_INPUTS, mode="replace") >> self.inputs_path
            > run
        )

    def _save(self, catalog: Catalog) -> None:
        raised(
            catalog >> write(CATALOG, mode="replace") >> self.catalog_path > run
        )

    def current(self) -> Analysis | None:
        return self.selected(self.catalog())

    def last_build(self) -> Build | None:
        catalog = self.catalog()
        if catalog.failed is not None:
            return catalog.failed
        found = self.selected(catalog)
        return found.stored.meta if found is not None else None

    def selected(
        self,
        catalog: Catalog,
        *,
        published: Published | None = None,
    ) -> Analysis | None:
        selected = next(iter(catalog.recent), None)
        return (
            self.open(selected, commit=catalog.commit, published=published)
            if selected is not None
            else None
        )

    def open(
        self,
        entry: Reference,
        *,
        commit: str | None,
        published: Published | None = None,
    ) -> Analysis | None:
        fresh = (
            published
            if published is not None and published.entry == entry
            else None
        )
        if (
            not fullmatch(GENERATION, entry.generation)
            or entry.parser != parser_digest()
            or (entry.parser is None and fresh is None)
        ):
            return None
        path = self.directory / f"{entry.generation}.json"
        found = stat_optional(path)
        if found is None or not S_ISREG(found.st_mode):
            return None
        request = _AnalysisRead(
            path=path, entry=entry, commit=commit, stamp=file_stamp(found)
        )
        match self._read(request):
            case Ok(_Selected() as selected):
                return self._opened(
                    request,
                    selected,
                    parsed=fresh.parsed if fresh is not None else NO_INPUTS,
                )
            case _:
                return None

    def _opened(
        self,
        request: _AnalysisRead,
        selected: _Selected,
        *,
        parsed: ParsedInputs,
    ) -> Analysis | None:
        digest = selected.meta.data
        if digest is None:
            return None
        attempt = open_payload(
            request.path.with_suffix(".scip"),
            digest=digest,
            previous=self._verified,
        )
        match attempt > run:
            case Ok(payload) if stored := self.snapshots.stored(selected.meta):
                self._verified = payload.version
                return Analysis(
                    entry=request.entry,
                    payload=payload,
                    stored=stored,
                    dependencies=selected.dependencies,
                    parsed=parsed,
                )
            case _:
                return None

    def publish(
        self,
        staging: Path,
        *,
        identity: Digest,
        meta: IndexUpdate,
        dependencies: OrderedSequence[DependencyIndex],
        parsed: ParsedInputs = NO_INPUTS,
    ) -> Published:
        if not _matches(staging, digest=meta.data):
            raise InvalidAnalysisError(staging)
        ensure_directory(self.directory)
        encoded = self.snapshots.publish(meta)
        payload = analysis_bytes(
            identity, meta=encoded.manifest, dependencies=dependencies
        )
        parser = (
            meta.revision.context.parser
            if meta.revision is not None
            else parser_digest()
        )
        entry = Reference(
            identity=identity, generation=content_digest(payload), parser=parser
        )
        target = self.directory / entry.generation
        raised(renamed(staging, to=target.with_suffix(".scip")) > run)
        raised(
            payload
            >> write(bytes, mode="replace")
            >> target.with_suffix(".json")
            > run
        )
        self.select(entry, commit=meta.commit)
        return Published(
            entry=entry,
            parsed=change(
                parsed, to(ParsedInputs, snapshots=encoded.snapshots)
            ),
        )

    def select(self, entry: Reference, *, commit: str | None) -> None:
        catalog = self.catalog()
        selected = catalog.selected(entry, commit=commit)
        if selected != catalog:
            self._save(selected)
        if catalog.failed is not None:
            _ = self.failure_path >> unlinked > run
            _ = self.inputs_path >> unlinked > run
        retained = FrozenOrderedSet(ref.generation for ref in selected.recent)
        for path in value(glob_paths(self.directory, "*") > run):
            if (
                path.suffix in {".json", ".scip", PROOF_SUFFIX}
                and path.stem not in retained
                and fullmatch(GENERATION, path.stem)
            ):
                _ = path >> unlinked > run


def _index_stamp(path: Path, meta: Path) -> str:
    data = stat_optional(path)
    if data is None or not S_ISREG(data.st_mode):
        return NO_INDEX
    found = stat_optional(meta)
    return (
        f"{file_stamp(found)}:{file_stamp(data)}"
        if found is not None and S_ISREG(found.st_mode)
        else NO_INDEX
    )


def first_compilation(index: IndexFiles, *, state: IndexState) -> bool:
    empty = IndexState(
        stamp=NO_INDEX, dependencies=FrozenList(), built=None, last=None
    )
    if index.supplied is not None or state != empty:
        return False
    store = index.store
    for path in (
        store.catalog_path,
        store.failure_path,
        store.inputs_path,
        store.path,
    ):
        match FILE_LSTAT(path):
            case Err(FileNotFoundError()):
                pass
            case _:
                return False
    return True


def dependency_cache(environment: EnvironmentVariables) -> Path:
    return cache_home(environment) / DEPENDENCY_CACHE


def _mounted_sources(
    dependency: Dependency,
    *,
    sources: OrderedMapping[str, bytes],
) -> OrderedMapping[str, bytes]:
    return FrozenOrderedDict(
        (dependency.mounted(path), data) for path, data in sources.items()
    )


@final
@stateful
class _CachedDependency:
    node: Object
    snapshots: _Snapshots


@lru_cache(maxsize=1)
def _dependency_data(
    selected: OrderedMapping[Path, str],
) -> OrderedMapping[Path, _CachedDependency]:
    return FrozenOrderedDict(
        (
            entry,
            _CachedDependency(
                node=Object.of(data), snapshots=_Snapshots(entry)
            ),
        )
        for entry, stamp in selected.items()
        if stamp != NO_INDEX
        and (data := read_optional(entry / INDEX)) is not None
    )


def _dependency_part(
    entry: Path,
    *,
    dependency: Dependency,
    cached: _CachedDependency | None,
) -> IndexPart | None:
    if cached is None:
        return None
    if (
        (meta := decoded_meta(read_optional(entry / META_FILE)))
        and meta.data == cached.node.id
        and meta.commands == dependency_identity(dependency)
        and (stored := cached.snapshots.stored(meta))
    ):
        return IndexPart(
            stored=stored, data=cached.node.data, prefix=dependency.mounted("")
        )
    return None


@final
@record
class _Mount:
    dependency: Dependency
    stamp: str
    part: IndexPart | None


def _publish_dependency(entry: Path, *, work: Path, meta: IndexUpdate) -> None:
    written = work / META_FILE
    payload = dependency_bytes(_Snapshots(entry).publish(meta).manifest)
    raised(payload >> write(bytes) >> written > run)
    raised(renamed(work / STAGING, to=entry / INDEX) > run)
    raised(renamed(written, to=entry / META_FILE) > run)


@final
@record
class DependencyIndexes:
    path: Path

    def _entry(self, indexed: DependencyIndex) -> Path:
        dependency = indexed.dependency
        return (
            self.path
            / dependency.name
            / dependency.pin
            / dependency.environment
            / indexed.digest
        )

    def mounts(
        self,
        dependencies: OrderedSequence[DependencyIndex],
    ) -> Iterator[_Mount]:
        entries = FrozenOrderedDict(
            (self._entry(indexed), indexed) for indexed in dependencies
        )
        selected = FrozenOrderedDict(
            (entry, _index_stamp(entry / INDEX, entry / META_FILE))
            for entry in entries
        )
        data = _dependency_data(selected)
        for entry, indexed in entries.items():
            stamp = selected.get(entry, NO_INDEX)
            part = _dependency_part(
                entry, dependency=indexed.dependency, cached=data.get(entry)
            )
            yield _Mount(
                dependency=indexed.dependency,
                stamp=f"{indexed.digest}:{stamp if part is not None else NO_INDEX}",
                part=part,
            )

    def _built(
        self,
        root: Path,
        *,
        indexed: DependencyIndex,
        environment: PythonEnvironment,
        sources: OrderedMapping[str, bytes],
        indexer: Indexer,
    ) -> bool:
        dependency = indexed.dependency
        entry = self._entry(indexed)
        with staging_for(entry) as work:
            source = work / SOURCE
            raised(stage_dependency(source, sources=sources) > run)
            staging = work / STAGING
            built = catching(OSError, SubprocessError)(
                indexer.index_dependency
            )(
                root,
                dependency=dependency,
                environment=environment,
                source=source,
                output=staging,
            )
            data = None if isinstance(built, Err) else read_optional(staging)
            if data is None:
                return False
            match decode_index(data):
                case Ok(documents):
                    pass
                case _:
                    return False
            mounted = _mounted_sources(dependency, sources=sources)
            commands = dependency_identity(dependency)
            valid = known_columns(
                documents,
                commands=commands,
                sources=mounted,
                prefix=dependency.mounted(""),
            )
            if valid:
                meta = index_meta(
                    None, commands=commands, sources=mounted, data=data
                )
                _publish_dependency(entry, work=work, meta=meta)
            return valid

    def build(
        self,
        root: Path,
        *,
        dependency: Dependency,
        indexer: Indexer,
        environment: PythonEnvironment,
        parser: Digest | None,
    ) -> DependencyIndex | None:
        installed = ordered_files(dependency)
        sources = read_all(Path(installed.location), installed.files)
        if len(sources) != len(installed.files):
            return None
        syntax = source_chunks(
            "parser", data=parser.encode() if parser is not None else None
        )
        indexed = DependencyIndex(
            dependency=installed,
            digest=chunks_digest(
                chain(
                    syntax,
                    (raised(PACKAGES.render(environment.packages)).encode(),),
                    (
                        chunk
                        for path in installed.files
                        for chunk in source_chunks(path, data=sources.get(path))
                    ),
                )
            ),
        )
        entry = self._entry(indexed)
        ensure_parents(entry)
        with waiting(entry / LOCK):
            return (
                indexed
                if (
                    parser is not None and self._fresh(indexed, sources=sources)
                )
                or self._built(
                    root,
                    indexed=indexed,
                    environment=environment,
                    sources=sources,
                    indexer=indexer,
                )
                else None
            )

    def _fresh(
        self,
        indexed: DependencyIndex,
        *,
        sources: OrderedMapping[str, bytes],
    ) -> bool:
        [mounted] = self.mounts(FrozenList((indexed,)))
        part = mounted.part
        return part is not None and unchanged(
            part.stored.meta,
            commands=part.stored.meta.commands,
            sources=_mounted_sources(indexed.dependency, sources=sources),
        )


def _failure(
    stage: IndexStage,
    error: OSError | SubprocessError | FailureError,
) -> IndexFailure:
    match error:
        case ChangedProjectError():
            return IndexFailure(stage=IndexStage.INPUTS)
        case IndexerError(pin=pin, problem=problem):
            return change(
                _failure(stage, problem), to(IndexFailure, indexer=pin)
            )
        case CalledProcessError(returncode=status):
            return IndexFailure(stage=stage, status=status)
        case RustAnalyzerVersionError():
            return IndexFailure(stage=IndexStage.VERSION)
        case _:
            return IndexFailure(stage=stage)


@final
@record
class _Analyzed:
    publication: IndexPublication
    retained: ValidatedDocuments = NO_VALIDATIONS

    def remember(self, generation: Digest, *, job: _Job) -> None:
        if job.commands is None:
            return
        view = job.projection
        proofs = CommandProofs.published(
            generation,
            product=self.publication,
            selection=view.inputs.selection
            if view is not None
            else FrozenOrderedDict(),
            inputs=job.proofs,
            retained=self.retained,
        )
        if proofs is not None:
            job.commands.save(proofs)


type Product = _Analyzed | IndexFailure


@final
@stateful
class _Job:
    root: Path
    plan: IndexPlan
    taken: BuildSources
    indexer: Indexer
    mounted: FrozenList[DependencyIndex]
    identity: AnalysisIdentity
    prepared: PythonEnvironment | None
    previous: Analysis | None
    proofs: FrozenOrderedDict[str, Digest]
    commands: CommandStore | None
    history: Callable[[IndexRevision], IndexManifest | None]
    verified: ValidatedDocuments = NO_VALIDATIONS

    def _output(
        self,
        plan: IndexPlan,
        *,
        staging: Path,
    ) -> FrozenList[bytes] | IndexFailure:
        if not plan.commands:
            return FrozenList()
        if self.prepared is not None:
            prepared = self.prepared
        else:
            prepare = catching(OSError, SubprocessError, FailureError)(
                self.indexer.prepare
            )
            match prepare(self.root, plan=plan):
                case Err(error):
                    return _failure(IndexStage.PREPARATION, error)
                case ready:
                    prepared = ready.value
        execute = catching(OSError, SubprocessError, FailureError)(
            self.indexer.index
        )
        match execute(self.root, plan=plan, output=staging, prepared=prepared):
            case Err(error):
                return _failure(IndexStage.COMMAND, error)
            case attempted:
                return attempted.value

    @property
    def projection(self) -> ProjectedIndex | None:
        match self.indexer:
            case ProcessIndexer(projection=view):
                return view
            case _:
                return None

    def inputs_intact(self) -> bool:
        view = self.projection
        return view is None or view.inputs.intact(self.root)

    def _unchanged(self) -> bool:
        view = self.projection
        if (self.verified or (view is not None and view.retained)) and (
            self.commands is None or not self.commands.current()
        ):
            return False
        match self.indexer:
            case ProcessIndexer(
                projection=view, directories=reads, policy=policy
            ) if view is not None:
                if policy is IndexPolicy.CLAIM:
                    return view.inputs.after_cargo(
                        self.root
                    ) and view.runtimes_intact(reads=reads)
                return view.intact(reads=reads)
            case _:
                return True

    def with_proofs(self) -> _Job:
        match self.indexer, self.previous, self.commands:
            case (
                ProcessIndexer(
                    policy=IndexPolicy.CLAIM, projection=view
                ) as indexer,
                Analysis() as previous,
                CommandStore() as commands,
            ) if previous.dependencies == self.mounted:
                pass
            case _:
                return self
        generation = previous.entry.generation
        remembered = commands.load(generation)
        if remembered is None:
            return self
        verified = remembered.verified(
            previous.stored.meta,
            commands=self.plan.commands,
            parser=self.identity.context.parser,
            sources=self.taken.sources,
        )
        if view is None:
            return change(self, to(_Job, verified=verified))
        parts = remembered.matching(
            generation, read=previous.payload.region, inputs=self.proofs
        )
        retained = change(
            view, to(ProjectedIndex, retained=FrozenOrderedDict(parts))
        )
        return change(
            self,
            to(
                _Job,
                indexer=change(
                    indexer, to(ProcessIndexer, projection=retained)
                ),
                verified=verified,
            ),
        )

    def parser_intact(self) -> bool:
        return self.identity.context.parser == parser_digest()

    def invalidated(self) -> IndexFailure | None:
        if not self.inputs_intact():
            return IndexFailure(stage=IndexStage.INPUTS)
        if not self.parser_intact():
            return IndexFailure(stage=IndexStage.PARSER)
        return None

    def compatible(self, analysis: Analysis) -> bool:
        recorded = analysis.stored.meta
        return (
            self.identity.context.parser is not None
            and recorded.commands == self.plan.commands
            and compatible_index(recorded)
            and self.identity.matches(recorded)
            and analysis.dependencies == self.mounted
        )

    def retained(self, store: AnalysisStore) -> Analysis | None:
        catalog = store.catalog()
        entries = (
            catalog.recent
            if len(indexer_pins(self.plan.commands)) == len(self.plan.commands)
            else catalog.recent[:1]
        )
        for entry in entries:
            if entry.identity != self.identity.exact:
                continue
            found = store.open(entry, commit=self.taken.commit)
            if (
                found is not None
                and self.compatible(found)
                and covers_inputs(
                    found.stored.meta, plan=self.plan, taken=self.taken
                )
            ):
                return found
        return None

    def analyzed(
        self,
        taken: BuildSources,
        *,
        staging: Path,
    ) -> Product:
        previous = self.previous
        if previous is None or not self.compatible(previous):
            product = self.complete(staging)
        else:
            recorded = previous.stored.meta
            match self._proposal(previous, taken=taken):
                case None:
                    product = self.complete(staging)
                case IndexChange() as change:
                    ready = change.prepare(recorded, taken=taken)
                    if not self.inputs_intact():
                        return IndexFailure(stage=IndexStage.INPUTS)
                    return _Analyzed(publication=ready)
                case update:
                    product = self._changed(
                        update, recorded=recorded, staging=staging
                    )
        match product:
            case IndexFailure():
                return product
            case _ if self._unchanged():
                return product
            case _:
                return IndexFailure(stage=IndexStage.INPUTS)

    def _proposal(
        self,
        previous: Analysis,
        *,
        taken: BuildSources,
    ) -> PythonPatch | CommandRefresh | IndexChange | None:
        match previous.payload.validated() > run:
            case Ok(data):
                return proposed(
                    self.plan,
                    taken=taken,
                    recorded=previous.stored.meta,
                    data=data,
                )
            case _:
                return None

    def _changed(
        self,
        update: CommandRefresh | PythonPatch,
        *,
        recorded: IndexManifest,
        staging: Path,
    ) -> Product:
        match self._output(
            update.plan, staging=staging.with_suffix(".partial")
        ):
            case IndexFailure() as failure:
                return failure
            case [patch]:
                result = update.apply(patch, taken=self.taken)
            case _:
                return IndexFailure(stage=IndexStage.OUTPUT)
        match result, update:
            case None, CommandRefresh():
                return self._completed_pair(
                    update, output=patch, staging=staging
                )
            case None, _:
                return self.complete(staging)
            case _:
                return _Analyzed(
                    publication=result.prepare(recorded, taken=self.taken)
                )

    def _completed_pair(
        self,
        update: CommandRefresh,
        *,
        output: bytes,
        staging: Path,
    ) -> Product:
        match self._output(update.companion, staging=staging):
            case IndexFailure() as failure:
                return failure
            case [other]:
                parts = update.assembled(output, companion=other)
                return self._product(parts)
            case _:
                return IndexFailure(stage=IndexStage.OUTPUT)

    def complete(self, staging: Path) -> Product:
        match self._output(self.plan, staging=staging):
            case IndexFailure() as failure:
                return failure
            case fresh:
                return self._product(fresh)

    def _product(
        self,
        outputs: OrderedSequence[bytes],
    ) -> Product:
        plan = self.plan
        record_stage("Validating compiler documents and source positions")
        checked = CheckedProducts.of(
            outputs, plan=plan, identity=self.identity, verified=self.verified
        )
        if checked is None:
            return IndexFailure(stage=IndexStage.OUTPUT)
        products = checked.products
        data = b"".join(outputs)
        documents = FrozenList(products.documents())
        paths = chain(indexable(documents), checked.retained.values())
        indexed = FrozenOrderedSet(paths)
        sources = FrozenOrderedDict(
            (path, source)
            for path, source in self.taken.sources.items()
            if path in indexed or PurePosixPath(path).name == "Cargo.toml"
        )
        if not known_columns(
            documents, commands=plan.commands, sources=sources
        ):
            return IndexFailure(stage=IndexStage.COLUMNS)
        current = revision(
            taken=self.taken,
            plan=plan,
            identity=self.identity,
            products=products,
        )
        fresh = SourceSnapshots.of(
            sources,
            revision=current,
            previous=self.history(current),
        )
        errors = FrozenList(syntax_errors(documents))
        recorded = IndexMeta(
            commit=self.taken.commit,
            commands=FrozenList(plan.commands),
            files=FrozenList(fresh.files.values()),
            data=content_digest(data),
            syntax_errors=errors,
            indexers=indexer_pins(plan.commands),
            revision=current,
        )
        publication = IndexPublication(
            data=data,
            meta=recorded,
            decoded=products.decoded,
            working=fresh.working,
        )
        return _Analyzed(publication=publication, retained=checked.retained)


def _validated_inputs(
    root: Path,
    *,
    taken: BuildSources,
    indexer: Indexer,
) -> Digest | IndexFailure | None:
    inputs = taken.sources | taken.settings
    if read_all(root, inputs) != inputs:
        return IndexFailure(stage=IndexStage.SOURCES)
    parser = parser_digest()
    match indexer:
        case ProcessIndexer(policy=IndexPolicy.CLAIM) if parser is None:
            return IndexFailure(stage=IndexStage.PARSER)
        case _:
            return parser


def _environment(
    root: Path,
    *,
    plan: IndexPlan,
    indexer: Indexer,
    taken: BuildSources,
) -> PythonEnvironment:
    if plan.environment is not None:
        return indexer.prepare(root, plan=plan)
    if taken.dependencies:
        return indexer.prepare(root, plan=dependency_plan(UNNAMED))
    return NO_ENVIRONMENT


@final
@stateful
class _IndexBuild:
    owner: IndexFiles

    def recording(self, indexer: Indexer) -> AbstractContextManager[None]:
        match indexer:
            case ProcessIndexer(policy=IndexPolicy.CLAIM):
                return self.owner.store.monitor.recording()
            case _:
                return nullcontext()

    def _mounted(
        self,
        root: Path,
        *,
        indexer: Indexer,
        taken: BuildSources,
        environment: PythonEnvironment,
        parser: Digest | None,
    ) -> Iterator[DependencyIndex]:
        return (
            indexed
            for dependency in taken.dependencies
            if (
                indexed := self.owner.cache.build(
                    root,
                    dependency=dependency,
                    indexer=indexer,
                    environment=environment,
                    parser=parser,
                )
            )
            is not None
        )

    def _source_history(
        self,
        taken: BuildSources,
        *,
        previous: Analysis | None,
        commands: CommandStore | None,
    ) -> Callable[[IndexRevision], IndexManifest | None]:
        def prior(current: IndexRevision) -> IndexManifest | None:
            if previous is not None:
                return previous.stored.meta
            if (
                commands is None
                or self.owner.supplied is not None
                or taken.dependencies
            ):
                return None
            cache = self.owner.claim_sources
            if cache is None or cache.commit != taken.commit:
                return None
            match cache.restore(
                current, install=self.owner.store.snapshots.install
            ):
                case Ok(meta):
                    return meta
                case _:
                    return None

        return prior

    @catching(OSError, SubprocessError, FailureError)
    def _prepared(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        indexer: Indexer,
        taken: BuildSources,
        parser: Digest | None,
    ) -> _Job | IndexFailure:
        report("Checking toolchains and package inputs")
        environment = _environment(
            root, plan=plan, indexer=indexer, taken=taken
        )
        mounted = FrozenList(
            self._mounted(
                root,
                indexer=indexer,
                taken=taken,
                environment=environment,
                parser=parser,
            )
        )
        if len(mounted) != len(taken.dependencies):
            return IndexFailure(stage=IndexStage.DEPENDENCIES)
        match indexer:
            case ProcessIndexer():
                prepared = indexer.scoped(
                    root, plan=plan, taken=taken, environment=environment
                )
                version = prepared.version
                captured = (
                    prepared.projection.inputs.captured
                    if prepared.projection is not None
                    else taken
                )
                proofs = FrozenOrderedDict(
                    prepared.projected_inputs(plan, environment=environment)
                )
            case _:
                prepared = indexer
                version = VERSION
                captured = taken
                proofs = FrozenOrderedDict[str, Digest]()
        identity = analysis_identity(
            plan,
            taken=captured,
            environment=AnalysisEnvironment(
                location=str(root),
                parser=parser,
                version=version,
                python=raised(ENVIRONMENT.render(environment)).encode(),
                mounted=dependency_manifest(mounted),
                projections=proofs,
            ),
        )
        if identity is None:
            return IndexFailure(stage=IndexStage.IDENTITY)
        commands = (
            CommandStore.at(self.owner.store.directory)
            if parser is not None
            and isinstance(prepared, ProcessIndexer)
            and prepared.policy is IndexPolicy.CLAIM
            and supports_documents(plan)
            else None
        )
        previous = self.owner.store.current()
        return _Job(
            root=root,
            plan=plan,
            taken=captured,
            indexer=prepared,
            mounted=mounted,
            identity=identity,
            previous=previous,
            proofs=proofs,
            commands=commands,
            history=self._source_history(
                captured, previous=previous, commands=commands
            ),
            prepared=environment if plan.environment is not None else None,
        )

    def build(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        indexer: Indexer,
        taken: BuildSources,
    ) -> Published | IndexFailure:
        match _validated_inputs(root, taken=taken, indexer=indexer):
            case IndexFailure() as failure:
                return failure
            case parser:
                pass
        match self._prepared(
            root, plan=plan, indexer=indexer, taken=taken, parser=parser
        ):
            case Err(error):
                return _failure(IndexStage.PREPARATION, error)
            case ready:
                match ready.value:
                    case IndexFailure() as failure:
                        return failure
                    case job:
                        pass
        if retained := job.retained(self.owner.store):
            if changed := job.invalidated():
                return changed
            self.owner.store.select(retained.entry, commit=taken.commit)
            return Published(entry=retained.entry)
        return self._indexed(job.with_proofs(), taken=taken)

    def _indexed(
        self,
        job: _Job,
        *,
        taken: BuildSources,
    ) -> Published | IndexFailure:
        with staging_for(self.owner.store.path) as work:
            staging = work / STAGING
            match job.analyzed(taken, staging=staging):
                case IndexFailure() as failure:
                    return failure
                case analyzed:
                    product = analyzed.publication
            if not job.parser_intact():
                return IndexFailure(stage=IndexStage.PARSER)
            record_stage("Publishing the validated compiler index")
            match product.data >> write(bytes) >> staging > run:
                case Err():
                    return IndexFailure(stage=IndexStage.PUBLICATION)
                case _:
                    pass
            publish = catching(OSError, FailureError)(self.owner.store.publish)
            match publish(
                staging,
                identity=job.identity.exact,
                meta=product.meta,
                dependencies=job.mounted,
                parsed=ParsedInputs(
                    documents=FrozenOrderedDict(
                        (item.digest, item.document) for item in product.decoded
                    ),
                    working=product.working,
                ),
            ):
                case Err():
                    return IndexFailure(stage=IndexStage.PUBLICATION)
                case published:
                    analyzed.remember(published.value.entry.generation, job=job)
                    return published.value


@final
@stateful
class IndexView:
    state: IndexState
    load: Callable[[], IndexInput]
    superseded: Callable[[], bool]
    working: ParsedFiles = FrozenOrderedDict()

    def contents(self) -> IndexContents:
        match self.load():
            case IndexContents() as contents:
                return contents
            case documents:
                return documents.contents()


class SourceHistory(Protocol):
    @property
    def commit(self) -> str: ...

    def restore(
        self,
        revision: IndexRevision,
        *,
        install: Callable[[OrderedSequence[Object]], None],
    ) -> Result[IndexManifest | None, Exception]: ...


@final
@stateful
class IndexFiles:
    store: AnalysisStore
    cache: DependencyIndexes
    launch: Launch = launch_detached
    documents_db: Path | None = None
    supplied: Path | None = None
    claim_sources: SourceHistory | None = None

    @override
    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, IndexFiles)
            and self.store.path == other.store.path
            and self.cache == other.cache
            and self.launch == other.launch
            and self.documents_db == other.documents_db
            and self.supplied == other.supplied
            and self.claim_sources == other.claim_sources
        )

    @override
    def __hash__(self) -> int:
        return hash((
            self.store.path,
            self.cache,
            self.launch,
            self.documents_db,
            self.supplied,
            self.claim_sources,
        ))

    @classmethod
    def beside(
        cls,
        database: Path,
        *,
        override: str | None,
        cache: Path,
    ) -> IndexFiles:
        path = Path(override) if override else database.with_name("index.scip")
        if override:
            ensure_parents(path.parent)
        documents = database.with_suffix(".scip-documents.db")
        return cls(
            store=AnalysisStore(path=path),
            supplied=path if override else None,
            cache=DependencyIndexes(path=cache),
            documents_db=None
            if resolved(path) == resolved(documents)
            else documents,
        )

    def mounted_dependencies(self) -> Iterator[Dependency]:
        found = self.store.current()
        if found is not None:
            yield from (each.dependency for each in found.dependencies)

    def view(
        self,
        *,
        decode: DocumentReader = document,
    ) -> IndexView:
        return self._view(decode=decode, published=None)

    def _view(
        self,
        *,
        decode: DocumentReader,
        published: Published | None,
        failure: IndexFailure | None = None,
    ) -> IndexView:
        catalog = self.store.catalog()
        stamp = self.store.failure_stamp(catalog)
        superseded = partial(self.store.superseded, catalog, stamp=stamp)
        found = self.store.selected(catalog, published=published)
        if found is None:
            problem, inputs = self.store.reported(stamp)
            data = (
                read_optional(self.supplied)
                if self.supplied is not None
                and stat_optional(self.store.catalog_path) is None
                else None
            )
            return IndexView(
                load=partial(self._supplied, data, decode=decode),
                superseded=superseded,
                state=IndexState(
                    stamp=f"supplied/{content_digest(data)}"
                    if data is not None
                    else NO_INDEX,
                    dependencies=FrozenList(),
                    built=None,
                    last=catalog.failed,
                    failure=failure or problem,
                    failed_inputs=inputs,
                ),
            )
        mounts = FrozenList(self.cache.mounts(found.dependencies))
        return IndexView(
            superseded=superseded,
            working=found.parsed.working,
            load=partial(
                self._read_index,
                found,
                mounts=mounts,
                decode=decode,
            ),
            state=IndexState(
                stamp=STAMP_SEPARATOR.join((
                    found.entry.generation,
                    *(mount.stamp for mount in mounts),
                )),
                dependencies=FrozenList(mount.dependency for mount in mounts),
                built=found.stored.meta,
                last=catalog.failed or found.stored.meta,
                failure=failure,
                indexed=FrozenOrderedDict(
                    (mount.dependency.name, mount.part.stored.meta)
                    for mount in mounts
                    if mount.part is not None
                ),
            ),
        )

    def built(self) -> IndexManifest | None:
        found = self.store.current()
        return found.stored.meta if found is not None else None

    def last_build(self) -> Build | None:
        return self.store.last_build()

    def status(self) -> IndexStatus:
        catalog = self.store.catalog()
        error, _ = self.store.reported(self.store.failure_stamp(catalog))
        last = next(iter(catalog.recent), None)
        return IndexStatus(
            activity=raised(self.store.monitor.current() > run),
            last_generation=last.generation if last is not None else None,
            last_error=str(error) if error is not None else None,
        )

    def busy(self) -> bool:
        with available(self.store.lock_path) as free:
            return not free

    def start(self, spawn: Callable[[], None]) -> bool:
        if self.busy():
            return False
        spawn()
        return True

    def rebuild(self, root: Path) -> bool:
        operation = partial(
            self.launch,
            Detached(
                arguments=FrozenList((
                    executable,
                    "-m",
                    REBUILD,
                    str(root),
                )),
                log=self.store.log_path,
            ),
        )
        return self.start(operation)

    def _supplied(
        self,
        data: bytes | None,
        *,
        decode: DocumentReader,
    ) -> IndexInput:
        if data is None:
            return NO_CONTENTS
        meta: IndexManifest = NO_CONTENTS.meta.with_files(FrozenList())
        return index_documents(
            IndexPart(
                data=data,
                stored=StoredMeta(
                    meta=meta,
                    snapshots=FrozenList(),
                ),
            ),
            database=self.documents_db,
            decode=decode,
        )

    def _read_index(
        self,
        analysis: Analysis,
        *,
        mounts: OrderedSequence[_Mount],
        decode: DocumentReader,
    ) -> IndexDocuments:
        return index_documents(
            IndexPart(data=analysis.data, stored=analysis.stored),
            mounted=FrozenList(
                mount.part for mount in mounts if mount.part is not None
            ),
            database=self.documents_db,
            decode=decode,
            parsed=analysis.parsed,
        )

    def build(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        indexer: Indexer,
        snapshot: Callable[[], BuildSources],
    ) -> IndexView | None:
        with available(self.store.lock_path) as free:
            if not free:
                return None
            builder = _IndexBuild(owner=self)
            with builder.recording(indexer):
                taken = snapshot()
                result = builder.build(
                    root, plan=plan, indexer=indexer, taken=taken
                )
            match result:
                case IndexFailure() as failure:
                    self.store.failure(
                        FailedBuild(
                            commit=taken.commit, commands=plan.commands
                        ),
                        problem=failure,
                        inputs=attempted_inputs(taken, plan=plan),
                    )
                    getLogger(__name__).warning("%s", failure)
                    published = None
                case published:
                    failure = None
        return self._view(decode=document, published=published, failure=failure)
