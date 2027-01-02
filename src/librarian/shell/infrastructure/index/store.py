from functools import partial
from itertools import chain
from logging import getLogger
from pathlib import Path, PurePosixPath
from sqlite3 import DatabaseError
from subprocess import CalledProcessError, SubprocessError
from sys import executable
from typing import Final, Never, Protocol, assert_never, final, override
lazy from collections.abc import Callable, Iterable, Iterator

from std import blocking, effect, stream
from std.codec import Utf8
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.command import Argv, CommandFailed, detached
from std.effect import Steps, collected, do, settled
from std.files import File, ensured_directory, read, renamed
from std.record import amend, record, stateful, to
from std.result import (
    Err,
    FailureError,
    Ok,
    catching,
    raised,
    value,
)
lazy from std.effect import Effect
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
    observed_below,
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
from librarian.shell.index_progress import record_stage, reporting, staged
from librarian.shell.index_wire import (
    SNAPSHOT,
    DependencyIndex,
    StoredMeta,
    WireSnapshot,
    dependency_bytes,
    dependency_manifest,
)
from librarian.shell.infrastructure.index.activity import IndexMonitor
from librarian.shell.infrastructure.index.analyses import (
    Analysis,
    AnalysisFiles,
    Fresh,
    Placed,
    Publication,
    Seen,
    Unsaved,
)
from librarian.shell.infrastructure.index.catalog import (
    Catalog,
    CatalogFiles,
    Reference,
)
from librarian.shell.infrastructure.index.commands import (
    ENVIRONMENT,
    INDEX,
    PACKAGES,
    ChangedProjectError,
    Indexer,
    IndexerError,
    ProcessIndexer,
    RustAnalyzerVersionError,
    Uncompiled,
)
from librarian.shell.infrastructure.index.documents import (
    TABLE,
    DocumentReader,
    read_document,
)
from librarian.shell.infrastructure.index.inputs import stage_dependency
from librarian.shell.infrastructure.index.proofs import (
    CommandStore,
)
from librarian.shell.infrastructure.index.snapshots import SnapshotFiles
from librarian.shell.infrastructure.index.views import (
    Entries,
    MountFiles,
    MountRead,
    ViewRead,
    mount_reads,
    view_read,
)
from librarian.shell.infrastructure.shared.database import transaction
from librarian.shell.infrastructure.shared.files import (
    cache_home,
    contended,
    exclusively,
    same_place,
    scratch,
    when_free,
)
from librarian.shell.process_environment import EnvironmentVariables
from librarian.shell.runtime import run
from librarian.shell.syntax import parser_digest, parser_digested
from librarian.shell.tracked_files import attempted_inputs
from librarian.shell.version import VERSION
lazy from librarian.core.indexers import Build, BuildSources, IndexPlan
lazy from librarian.core.keys import Version
lazy from librarian.core.scip import IndexRevision
lazy from librarian.core.sync import ParsedFiles
lazy from librarian.shell.infrastructure.index.runtime import ProjectedIndex

SOURCE: Final = "source"
STAMP_SEPARATOR: Final = ";"
STAGING: Final = "index.tmp"
LOCK: Final = "index.lock"
DEPENDENCY_CACHE: Final = "librarian/deps"


@record
class Detached:
    arguments: FrozenList[str]
    log: Path


type Launch = Callable[[Detached], None]


def launch_detached(request: Detached) -> None:
    match Argv(*request.arguments) >> detached(log=request.log) > run:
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


META_FILE: Final = "index.scip.json"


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
        return FrozenOrderedDict.of_pairs(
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
            return FrozenOrderedDict.of_pairs(
                (
                    node.id,
                    unwrapped(
                        read_document(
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
    versions = FrozenList.of(
        version for part in parts for version in part.versions()
    )
    reader = _IndexReader(
        database=database,
        decode=decode,
        retained=FrozenOrderedSet.of(version.node.id for version in versions),
        snapshots=FrozenOrderedDict.of_pairs(
            (node.id, node) for part in parts for node in part.stored.snapshots
        ),
    )
    return IndexDocuments(
        versions=versions,
        meta=local.stored.meta.with_files(
            FrozenList.of(
                ref for part in parts for ref in part.stored.meta.files
            )
        ),
        stored=reader.snapshot,
        read=reader.read,
        parsed=parsed,
    )


SNAPSHOTS: Final = "snapshots"


def _installed(items: OrderedSequence[Object], *, files: SnapshotFiles) -> None:
    if items:
        raised(files.install(items) > run)


@record
class Published:
    entry: Reference
    parsed: ParsedInputs = NO_INPUTS


@record
class Staged:
    path: Path
    data: bytes


def _fresh_inputs(published: Published | None) -> Fresh | None:
    return (
        Fresh(entry=published.entry, parsed=published.parsed)
        if published is not None
        else None
    )


@final
class AnalysisStore:
    def __init__(self, *, path: Path) -> None:
        self.path: Final = path
        self.directory: Final = path.with_name(f"{path.name}.analyses-v5")
        self.files: Final = CatalogFiles(directory=self.directory)
        self.catalog_path: Final = self.files.catalog_path
        self.failure_path: Final = self.files.failure_path
        self.inputs_path: Final = self.files.inputs_path
        self.lock_path: Final = path.with_name(f"{path.name}.lock")
        self.log_path: Final = path.with_name(f"{path.name}.log")
        self.monitor: Final = IndexMonitor(
            path=path.with_name(f"{path.name}.claim.json")
        )
        self.snapshots: Final = SnapshotFiles(self.directory / SNAPSHOTS)
        self.analyses: Final = AnalysisFiles(
            self.directory, catalog=self.files, snapshots=self.snapshots
        )

    def catalog(self) -> Catalog:
        return value(self.files.catalog() > run)

    def superseded(self, catalog: Catalog, *, stamp: str | None) -> bool:
        return value(self.files.superseded(catalog, stamp=stamp) > run)

    def failure(
        self,
        failed: FailedBuild,
        *,
        problem: IndexFailure,
        inputs: Digest | None,
    ) -> None:
        raised(self.files.failure(failed, problem=problem, inputs=inputs) > run)

    def current(self) -> Analysis | None:
        return value(self.analyses.current(parser=parser_digested()) > run)

    def selected(
        self,
        catalog: Catalog,
        *,
        published: Published | None = None,
    ) -> Analysis | None:
        selecting = self.analyses.selected(
            catalog, parser=parser_digested(), fresh=_fresh_inputs(published)
        )
        return value(selecting > run)

    def seen(self, published: Published | None) -> Seen:
        seeing = self.analyses.seen(
            parser=parser_digested(), fresh=_fresh_inputs(published)
        )
        return value(seeing > run)

    def first(
        self,
        candidates: Callable[[Catalog], Iterable[Reference]],
        *,
        commit: str | None,
        accept: Callable[[Analysis], bool],
    ) -> Analysis | None:
        finding = self.analyses.first(
            candidates,
            commit=commit,
            parser=parser_digested(),
            accept=accept,
        )
        return value(finding > run)

    def publish(
        self,
        staging: Path | Staged,
        *,
        identity: Digest,
        meta: IndexUpdate,
        dependencies: OrderedSequence[DependencyIndex],
        parsed: ParsedInputs = NO_INPUTS,
    ) -> Published:
        match staging:
            case Staged(path=path, data=data):
                pass
            case path:
                data = None
        parser = (
            meta.revision.context.parser
            if meta.revision is not None
            else parser_digest()
        )
        request = Publication(
            staging=path,
            identity=identity,
            meta=meta,
            dependencies=FrozenList.of(dependencies),
            parser=parser,
            data=data,
        )
        placed = raised(self.analyses.publish(request) > run)
        return Published(
            entry=placed.entry,
            parsed=amend(parsed, to(ParsedInputs, snapshots=placed.snapshots)),
        )

    def select(self, entry: Reference, *, commit: str | None) -> None:
        raised(self.files.select(entry, commit=commit) > run)


def busy(index: IndexFiles) -> bool:
    return raised(contended(index.store.lock_path) > run)


def started(index: IndexFiles, *, spawn: Callable[[], None]) -> bool:
    if busy(index):
        return False
    spawn()
    return True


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
    return FrozenOrderedDict.of_pairs(
        (dependency.mounted(path), data) for path, data in sources.items()
    )


@record
class _Mount:
    dependency: Dependency
    stamp: str
    part: IndexPart | None


@do
def _publish_dependency(
    entry: Path,
    *,
    work: Path,
    meta: IndexUpdate,
) -> Steps[None, Unsaved]:
    encoded = yield from SnapshotFiles(entry / SNAPSHOTS).publish(meta)
    written = work / META_FILE
    yield from (dependency_bytes(encoded.manifest) >> File(written))
    yield from renamed(work / STAGING, to=entry / INDEX)
    yield from renamed(written, to=entry / META_FILE)


def _dependency_index(
    installed: Dependency,
    *,
    sources: OrderedMapping[str, bytes],
    environment: PythonEnvironment,
    parser: Digest | None,
) -> DependencyIndex:
    syntax = source_chunks(
        "parser", data=parser.encode() if parser is not None else None
    )
    packages = raised(PACKAGES.render(environment.packages)).encode()
    contents = (
        chunk
        for path in installed.files
        for chunk in source_chunks(path, data=sources.get(path))
    )
    digest = chunks_digest(chain(syntax, (packages,), contents))
    return DependencyIndex(dependency=installed, digest=digest)


@stateful
class _DependencyBuild:
    root: Path
    entry: Path
    indexed: DependencyIndex
    environment: PythonEnvironment
    sources: OrderedMapping[str, bytes]
    indexer: Indexer

    @effect.catching(OSError, SubprocessError)
    @do
    def _output(self, work: Path) -> Steps[bytes, Uncompiled]:
        staging = work / STAGING
        yield from self.indexer.index_dependency(
            self.root,
            dependency=self.indexed.dependency,
            environment=self.environment,
            source=work / SOURCE,
            output=staging,
        )
        data = yield from (staging >> read)
        return data

    def _validated(self, data: bytes) -> IndexMeta | None:
        match decode_index(data):
            case Ok(documents):
                pass
            case _:
                return None
        dependency = self.indexed.dependency
        mounted = _mounted_sources(dependency, sources=self.sources)
        commands = dependency_identity(dependency)
        valid = known_columns(
            documents,
            commands=commands,
            sources=mounted,
            prefix=dependency.mounted(""),
        )
        return (
            index_meta(None, commands=commands, sources=mounted, data=data)
            if valid
            else None
        )

    @do
    def built(self, work: Path) -> Steps[bool, Unsaved]:
        yield from stage_dependency(work / SOURCE, sources=self.sources)
        data = yield from (self._output(work) | Ok(None))
        if data is None:
            return False
        meta = yield from (data >> blocking.step(self._validated))
        if meta is None:
            return False
        yield from _publish_dependency(self.entry, work=work, meta=meta)
        return True


def _mount(indexed: DependencyIndex, *, found: MountRead) -> _Mount:
    dependency = indexed.dependency
    part = (
        IndexPart(
            stored=found.stored,
            data=found.data,
            prefix=dependency.mounted(""),
        )
        if found.stored is not None and found.data is not None
        else None
    )
    stamp = found.stamp if part is not None else NO_INDEX
    return _Mount(
        dependency=dependency,
        stamp=f"{indexed.digest}:{stamp}",
        part=part,
    )


def _mounts(
    dependencies: OrderedMapping[Path, DependencyIndex],
    *,
    found: OrderedMapping[Path, MountRead],
) -> OrderedSequence[_Mount]:
    return FrozenList.of(
        _mount(indexed, found=found.get(entry, MountRead()))
        for entry, indexed in dependencies.items()
    )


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

    def located(
        self,
        dependencies: OrderedSequence[DependencyIndex],
    ) -> OrderedMapping[Path, DependencyIndex]:
        return FrozenOrderedDict.of_pairs(
            (self._entry(indexed), indexed) for indexed in dependencies
        )

    def entries(
        self,
        dependencies: OrderedSequence[DependencyIndex],
    ) -> Entries:
        return FrozenOrderedDict.of_pairs(
            (
                entry,
                MountFiles(
                    entry=entry,
                    data=entry / INDEX,
                    meta=entry / META_FILE,
                    snapshots=entry / SNAPSHOTS,
                    dependency=indexed.dependency,
                ),
            )
            for indexed in dependencies
            for entry in (self._entry(indexed),)
        )

    @do
    def mounts(
        self,
        dependencies: OrderedSequence[DependencyIndex],
    ) -> Steps[OrderedSequence[_Mount], Never]:
        found = yield from mount_reads(self.entries(dependencies))
        return _mounts(self.located(dependencies), found=found)

    @do
    def build(
        self,
        root: Path,
        *,
        dependency: Dependency,
        indexer: Indexer,
        environment: PythonEnvironment,
        parser: Digest | None,
    ) -> Steps[DependencyIndex | None, Unsaved]:
        installed = ordered_files(dependency)
        sources = yield from observed_below(
            Path(installed.location), installed.files, read=FILE_BYTES
        )
        if len(sources) != len(installed.files):
            return None
        indexed = _dependency_index(
            installed, sources=sources, environment=environment, parser=parser
        )
        entry = self._entry(indexed)
        yield from (entry >> ensured_directory)
        building = _DependencyBuild(
            root=root,
            entry=entry,
            indexed=indexed,
            environment=environment,
            sources=sources,
            indexer=indexer,
        )
        readying = self._readied(building, parser=parser)
        ready = yield from exclusively(entry / LOCK, readying)
        return indexed if ready else None

    @do
    def _readied(
        self,
        building: _DependencyBuild,
        *,
        parser: Digest | None,
    ) -> Steps[bool, Unsaved]:
        fresh = parser is not None and (yield from self._fresh(building))
        entry = building.entry
        return fresh or (
            yield from scratch(
                building.built, prefix=f".{entry.name}-", inside=entry.parent
            )
        )

    @do
    def _fresh(self, building: _DependencyBuild) -> Steps[bool, Never]:
        indexed = building.indexed
        [mounted] = yield from self.mounts(FrozenList(indexed))
        part = mounted.part
        return part is not None and unchanged(
            part.stored.meta,
            commands=part.stored.meta.commands,
            sources=_mounted_sources(
                indexed.dependency, sources=building.sources
            ),
        )


def _failure(
    stage: IndexStage,
    error: Uncompiled,
) -> IndexFailure:
    match error:
        case ChangedProjectError():
            return IndexFailure(stage=IndexStage.INPUTS)
        case IndexerError(pin=pin, problem=problem):
            return amend(
                _failure(stage, problem), to(IndexFailure, indexer=pin)
            )
        case CalledProcessError(returncode=status):
            return IndexFailure(stage=stage, status=status)
        case RustAnalyzerVersionError():
            return IndexFailure(stage=IndexStage.VERSION)
        case _:
            return IndexFailure(stage=stage)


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
type Proposal = PythonPatch | CommandRefresh | IndexChange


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

    @effect.catching(OSError, SubprocessError, FailureError)
    @do
    def _environment(
        self,
        plan: IndexPlan,
    ) -> Steps[PythonEnvironment, Uncompiled]:
        if self.prepared is not None:
            return self.prepared
        ready = yield from self.indexer.prepare(self.root, plan=plan)
        return ready

    @effect.catching(OSError, SubprocessError, FailureError)
    @do
    def _compiled(
        self,
        prepared: PythonEnvironment,
        *,
        plan: IndexPlan,
        staging: Path,
    ) -> Steps[FrozenList[bytes], Uncompiled]:
        parts = yield from self.indexer.index(
            self.root, plan=plan, output=staging, prepared=prepared
        )
        return parts

    @do
    def _output(
        self,
        plan: IndexPlan,
        *,
        staging: Path,
    ) -> Steps[FrozenList[bytes] | IndexFailure, Never]:
        if not plan.commands:
            return FrozenList()
        match (yield from self._environment(plan).merged()):
            case PythonEnvironment() as prepared:
                pass
            case error:
                return _failure(IndexStage.PREPARATION, error)
        compiling = self._compiled(prepared, plan=plan, staging=staging)
        match (yield from compiling.merged()):
            case FrozenList() as parts:
                return parts
            case error:
                return _failure(IndexStage.COMMAND, error)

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
            return amend(self, to(_Job, verified=verified))
        parts = remembered.matching(
            generation, read=previous.payload.region, inputs=self.proofs
        )
        retained = amend(
            view, to(ProjectedIndex, retained=FrozenOrderedDict.of_pairs(parts))
        )
        return amend(
            self,
            to(
                _Job,
                indexer=amend(indexer, to(ProcessIndexer, projection=retained)),
                verified=verified,
            ),
        )

    def compatible(self, analysis: Analysis) -> bool:
        recorded = analysis.stored.meta
        return (
            self.identity.context.parser is not None
            and recorded.commands == self.plan.commands
            and compatible_index(recorded)
            and self.identity.matches(recorded)
            and analysis.dependencies == self.mounted
        )

    @do
    def analyzed(
        self,
        taken: BuildSources,
        *,
        staging: Path,
    ) -> Steps[Product, Never]:
        proposing = partial(self._proposal, taken=taken)
        match (yield from blocking.call(proposing)):
            case None:
                product = yield from self.complete(staging)
            case IndexChange() as change, recorded:
                preparing = blocking.step(change.prepare)
                ready = yield from (recorded >> preparing(taken=taken))
                intact = yield from blocking.call(self.inputs_intact)
                if not intact:
                    return IndexFailure(stage=IndexStage.INPUTS)
                return _Analyzed(publication=ready)
            case update, recorded:
                product = yield from self._changed(
                    update, recorded=recorded, staging=staging
                )
        match product:
            case IndexFailure():
                return product
            case _ if (yield from blocking.call(self._unchanged)):
                return product
            case _:
                return IndexFailure(stage=IndexStage.INPUTS)

    def _proposal(
        self,
        *,
        taken: BuildSources,
    ) -> tuple[Proposal, IndexManifest] | None:
        previous = self.previous
        if previous is None or not self.compatible(previous):
            return None
        recorded = previous.stored.meta
        match previous.payload.validated() > run:
            case Ok(data):
                update = proposed(
                    self.plan, taken=taken, recorded=recorded, data=data
                )
                return (update, recorded) if update is not None else None
            case _:
                return None

    @do
    def _changed(
        self,
        update: CommandRefresh | PythonPatch,
        *,
        recorded: IndexManifest,
        staging: Path,
    ) -> Steps[Product, Never]:
        partly = staging.with_suffix(".partial")
        match (yield from self._output(update.plan, staging=partly)):
            case IndexFailure() as failure:
                return failure
            case [patch, *rest] if update.confirmed(FrozenList.of(rest)):
                applying = blocking.step(update.apply)
                result = yield from (patch >> applying(taken=self.taken))
            case [_, *_] if isinstance(update, PythonPatch):
                whole = yield from self.complete(staging)
                return whole
            case _:
                return IndexFailure(stage=IndexStage.OUTPUT)
        match result, update:
            case None, CommandRefresh():
                pair = yield from self._completed_pair(
                    update, output=patch, staging=staging
                )
                return pair
            case None, _:
                fresh = yield from self.complete(staging)
                return fresh
            case _:
                preparing = blocking.step(result.prepare)
                ready = yield from (recorded >> preparing(taken=self.taken))
                return _Analyzed(publication=ready)

    @do
    def _completed_pair(
        self,
        update: CommandRefresh,
        *,
        output: bytes,
        staging: Path,
    ) -> Steps[Product, Never]:
        match (yield from self._output(update.companion, staging=staging)):
            case IndexFailure() as failure:
                return failure
            case [other]:
                parts = update.assembled(output, companion=other)
                product = yield from blocking.step(self._product)(parts)
                return product
            case _:
                return IndexFailure(stage=IndexStage.OUTPUT)

    @do
    def complete(self, staging: Path) -> Steps[Product, Never]:
        match (yield from self._output(self.plan, staging=staging)):
            case IndexFailure() as failure:
                return failure
            case fresh:
                product = yield from blocking.step(self._product)(fresh)
                return product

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
        documents = FrozenList.of(products.documents())
        paths = chain(indexable(documents), checked.retained.values())
        indexed = FrozenOrderedSet.of(paths)
        sources = FrozenOrderedDict.of_pairs(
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
        errors = FrozenList.of(syntax_errors(documents))
        recorded = IndexMeta(
            commit=self.taken.commit,
            commands=FrozenList.of(plan.commands),
            files=FrozenList.of(fresh.files.values()),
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


def _candidates(catalog: Catalog, *, job: _Job) -> Iterator[Reference]:
    entries = (
        catalog.recent
        if len(indexer_pins(job.plan.commands)) == len(job.plan.commands)
        else catalog.recent[:1]
    )
    return (entry for entry in entries if entry.identity == job.identity.exact)


def _reusable(found: Analysis, *, job: _Job) -> bool:
    return job.compatible(found) and covers_inputs(
        found.stored.meta, plan=job.plan, taken=job.taken
    )


@do
def _validating(
    root: Path,
    *,
    taken: BuildSources,
    indexer: Indexer,
) -> Steps[Digest | IndexFailure | None, Never]:
    inputs = taken.sources | taken.settings
    found = yield from observed_below(root, inputs, read=FILE_BYTES)
    if found != inputs:
        return IndexFailure(stage=IndexStage.SOURCES)
    parser = yield from parser_digested()
    match indexer:
        case ProcessIndexer(policy=IndexPolicy.CLAIM) if parser is None:
            return IndexFailure(stage=IndexStage.PARSER)
        case _:
            return parser


@stateful
class _Scoped:
    indexer: Indexer
    environment: PythonEnvironment
    version: Version
    taken: BuildSources
    proofs: FrozenOrderedDict[str, Digest]


@stateful
class _Drafting:
    root: Path
    plan: IndexPlan
    indexer: Indexer
    taken: BuildSources
    parser: Digest | None

    def environment(self) -> Effect[PythonEnvironment, Uncompiled]:
        if self.plan.environment is not None:
            return self.indexer.prepare(self.root, plan=self.plan)
        if self.taken.dependencies:
            packages = dependency_plan(UNNAMED)
            return self.indexer.prepare(self.root, plan=packages)
        return settled(Ok(NO_ENVIRONMENT))

    @do
    def scoped(
        self,
        environment: PythonEnvironment,
    ) -> Steps[_Scoped, Uncompiled]:
        plan, taken = self.plan, self.taken
        match self.indexer:
            case ProcessIndexer() as indexer:
                prepared = yield from indexer.scoped(
                    self.root, plan=plan, taken=taken, environment=environment
                )
                proofs = yield from prepared.projected_inputs(
                    plan, environment=environment
                )
                return _Scoped(
                    indexer=prepared,
                    environment=environment,
                    version=prepared.version,
                    taken=prepared.projection.inputs.captured
                    if prepared.projection is not None
                    else taken,
                    proofs=proofs,
                )
            case indexer:
                return _Scoped(
                    indexer=indexer,
                    environment=environment,
                    version=VERSION,
                    taken=taken,
                    proofs=FrozenOrderedDict(),
                )


@do
def _invalidated(job: _Job) -> Steps[IndexFailure | None, Never]:
    intact = yield from blocking.call(job.inputs_intact)
    if not intact:
        return IndexFailure(stage=IndexStage.INPUTS)
    parser = yield from parser_digested()
    if job.identity.context.parser != parser:
        return IndexFailure(stage=IndexStage.PARSER)
    return None


@stateful
class _IndexBuild:
    owner: IndexFiles

    def recorded[T, E](
        self,
        indexer: Indexer,
        work: Effect[T, E],
    ) -> Effect[T, E]:
        match indexer:
            case ProcessIndexer(policy=IndexPolicy.CLAIM):
                return self.owner.store.monitor.recorded(work)
            case _:
                return work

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
            install = partial(_installed, files=self.owner.store.snapshots)
            match cache.restore(current, install=install):
                case Ok(meta):
                    return meta
                case _:
                    return None

        return prior

    def _assembled(
        self,
        scoped: _Scoped,
        *,
        drafting: _Drafting,
        mounted: OrderedSequence[DependencyIndex],
    ) -> _Job | IndexFailure:
        root, plan, parser = drafting.root, drafting.plan, drafting.parser
        prepared, captured = scoped.indexer, scoped.taken
        identity = analysis_identity(
            plan,
            taken=captured,
            environment=AnalysisEnvironment(
                location=str(root),
                parser=parser,
                version=scoped.version,
                python=raised(ENVIRONMENT.render(scoped.environment)).encode(),
                mounted=dependency_manifest(mounted),
                projections=scoped.proofs,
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
        return _Job(
            root=root,
            plan=plan,
            taken=captured,
            indexer=prepared,
            mounted=FrozenList.of(mounted),
            identity=identity,
            previous=None,
            proofs=scoped.proofs,
            commands=commands,
            history=self._source_history(
                captured, previous=None, commands=commands
            ),
            prepared=scoped.environment
            if plan.environment is not None
            else None,
        )

    @effect.catching(OSError, SubprocessError, FailureError)
    @do
    def _prepared(
        self,
        drafting: _Drafting,
    ) -> Steps[_Job | IndexFailure, Uncompiled]:
        yield from reporting("Checking toolchains and package inputs")
        environment = yield from drafting.environment()
        taken = drafting.taken
        mounted = yield from collected(
            (
                self.owner.cache.build(
                    drafting.root,
                    dependency=dependency,
                    indexer=drafting.indexer,
                    environment=environment,
                    parser=drafting.parser,
                )
                for dependency in taken.dependencies
            ),
            at_once=1,
        )
        ready = FrozenList.of(each for each in mounted if each is not None)
        if len(ready) != len(taken.dependencies):
            return IndexFailure(stage=IndexStage.DEPENDENCIES)
        scoped = yield from drafting.scoped(environment)
        assembling = blocking.step(self._assembled)
        job = yield from (
            scoped >> assembling(drafting=drafting, mounted=ready)
        )
        return job

    @do
    def _drafted(
        self,
        drafting: _Drafting,
    ) -> Steps[_Job | IndexFailure, Never]:
        match (yield from self._prepared(drafting).merged()):
            case _Job() | IndexFailure() as drafted:
                return drafted
            case error:
                return _failure(IndexStage.PREPARATION, error)

    @do
    def _since_previous(self, draft: _Job) -> Steps[_Job, Never]:
        store = self.owner.store
        previous = yield from store.analyses.current(parser=parser_digested())
        history = self._source_history(
            draft.taken, previous=previous, commands=draft.commands
        )
        return amend(draft, to(_Job, previous=previous, history=history))

    @do
    def building(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        indexer: Indexer,
        taken: BuildSources,
    ) -> Steps[Published | IndexFailure, Unsaved]:
        match (yield from _validating(root, taken=taken, indexer=indexer)):
            case IndexFailure() as failure:
                return failure
            case parser:
                pass
        drafting = _Drafting(
            root=root, plan=plan, indexer=indexer, taken=taken, parser=parser
        )
        match (yield from self._drafted(drafting)):
            case IndexFailure() as failure:
                return failure
            case draft:
                job = yield from self._since_previous(draft)
        store = self.owner.store
        retained = yield from store.analyses.first(
            partial(_candidates, job=job),
            commit=job.taken.commit,
            parser=parser_digested(),
            accept=partial(_reusable, job=job),
        )
        if retained is None:
            proven = yield from blocking.call(job.with_proofs)
            done = yield from scratch(
                partial(self._indexing, job=proven, taken=taken),
                prefix=f".{store.path.name}-",
                inside=store.path.parent,
            )
            return done
        if changed := (yield from _invalidated(job)):
            return changed
        yield from store.files.select(retained.entry, commit=taken.commit)
        return Published(entry=retained.entry)

    @do
    def captured[E](
        self,
        request: BuildRequest,
        *,
        sourcing: Effect[BuildSources, E],
    ) -> Steps[tuple[BuildSources, Published | IndexFailure], E | Unsaved]:
        taken = yield from sourcing
        result = yield from self.building(
            request.root,
            plan=request.plan,
            indexer=request.indexer,
            taken=taken,
        )
        return taken, result

    @do
    def _indexing(
        self,
        work: Path,
        *,
        job: _Job,
        taken: BuildSources,
    ) -> Steps[Published | IndexFailure, Never]:
        staging = work / STAGING
        match (yield from job.analyzed(taken, staging=staging)):
            case IndexFailure() as failure:
                return failure
            case analyzed:
                product = analyzed.publication
        parser = yield from parser_digested()
        if job.identity.context.parser != parser:
            return IndexFailure(stage=IndexStage.PARSER)
        yield from staged("Publishing the validated compiler index")
        revision = product.meta.revision
        request = Publication(
            staging=staging,
            identity=job.identity.exact,
            meta=product.meta,
            dependencies=job.mounted,
            parser=revision.context.parser if revision is not None else parser,
            data=product.data,
        )
        match (yield from self.owner.store.analyses.publish(request).merged()):
            case Placed() as placed:
                generation = placed.entry.generation
                remembering = partial(analyzed.remember, generation, job=job)
                yield from blocking.call(remembering)
                return Published(
                    entry=placed.entry,
                    parsed=ParsedInputs(
                        documents=FrozenOrderedDict.of_pairs(
                            (item.digest, item.document)
                            for item in product.decoded
                        ),
                        working=product.working,
                        snapshots=placed.snapshots,
                    ),
                )
            case _:
                return IndexFailure(stage=IndexStage.PUBLICATION)


@stateful
class IndexView:
    state: IndexState
    load: Callable[[], IndexInput]
    loading: Callable[[], Effect[None, OSError]]
    superseded: Callable[[], bool]
    superseding: Callable[[], Effect[bool]]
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


def _supplied_index(
    data: bytes | None,
    *,
    database: Path | None,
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
        database=database,
        decode=decode,
    )


@final
class _Mounted:
    def __init__(
        self,
        analysis: Analysis,
        *,
        mounts: OrderedSequence[_Mount],
        database: Path | None,
        decode: DocumentReader,
    ) -> None:
        self.analysis: Final = analysis
        self.mounts: Final = mounts
        self.database: Final = database
        self.decode: Final = decode
        self._data: bytes | None = None

    def load(self) -> IndexDocuments:
        data = self._data if self._data is not None else self.analysis.data
        return index_documents(
            IndexPart(data=data, stored=self.analysis.stored),
            mounted=FrozenList.of(
                mount.part for mount in self.mounts if mount.part is not None
            ),
            database=self.database,
            decode=self.decode,
            parsed=self.analysis.parsed,
        )

    def _keep(self, data: bytes) -> None:
        self._data = data

    def loading(self) -> Effect[None, OSError]:
        return self.analysis.payload.validated() >> self._keep


def _nothing_to_load() -> Effect[None, OSError]:
    return settled(Ok(None))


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
    @do
    def beside(
        cls,
        database: Path,
        *,
        override: str | None,
        cache: Path,
    ) -> Steps[IndexFiles, OSError]:
        path = Path(override) if override else database.with_name("index.scip")
        if override:
            yield from (path.parent >> ensured_directory)
        documents = database.with_suffix(".scip-documents.db")
        shared = yield from same_place(path, documents)
        return cls(
            store=AnalysisStore(path=path),
            supplied=path if override else None,
            cache=DependencyIndexes(path=cache),
            documents_db=None if shared else documents,
        )

    def mounted_dependencies(self) -> Iterator[Dependency]:
        found = self.store.current()
        if found is not None:
            yield from (each.dependency for each in found.dependencies)

    def viewing(
        self,
        *,
        decode: DocumentReader = document,
    ) -> Effect[IndexView]:
        return _viewing(self, decode=decode, published=None)

    def view(
        self,
        *,
        decode: DocumentReader = document,
    ) -> IndexView:
        return value(self.viewing(decode=decode) > run)

    def built(self) -> IndexManifest | None:
        found = self.store.current()
        return found.stored.meta if found is not None else None

    def last_build(self) -> Build | None:
        seen = self.store.seen(None)
        if seen.catalog.failed is not None:
            return seen.catalog.failed
        return seen.found.stored.meta if seen.found is not None else None

    def reading_status(self) -> Effect[IndexStatus, OSError]:
        return self.store.analyses.status(self.store.monitor.current())

    def status(self) -> IndexStatus:
        return raised(self.reading_status() > run)

    def rebuild(self, root: Path) -> bool:
        operation = partial(
            self.launch,
            Detached(
                arguments=FrozenList(executable, "-m", REBUILD, str(root)),
                log=self.store.log_path,
            ),
        )
        return started(self, spawn=operation)

    def building[E](
        self,
        request: BuildRequest,
        *,
        sourcing: Effect[BuildSources, E],
    ) -> Effect[IndexView | None, E | Unsaved]:
        return _building(self, request, sourcing=sourcing)


def _viewing(
    index: IndexFiles,
    *,
    decode: DocumentReader,
    published: Published | None,
    failure: IndexFailure | None = None,
) -> Effect[IndexView]:
    seeing = index.store.analyses.seen(
        parser=parser_digested(), fresh=_fresh_inputs(published)
    )
    reading = view_read(
        seeing,
        supplied=index.supplied,
        catalog=index.store.catalog_path,
        entries=index.cache.entries,
    )
    return reading >> _index_view(index=index, decode=decode, failure=failure)


@stateful
class BuildRequest:
    root: Path
    plan: IndexPlan
    indexer: Indexer


@do
def _attempted[E](
    index: IndexFiles,
    request: BuildRequest,
    *,
    sourcing: Effect[BuildSources, E],
) -> Steps[Published | IndexFailure, E | Unsaved]:
    builder = _IndexBuild(owner=index)
    plan = request.plan
    taken, result = yield from builder.recorded(
        request.indexer, builder.captured(request, sourcing=sourcing)
    )
    match result:
        case IndexFailure() as failure:
            yield from index.store.files.failure(
                FailedBuild(commit=taken.commit, commands=plan.commands),
                problem=failure,
                inputs=attempted_inputs(taken, plan=plan),
            )
            getLogger(__name__).warning("%s", failure)
        case _:
            pass
    return result


@do
def _building[E](
    index: IndexFiles,
    request: BuildRequest,
    *,
    sourcing: Effect[BuildSources, E],
) -> Steps[IndexView | None, E | Unsaved]:
    attempt = _attempted(index, request, sourcing=sourcing)
    match (yield from when_free(index.store.lock_path, attempt)):
        case None:
            return None
        case IndexFailure() as failure:
            published = None
        case published:
            failure = None
    view = yield from _viewing(
        index, decode=document, published=published, failure=failure
    )
    return view


@stream.step
def _index_view(
    found: ViewRead,
    *,
    index: IndexFiles,
    decode: DocumentReader,
    failure: IndexFailure | None,
) -> IndexView:
    seen = found.seen
    catalog = seen.catalog
    superseded = partial(index.store.superseded, catalog, stamp=seen.stamp)
    superseding = partial(
        index.store.files.superseded, catalog, stamp=seen.stamp
    )
    analysis = seen.found
    if analysis is None:
        problem, inputs = seen.reported
        data = found.supplied
        return IndexView(
            load=partial(
                _supplied_index,
                data,
                database=index.documents_db,
                decode=decode,
            ),
            loading=_nothing_to_load,
            superseded=superseded,
            superseding=superseding,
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
    mounts = _mounts(
        index.cache.located(analysis.dependencies), found=found.mounts
    )
    mounted = _Mounted(
        analysis, mounts=mounts, database=index.documents_db, decode=decode
    )
    return IndexView(
        superseded=superseded,
        superseding=superseding,
        working=analysis.parsed.working,
        load=mounted.load,
        loading=mounted.loading,
        state=IndexState(
            stamp=STAMP_SEPARATOR.join((
                analysis.entry.generation,
                *(mount.stamp for mount in mounts),
            )),
            dependencies=FrozenList.of(mount.dependency for mount in mounts),
            built=analysis.stored.meta,
            last=catalog.failed or analysis.stored.meta,
            failure=failure,
            indexed=FrozenOrderedDict.of_pairs(
                (mount.dependency.name, mount.part.stored.meta)
                for mount in mounts
                if mount.part is not None
            ),
        ),
    )
