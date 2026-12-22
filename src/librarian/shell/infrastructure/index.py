from asyncio import to_thread
from contextlib import contextmanager
from dataclasses import field, replace
from functools import lru_cache, partial
from itertools import chain
from logging import getLogger
from os import (
    O_APPEND,
    O_CREAT,
    O_RDONLY,
    O_WRONLY,
    POSIX_SPAWN_DUP2,
    POSIX_SPAWN_OPEN,
    devnull,
    environ,
    posix_spawn,
    waitpid,
)
from pathlib import Path, PurePosixPath
from re import fullmatch
from shlex import quote, split
from sqlite3 import DatabaseError
from stat import S_ISREG
from subprocess import SubprocessError
from sys import executable
from typing import Final, Protocol, TypedDict, assert_never, final, override
lazy from collections.abc import Callable, Generator, Iterable, Iterator
lazy from sqlite3 import Connection

from pygit2 import Commit, Diff, GitError, init_repository
from pygit2.enums import ApplyLocation, ResetMode
from std.codec import Json, Utf8
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.effect import effect
from std.files import (
    FileKind,
    ensured_directory,
    file_kind,
    read,
    renamed,
    unlinked,
    write,
)
from std.record import record, stateful
from std.result import (
    Err,
    FailureError,
    Ok,
    Result,
    Steps,
    catching,
    do,
    raised,
    value,
)
from std.schema import Malformed, camel, keyed

from librarian.core.dependencies import Dependency, IndexedDependencies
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
    analysis_identity,
    covers_inputs,
    known_columns,
    narrowed,
    refreshed_index,
    revision,
    updated_meta,
)
from librarian.core.indexers import (
    CHECKOUT_LINK,
    ENVIRONMENT_FILE,
    PYRIGHT_CONFIG,
    RUST_ANALYZER,
    RUST_ANALYZER_VERSION,
    RUST_ARGUMENTS,
    SCIP_PYTHON,
    SCIP_PYTHON_TAG,
    SCIP_TYPESCRIPT,
    TSCONFIG,
    UNNAMED,
    FailedBuild,
    JavaScript,
    PythonSearchPath,
    compatible_index,
    dependency_identity,
    dependency_plan,
    indexer_pins,
    pyright_config,
    typescript_config,
)
from librarian.core.lockfiles import DistributionFile
from librarian.core.packages import PackageName
from librarian.core.scip import (
    NO_CONTENTS,
    Decoded,
    Document,
    IndexContents,
    IndexerPin,
    IndexFile,
    IndexManifest,
    IndexMeta,
    IndexUpdate,
    Snapshot,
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
    glob_paths,
    read_all,
    read_values,
)
from librarian.shell.history_objects import HistoryError, Object
from librarian.shell.index_inputs import (
    DocumentBlob,
    Documents,
    IndexDocuments,
    IndexInput,
    resolved_contents,
)
from librarian.shell.index_wire import (
    ANALYSIS,
    SNAPSHOT,
    DependencyIndex,
    EncodedMeta,
    StoredMeta,
    analysis_bytes,
    decoded_meta,
    dependency_bytes,
    dependency_manifest,
)
from librarian.shell.infrastructure.shared.database import selected, transaction
from librarian.shell.infrastructure.shared.files import (
    Removal,
    available,
    cache_home,
    ensure_directory,
    ensure_parents,
    read_optional,
    remove_tree,
    resolved,
    scratch_directory,
    stat_optional,
    waiting,
)
from librarian.shell.infrastructure.shared.processes import (
    Inherit,
    Process,
    ProcessOutput,
    Start,
    start_process,
)
from librarian.shell.installations import uv_environment
from librarian.shell.process_environment import EnvironmentVariables
from librarian.shell.runtime import run
from librarian.shell.tracked_files import file_stamp
from librarian.shell.version import VERSION
lazy from librarian.core.indexers import (
    Build,
    BuildSources,
    IndexPlan,
    InferredTsconfig,
)
lazy from librarian.core.keys import Version
lazy from librarian.core.scip import IndexInfo
lazy from librarian.core.tree import RepoPath

type DocumentReader = Callable[[bytes], Decoded[Document]]

DOCUMENT: Final = Json(Document, preserve_type=False)
type Payload = tuple[bytes] | None
TABLE: Final = "CREATE TABLE IF NOT EXISTS scip_documents_v4 (digest BLOB PRIMARY KEY, payload BLOB NOT NULL) WITHOUT ROWID"


def _cached_document(db: Connection, *, digest: bytes) -> Document | None:
    cached = _validated_document(db, digest=digest)
    if isinstance(cached, Ok):
        return cached.value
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
) -> Steps[Document | None, Malformed]:
    row = yield from selected(
        db.execute(
            "SELECT payload FROM scip_documents_v4 WHERE digest = ?",
            (digest,),
        ),
        schema=Payload,
    )
    if row is None:
        return None
    (payload,) = row
    text = yield from Utf8.parse(payload)
    document = yield from DOCUMENT.parse(text)
    return document


def _read_document(
    data: bytes,
    *,
    db: Connection,
    decode: DocumentReader,
    digest: bytes,
) -> Decoded[Document]:
    if cached := _cached_document(db, digest=digest):
        return Ok(cached)
    found = decode(data)
    if isinstance(found, Ok):
        _ = db.execute(
            "INSERT OR REPLACE INTO scip_documents_v4 VALUES (?, ?)",
            (digest, raised(DOCUMENT.render(found.value)).encode()),
        )
    return found


@final
@record
class Package:
    name: str
    version: str
    files: FrozenList[DistributionFile]


@final
@record
class PythonEnvironment:
    paths: FrozenList[PythonSearchPath]
    packages: FrozenList[Package]


@final
@keyed(camel)
@record
class PyrightFile:
    exclude: FrozenList[str] = FrozenList()
    python_version: str
    include: FrozenList[str]
    extra_paths: FrozenList[PythonSearchPath]


@keyed(camel)
class TsconfigOptions(TypedDict, closed=True):
    allow_js: bool
    type_roots: FrozenList[str]


@keyed(camel)
class TsconfigFile(TypedDict, closed=True):
    compiler_options: TsconfigOptions
    include: FrozenList[str]


type Packages = FrozenList[Package]
NO_ENVIRONMENT: Final = PythonEnvironment(
    paths=FrozenList(), packages=FrozenList()
)
CONFIG: Final = Json(PyrightFile, preserve_type=False)
TSCONFIG_FILE: Final = Json(TsconfigFile, preserve_type=False)
ENVIRONMENT: Final = Json(PythonEnvironment, preserve_type=False)
PACKAGES: Final = Json(Packages, preserve_type=False)
REBUILD: Final = "librarian.shell.interfaces.rebuild"
SOURCE: Final = "source"
INDEX: Final = "index.scip"
STAMP_SEPARATOR: Final = ";"
META_FILE: Final = "index.scip.json"
STAGING: Final = "index.tmp"
LOCK: Final = "index.lock"
DEPENDENCY_CACHE: Final = "librarian/deps"
INDEXER_CACHE: Final = "librarian/indexers"
NPM_CACHE: Final = "npm_config_cache"
SHARED_PINS: Final = FrozenOrderedDict(
    (str(pin), pin) for pin in (SCIP_PYTHON, SCIP_TYPESCRIPT)
)
NPM_BIN: Final = PurePosixPath("node_modules/.bin")
NPM_INSTALL: Final = (
    "npm install --no-save --no-audit --no-fund --loglevel=error --prefix"
)
SCIP_PYTHON_UPSTREAM: Final = "https://github.com/sourcegraph/scip-python.git"
SCIP_PYTHON_COMMIT: Final = "3b50a0697bddf623f6d879b53bf66b0656309db3"
SCIP_PYTHON_REF: Final = f"refs/tags/{SCIP_PYTHON_TAG}"
PATCHES: Final = "patches"
SCIP_PYTHON_PATCH_FILE: Final = f"scip-python-{SCIP_PYTHON_TAG}.patch"
SCIP_PYTHON_SOURCE: Final = "source"
NPM_DOWNLOADS: Final = ".npm"
SCIP_PYTHON_WORKSPACES: Final = FrozenList((
    ".",
    "packages/pyright-internal",
    "packages/pyright-scip",
))
NPM_CI: Final = "npm ci --ignore-scripts --no-audit --no-fund --loglevel=error"
WEBPACK: Final = "npx --no-install webpack --mode production"
SCIP_PYTHON_BUILT: Final = PurePosixPath("packages/pyright-scip")
SCIP_PYTHON_BUNDLE: Final = FrozenList(("index.js", "dist"))
SCIP_PYTHON_PACKAGE: Final = PurePosixPath("node_modules/scip-python")
SCIP_PYTHON_ENTRY: Final = NPM_BIN / "scip-python"
EXECUTABLE: Final = 0o755
LOG_FLAGS: Final = O_WRONLY | O_CREAT | O_APPEND
LOG_MODE: Final = 0o644
LAUNCH: Final = (
    "import os, sys; os.posix_spawn(sys.argv[1], sys.argv[1:], os.environ)"
)


@final
@record
class Detached:
    arguments: FrozenList[str]
    log: Path


type Launch = Callable[[Detached], None]


def launch_detached(detached: Detached) -> None:
    value(_launch(detached) > run)


@effect
async def _launch(detached: Detached) -> Ok[None]:
    launcher = await to_thread(
        posix_spawn,
        executable,
        (executable, "-I", "-S", "-c", LAUNCH, *detached.arguments),
        environ,
        file_actions=(
            (POSIX_SPAWN_OPEN, 0, devnull, O_RDONLY, 0),
            (POSIX_SPAWN_OPEN, 1, str(detached.log), LOG_FLAGS, LOG_MODE),
            (POSIX_SPAWN_DUP2, 1, 2),
        ),
        setpgroup=0,
    )
    _ = await to_thread(waitpid, launcher, 0)
    return Ok(None)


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

    def snapshot(self, digest: Digest) -> Snapshot:
        match self.snapshots.get(digest):
            case None:
                raise HistoryError(reason=f"Missing parsed snapshot {digest}")
            case node:
                text = raised(Utf8.parse(node.data))
                return raised(SNAPSHOT.parse(text)).snapshot

    def read(self, nodes: OrderedSequence[Object]) -> Documents:
        if self.database is not None:
            loaded = self._cached(nodes, database=self.database)
            if isinstance(loaded, Ok):
                return loaded.value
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
                "DELETE FROM scip_documents_v4 WHERE digest NOT IN (SELECT digest FROM used)"
            )
            return FrozenOrderedDict(
                (
                    node.id,
                    unwrapped(
                        _read_document(
                            node.data,
                            db=db,
                            decode=self.decode,
                            digest=bytes.fromhex(node.id),
                        )
                    ),
                )
                for node in nodes
            )


NO_MOUNTS: Final = FrozenList[IndexPart]()


def index_documents(
    local: IndexPart,
    *,
    mounted: OrderedSequence[IndexPart] = NO_MOUNTS,
    database: Path | None = None,
    decode: DocumentReader = document,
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
        snapshot=reader.snapshot,
        read=reader.read,
    )


class Indexer(Protocol):
    def index(
        self,
        root: Path,
        /,
        *,
        plan: IndexPlan,
        output: Path,
        prepared: PythonEnvironment | None,
    ) -> None: ...

    def prepare(
        self,
        root: Path,
        /,
        *,
        plan: IndexPlan,
    ) -> PythonEnvironment: ...

    def index_dependency(
        self,
        root: Path,
        /,
        *,
        dependency: Dependency,
        source: Path,
        environment: PythonEnvironment,
        output: Path,
    ) -> None: ...


type Install = Callable[[IndexerPin, Path], None]


@final
class RustAnalyzerVersionError(SubprocessError):
    def __init__(self, version: str) -> None:
        super().__init__(f"unexpected rust-analyzer version: {version}")


def _npm(arguments: Iterable[str], *, cwd: Path, downloads: Path) -> None:
    _ = start_process(
        Process(
            arguments=FrozenList(arguments),
            cwd=cwd,
            environment=FrozenOrderedDict(((NPM_CACHE, str(downloads)),)),
            output=ProcessOutput.DIAGNOSTIC,
        )
    )


def npm_install(spec: IndexerPin, into: Path) -> None:
    downloads = into / NPM_DOWNLOADS
    _npm(
        (*split(NPM_INSTALL), str(into), str(spec)),
        cwd=into,
        downloads=downloads,
    )
    remove_tree(downloads, mode=Removal.BEST_EFFORT)


@final
class UpstreamError(OSError):
    @override
    def __str__(self) -> str:
        return (
            f"librarian: cannot build scip-python {SCIP_PYTHON_TAG} as commit"
            f" {SCIP_PYTHON_COMMIT} of {SCIP_PYTHON_UPSTREAM} with its patch"
        )


def scip_python_patch() -> bytes:
    return (
        Path(__file__).with_name(PATCHES).joinpath(SCIP_PYTHON_PATCH_FILE)
    ).read_bytes()


def _checked(commit: Commit) -> Commit:
    if str(commit.id) != SCIP_PYTHON_COMMIT:
        raise UpstreamError
    return commit


def _patched_source(source: Path) -> None:
    patched = _patch_source(source)
    if isinstance(patched, Err):
        raise UpstreamError from patched.error


@catching(GitError)
def _patch_source(source: Path) -> None:
    repository = init_repository(str(source))
    _ = repository.remotes.create_anonymous(SCIP_PYTHON_UPSTREAM).fetch(
        [f"+{SCIP_PYTHON_REF}:{SCIP_PYTHON_REF}"], depth=1
    )
    commit = _checked(repository.revparse_single(SCIP_PYTHON_REF).peel(Commit))
    repository.reset(commit.id, ResetMode.HARD)
    repository.apply(
        Diff.parse_diff(scip_python_patch()), ApplyLocation.WORKDIR
    )


def _bundled(built: Path, *, into: Path) -> None:
    package = into / SCIP_PYTHON_PACKAGE
    package.mkdir(parents=True)
    for part in SCIP_PYTHON_BUNDLE:
        _ = (built / part).rename(package / part)
    (package / "index.js").chmod(EXECUTABLE)
    entry = into / SCIP_PYTHON_ENTRY
    entry.parent.mkdir(parents=True)
    entry.symlink_to(Path("..", SCIP_PYTHON_PACKAGE.name, "index.js"))


def build_scip_python(_spec: IndexerPin, into: Path) -> None:
    source = into / SCIP_PYTHON_SOURCE
    downloads = into / NPM_DOWNLOADS
    _patched_source(source)
    for part in SCIP_PYTHON_WORKSPACES:
        _npm(split(NPM_CI), cwd=source / part, downloads=downloads)
    _npm(split(WEBPACK), cwd=source / SCIP_PYTHON_BUILT, downloads=downloads)
    _bundled(source / SCIP_PYTHON_BUILT, into=into)
    remove_tree(source, mode=Removal.REQUIRED)
    remove_tree(downloads, mode=Removal.BEST_EFFORT)


BUILDS: Final = FrozenOrderedDict[IndexerPin, Install]((
    (SCIP_PYTHON, build_scip_python),
))


def pinned_install(spec: IndexerPin, into: Path) -> None:
    BUILDS.get(spec, npm_install)(spec, into)


@contextmanager
def _staging(target: Path) -> Generator[Path]:
    with scratch_directory(
        prefix=f".{target.name}-", inside=target.parent
    ) as staging:
        yield staging


def _published(staging: Path, target: Path) -> None:
    match renamed(staging, to=target) > run:
        case Err(error) if (target >> file_kind > run) != Ok(
            FileKind.DIRECTORY
        ):
            raise error
        case _:
            return


@final
@stateful
class SharedInstalls:
    path: Path
    install: Install = pinned_install

    @override
    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, SharedInstalls)
            and self.path == other.path
            and self.install == other.install
        )

    @override
    def __hash__(self) -> int:
        return hash((self.path, self.install))

    def directory(self, spec: IndexerPin) -> Path:
        return self.path / PurePosixPath(spec.name).name / spec.version

    def tool(self, spec: IndexerPin) -> Path:
        name = PurePosixPath(spec.name).name
        target = self.directory(spec)
        if (target >> file_kind > run) != Ok(FileKind.DIRECTORY):
            ensure_parents(target.parent)
            with _staging(target) as staging:
                self.install(spec, staging)
                _published(staging, target)
        return target / NPM_BIN / name


@final
@record
class Target:
    source: Path
    project: str
    version: str


@final
@stateful
class ProcessIndexer:
    installs: SharedInstalls
    workdir: Path
    version: Version
    environment: FrozenOrderedDict[str, str]
    start: Start = start_process

    @override
    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, ProcessIndexer)
            and self.installs == other.installs
            and self.workdir == other.workdir
            and self.version == other.version
            and self.environment == other.environment
            and self.start == other.start
        )

    @override
    def __hash__(self) -> int:
        return hash((
            self.installs,
            self.workdir,
            self.version,
            self.environment,
            self.start,
        ))

    @classmethod
    def beside(
        cls,
        database: Path,
        *,
        installs: Path,
        venv: Path,
    ) -> ProcessIndexer:
        return cls(
            installs=SharedInstalls(path=installs),
            workdir=database.with_name("scip-python"),
            version=VERSION,
            environment=uv_environment(venv),
        )

    def _resolved(self, arguments: OrderedSequence[str]) -> FrozenList[str]:
        match arguments:
            case ["npx", "--yes", spec, *rest] | [spec, *rest] if (
                pin := SHARED_PINS.get(spec)
            ) is not None:
                return FrozenList((str(self.installs.tool(pin)), *rest))
            case [first, *rest]:
                return FrozenList((first, *self._resolved(FrozenList(rest))))
            case _:
                return FrozenList()

    def _started(
        self,
        command: str,
        *,
        root: Path,
        output: ProcessOutput,
    ) -> str:
        arguments = self._resolved(FrozenList(split(command)))
        program, *_ = arguments
        return self.start(
            Process(
                arguments=arguments,
                cwd=root,
                environment=self.environment,
                output=output,
                inherit=Inherit.TOOLCHAIN
                if program == "uv"
                else Inherit.CALLER,
            )
        )

    def _run(
        self,
        command: str,
        *,
        root: Path,
        target: Target,
        part: Path,
    ) -> Path:
        if FrozenList(split(command)) == RUST_ARGUMENTS:
            version = self._started(
                RUST_ANALYZER_VERSION, root=root, output=ProcessOutput.CAPTURE
            ).strip()
            if version != f"{RUST_ANALYZER.name} {RUST_ANALYZER.version}":
                raise RustAnalyzerVersionError(version)
        _ = self._started(
            command.format(
                project=quote(target.project),
                version=quote(target.version),
                output=quote(str(part)),
                workdir=quote(str(self.workdir.resolve())),
            ),
            root=root,
            output=ProcessOutput.DIAGNOSTIC,
        )
        return part

    def prepare(self, root: Path, /, *, plan: IndexPlan) -> PythonEnvironment:
        for command in plan.setup:
            _ = self._started(
                command, root=root, output=ProcessOutput.DIAGNOSTIC
            )
        return self._environment(plan.environment, root=root)

    def _environment(
        self,
        command: str | None,
        *,
        root: Path,
    ) -> PythonEnvironment:
        match command:
            case None:
                return NO_ENVIRONMENT
            case _:
                text = self._started(
                    command, root=root, output=ProcessOutput.CAPTURE
                )
                return raised(ENVIRONMENT.parse(text))

    def _configure(
        self,
        plan: IndexPlan,
        *,
        source: Path,
        environment: PythonEnvironment,
    ) -> None:
        checkout = resolved(source)
        link = self.workdir / CHECKOUT_LINK
        ensure_directory(self.workdir)
        link.unlink(missing_ok=True)
        link.symlink_to(checkout, target_is_directory=True)
        config = pyright_config(
            PurePosixPath(checkout),
            search_paths=environment.paths,
            roots=plan.python_roots,
            files=plan.python_files,
        )
        _ = (self.workdir / PYRIGHT_CONFIG).write_bytes(
            raised(
                CONFIG.render(
                    PyrightFile(
                        python_version=config.python_version,
                        include=config.include,
                        exclude=FrozenList((
                            "**/__pycache__",
                            "**/node_modules",
                        ))
                        if plan.python_files
                        else FrozenList(),
                        extra_paths=config.extra_paths,
                    )
                )
            ).encode()
        )
        _ = (self.workdir / ENVIRONMENT_FILE).write_bytes(
            raised(PACKAGES.render(environment.packages)).encode()
        )

    def _tsconfig(self, inferred: InferredTsconfig, *, root: Path) -> None:
        config = typescript_config(
            PurePosixPath(resolved(root)), inferred=inferred
        )
        _ = (self.workdir / TSCONFIG).write_bytes(
            raised(
                TSCONFIG_FILE.render(
                    TsconfigFile(
                        compiler_options=TsconfigOptions(
                            allow_js=config.compiler_options.allow_js
                            is JavaScript.ALLOWED,
                            type_roots=config.compiler_options.type_roots,
                        ),
                        include=config.include,
                    )
                )
            ).encode()
        )

    def index_target(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        target: Target,
        output: Path,
        prepared: PythonEnvironment | None = None,
    ) -> None:
        environment = prepared or self.prepare(root, plan=plan)
        self._configure(plan, source=target.source, environment=environment)
        if plan.tsconfig is not None:
            self._tsconfig(plan.tsconfig, root=root)
        parts = FrozenList(
            self._run(
                command,
                root=root,
                target=target,
                part=output.with_name(f"{output.name}.part{number}"),
            )
            for number, command in enumerate(plan.commands)
        )
        data = b"".join(part.read_bytes() for part in parts)
        raised(data >> write(bytes) >> output > run)
        for part in parts:
            part.unlink()

    def index(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        output: Path,
        prepared: PythonEnvironment | None = None,
    ) -> None:
        self.index_target(
            root,
            plan=plan,
            prepared=prepared,
            target=Target(
                source=root, project=plan.project, version=self.version
            ),
            output=output,
        )

    def index_dependency(
        self,
        root: Path,
        *,
        dependency: Dependency,
        source: Path,
        environment: PythonEnvironment,
        output: Path,
    ) -> None:
        replace(self, workdir=output.parent).index_target(
            root,
            plan=dependency_plan(dependency.name),
            prepared=environment,
            target=Target(
                source=source,
                project=dependency.name,
                version=dependency.version,
            ),
            output=output,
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


RETAINED: Final = 4
CATALOG: Final = Json(Catalog, preserve_type=False)
GENERATION: Final = r"[a-f0-9]{64}"
SNAPSHOTS: Final = "snapshots"


@final
class InvalidAnalysisError(OSError):
    def __init__(self, path: Path) -> None:
        super().__init__(f"Missing or invalid index data: {path}")


@lru_cache(maxsize=1024)
def _snapshot_data(path: Path, _stamp: str) -> Object:
    node = Object.of(raised(FILE_BYTES(path)))
    if node.id != path.name:
        raise InvalidAnalysisError(path)
    return node


@catching(OSError)
def _snapshot_file(path: Path) -> Object:
    found = raised(FILE_LSTAT(path))
    if not S_ISREG(found.st_mode):
        raise InvalidAnalysisError(path)
    return _snapshot_data(path, file_stamp(found))


def _stored(directory: Path, meta: IndexManifest) -> StoredMeta | None:
    keys = FrozenOrderedSet(ref.digest for ref in meta.files)
    if not all(fullmatch(GENERATION, key) for key in keys):
        return None
    found = read_values(directory / SNAPSHOTS, keys, reader=_snapshot_file)
    snapshots = FrozenList(
        node
        for ref in meta.files
        if (node := found.get(ref.digest)) is not None
    )
    return (
        StoredMeta(meta=meta, snapshots=snapshots)
        if len(snapshots) == len(meta.files)
        else None
    )


def _publish_snapshots(directory: Path, meta: IndexUpdate) -> IndexManifest:
    encoded = EncodedMeta.of(meta)
    root = directory / SNAPSHOTS
    if encoded.additions:
        ensure_directory(root)
    for item in encoded.additions:
        path = root / item.id
        if read_optional(path) != item.data:
            raised(item.data >> write(bytes, mode="replace") >> path > run)
    if _stored(directory, encoded.manifest) is None:
        raise InvalidAnalysisError(root)
    return encoded.manifest


@final
@record
class _Selected:
    data: bytes
    meta: IndexManifest
    dependencies: FrozenList[DependencyIndex]


@final
@record
class Analysis:
    entry: Reference
    data: bytes
    stored: StoredMeta
    dependencies: FrozenList[DependencyIndex]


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
    data = read_optional(path.with_suffix(".scip"))
    if data is None or content_digest(data) != wire.meta.data:
        return None
    return _Selected(
        data=data,
        meta=replace(wire.meta, commit=request.commit),
        dependencies=FrozenList(each.indexed for each in wire.dependencies),
    )


type Reader = Callable[[_AnalysisRead], Result[_Selected | None, Malformed]]


def _reader() -> Reader:
    return lru_cache(maxsize=1)(_analysis)


@final
@stateful
class AnalysisStore:
    path: Path
    _read: Reader = field(default_factory=_reader, init=False, repr=False)

    @property
    def directory(self) -> Path:
        return self.path.with_name(f"{self.path.name}.analyses-v4")

    @property
    def catalog_path(self) -> Path:
        return self.directory / "catalog.json"

    @property
    def lock_path(self) -> Path:
        return self.path.with_name(f"{self.path.name}.lock")

    @property
    def log_path(self) -> Path:
        return self.path.with_name(f"{self.path.name}.log")

    def catalog(self) -> Catalog:
        found = self.catalog_path >> read(CATALOG) > run
        return found.value if isinstance(found, Ok) else Catalog()

    def failure(self, failed: FailedBuild) -> FailedBuild:
        ensure_directory(self.directory)
        self._save(replace(self.catalog(), failed=failed))
        return failed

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

    def selected(self, catalog: Catalog) -> Analysis | None:
        selected = next(iter(catalog.recent), None)
        return self.open(selected, commit=catalog.commit) if selected else None

    def open(self, entry: Reference, *, commit: str | None) -> Analysis | None:
        if not fullmatch(GENERATION, entry.generation):
            return None
        path = self.directory / f"{entry.generation}.json"
        stamp = _index_stamp(path.with_suffix(".scip"), path)
        if stamp == NO_INDEX:
            return None
        request = _AnalysisRead(
            path=path, entry=entry, commit=commit, stamp=stamp
        )
        match self._read(request):
            case Ok(_Selected() as selected) if stored := _stored(
                self.directory, selected.meta
            ):
                return Analysis(
                    entry=entry,
                    data=selected.data,
                    stored=stored,
                    dependencies=selected.dependencies,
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
    ) -> IndexManifest:
        if not _matches(staging, digest=meta.data):
            raise InvalidAnalysisError(staging)
        ensure_directory(self.directory)
        manifest = _publish_snapshots(self.directory, meta)
        payload = analysis_bytes(
            identity, meta=manifest, dependencies=dependencies
        )
        entry = Reference(identity=identity, generation=content_digest(payload))
        target = self.directory / entry.generation
        raised(renamed(staging, to=target.with_suffix(".scip")) > run)
        raised(
            payload
            >> write(bytes, mode="replace")
            >> target.with_suffix(".json")
            > run
        )
        self.select(entry, commit=meta.commit)
        return manifest

    def select(self, entry: Reference, *, commit: str | None) -> None:
        catalog = self.catalog()
        selected = catalog.selected(entry, commit=commit)
        if selected != catalog:
            self._save(selected)
        retained = FrozenOrderedSet(ref.generation for ref in selected.recent)
        for path in value(glob_paths(self.directory, "*") > run):
            if (
                path.suffix in {".json", ".scip"}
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


def dependency_cache(environment: EnvironmentVariables) -> Path:
    return cache_home(environment) / DEPENDENCY_CACHE


def indexer_cache(environment: EnvironmentVariables) -> Path:
    return cache_home(environment) / INDEXER_CACHE


def _ordered_files(dependency: Dependency) -> Dependency:
    return replace(dependency, files=FrozenList(sorted(dependency.files)))


def _mounted_sources(
    dependency: Dependency,
    *,
    sources: OrderedMapping[str, bytes],
) -> OrderedMapping[str, bytes]:
    return FrozenOrderedDict(
        (dependency.mounted(path), data) for path, data in sources.items()
    )


@lru_cache(maxsize=1)
def _dependency_data(
    selected: OrderedMapping[Path, str],
) -> OrderedMapping[Path, Object]:
    return FrozenOrderedDict(
        (entry, Object.of(data))
        for entry, stamp in selected.items()
        if stamp != NO_INDEX
        and (data := read_optional(entry / INDEX)) is not None
    )


def _dependency_part(
    entry: Path,
    *,
    dependency: Dependency,
    node: Object | None,
) -> IndexPart | None:
    if node is None:
        return None
    if (
        (meta := decoded_meta(read_optional(entry / META_FILE)))
        and meta.data == node.id
        and meta.commands == dependency_identity(dependency)
        and (stored := _stored(entry, meta))
    ):
        return IndexPart(
            stored=stored, data=node.data, prefix=dependency.mounted("")
        )
    return None


@final
@record
class _Mount:
    dependency: Dependency
    stamp: str
    part: IndexPart | None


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
                entry, dependency=indexed.dependency, node=data.get(entry)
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
        with _staging(entry) as work:
            source = work / SOURCE
            raised(_stage_sources(source, sources=sources) > run)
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
            if data is None or isinstance(decoded := decode_index(data), Err):
                return False
            meta = index_meta(
                None,
                commands=dependency_identity(dependency),
                sources=_mounted_sources(dependency, sources=sources),
                data=data,
            )
            valid = known_columns(
                decoded.value, meta=meta, prefix=dependency.mounted("")
            )
            if valid:
                written = work / META_FILE
                payload = dependency_bytes(_publish_snapshots(entry, meta))
                raised(payload >> write(bytes) >> written > run)
                raised(renamed(staging, to=entry / INDEX) > run)
                raised(renamed(written, to=entry / META_FILE) > run)
            return valid

    def build(
        self,
        root: Path,
        *,
        dependency: Dependency,
        indexer: Indexer,
        environment: PythonEnvironment,
    ) -> DependencyIndex | None:
        installed = _ordered_files(dependency)
        sources = read_all(Path(installed.location), installed.files)
        if len(sources) != len(installed.files):
            return None
        indexed = DependencyIndex(
            dependency=installed,
            digest=chunks_digest(
                chain(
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
                if self._fresh(indexed, sources=sources)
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
        (mounted,) = self.mounts(FrozenList((indexed,)))
        part = mounted.part
        return part is not None and unchanged(
            part.stored.meta,
            commands=part.stored.meta.commands,
            sources=_mounted_sources(indexed.dependency, sources=sources),
        )


@effect
async def _stage_sources(
    root: Path,
    *,
    sources: OrderedMapping[str, bytes],
) -> Ok[None]:
    await to_thread(root.mkdir)
    for path, data in sources.items():
        staged = root / path
        raised(await (staged.parent >> ensured_directory))
        raised(await (data >> write(bytes) >> staged))
    return Ok(None)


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

    def _output(self, plan: IndexPlan, *, staging: Path) -> bytes | None:
        attempted = (
            catching(OSError, SubprocessError)(self.indexer.index)(
                self.root, plan=plan, output=staging, prepared=self.prepared
            )
            if plan.commands
            else (b"" >> write(bytes) >> staging > run)
        )
        return read_optional(staging) if isinstance(attempted, Ok) else None

    def compatible(self, analysis: Analysis) -> bool:
        recorded = analysis.stored.meta
        previous = recorded.revision
        return previous is not None and (
            recorded.commands == self.plan.commands
            and compatible_index(recorded)
            and self.identity.context == previous.context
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

    def incremental(
        self,
        analysis: Analysis,
        *,
        staging: Path,
    ) -> IndexMeta[IndexFile] | None:
        if not self.compatible(analysis):
            return None
        recorded = analysis.stored.meta
        plan = narrowed(self.plan, taken=self.taken, recorded=recorded)
        if plan is None:
            return None
        patch = self._output(plan, staging=staging.with_suffix(".partial"))
        if patch is None:
            return None
        data = refreshed_index(
            analysis.data,
            output=patch,
            files=plan.python_files,
            taken=self.taken,
        )
        if data is None or isinstance(
            (data >> write(bytes) >> staging > run), Err
        ):
            return None
        return updated_meta(
            recorded, taken=self.taken, data=data, files=plan.python_files
        )

    def complete(self, staging: Path) -> IndexMeta | None:
        plan = self.plan
        data = self._output(plan, staging=staging)
        if data is None or isinstance(decoded := decode_index(data), Err):
            return None
        indexed = FrozenOrderedSet(indexable(decoded.value))
        meta = index_meta(
            self.taken.commit,
            commands=plan.commands,
            sources=FrozenOrderedDict(
                (path, source)
                for path, source in self.taken.sources.items()
                if path in indexed or PurePosixPath(path).name == "Cargo.toml"
            ),
            data=data,
        )
        if not known_columns(decoded.value, meta=meta):
            return None
        return replace(
            meta,
            syntax_errors=FrozenList(syntax_errors(decoded.value)),
            indexers=indexer_pins(plan.commands),
            revision=revision(
                taken=self.taken, plan=plan, context=self.identity.context
            ),
        )


@final
@stateful
class IndexView:
    stamp: str
    dependencies: FrozenList[Dependency]
    load: Callable[[], IndexInput]
    built: IndexInfo | None
    last: Build | None
    indexed: IndexedDependencies = FrozenOrderedDict()

    def mounted(self) -> Iterator[RepoPath]:
        for dependency in self.dependencies:
            yield from dependency.mounts()

    def dependency_indexes(
        self,
        wanted: Iterable[Dependency],
    ) -> OrderedMapping[PackageName, IndexManifest]:
        selected = FrozenOrderedSet(map(_ordered_files, wanted))
        return FrozenOrderedDict(
            (each.name, meta)
            for each in self.dependencies
            if each in selected
            and (meta := self.indexed.get(each.name)) is not None
        )

    def contents(self) -> IndexContents:
        return resolved_contents(self.load())


@final
@stateful
class IndexFiles:
    store: AnalysisStore
    cache: DependencyIndexes
    launch: Launch = launch_detached
    documents_db: Path | None = None
    supplied: Path | None = None

    @override
    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, IndexFiles)
            and self.store.path == other.store.path
            and self.cache == other.cache
            and self.launch == other.launch
            and self.documents_db == other.documents_db
            and self.supplied == other.supplied
        )

    @override
    def __hash__(self) -> int:
        return hash((
            self.store.path,
            self.cache,
            self.launch,
            self.documents_db,
            self.supplied,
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

    def view(self, *, decode: DocumentReader = document) -> IndexView:
        catalog = self.store.catalog()
        found = self.store.selected(catalog)
        if found is None:
            data = (
                read_optional(self.supplied)
                if self.supplied is not None
                and stat_optional(self.store.catalog_path) is None
                else None
            )
            return IndexView(
                stamp=f"supplied/{content_digest(data)}"
                if data is not None
                else NO_INDEX,
                dependencies=FrozenList(),
                load=partial(self._supplied, data, decode=decode),
                built=None,
                last=catalog.failed,
            )
        mounts = FrozenList(self.cache.mounts(found.dependencies))
        return IndexView(
            stamp=STAMP_SEPARATOR.join((
                found.entry.generation,
                *(mount.stamp for mount in mounts),
            )),
            dependencies=FrozenList(mount.dependency for mount in mounts),
            load=partial(self._read_index, found, mounts=mounts, decode=decode),
            built=found.stored.meta,
            last=catalog.failed or found.stored.meta,
            indexed=FrozenOrderedDict(
                (mount.dependency.name, mount.part.stored.meta)
                for mount in mounts
                if mount.part is not None
            ),
        )

    def built(self) -> IndexManifest | None:
        found = self.store.current()
        return found.stored.meta if found is not None else None

    def last_build(self) -> Build | None:
        return self.store.last_build()

    def busy(self) -> bool:
        with available(self.store.lock_path) as free:
            return not free

    def start(self, spawn: Callable[[], None]) -> bool:
        if self.busy():
            return False
        spawn()
        return True

    def rebuild(self, root: Path) -> bool:
        return self.start(
            partial(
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
        )

    def _supplied(
        self,
        data: bytes | None,
        *,
        decode: DocumentReader,
    ) -> IndexInput:
        if data is None:
            return NO_CONTENTS
        return index_documents(
            IndexPart(
                data=data,
                stored=StoredMeta(
                    meta=NO_CONTENTS.meta.with_files(FrozenList()),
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
        )

    def build(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        indexer: Indexer,
        snapshot: Callable[[], BuildSources],
    ) -> Build | None:
        with available(self.store.lock_path) as free:
            return (
                self._built(root, plan=plan, indexer=indexer, taken=snapshot())
                if free
                else None
            )

    def _mounted(
        self,
        root: Path,
        *,
        indexer: Indexer,
        taken: BuildSources,
        environment: PythonEnvironment,
    ) -> Iterator[DependencyIndex]:
        return (
            indexed
            for dependency in taken.dependencies
            if (
                indexed := self.cache.build(
                    root,
                    dependency=dependency,
                    indexer=indexer,
                    environment=environment,
                )
            )
            is not None
        )

    @catching(OSError, SubprocessError, FailureError)
    def _prepared(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        indexer: Indexer,
        taken: BuildSources,
    ) -> _Job | None:
        if plan.environment is not None:
            environment = indexer.prepare(root, plan=plan)
        elif taken.dependencies:
            environment = indexer.prepare(root, plan=dependency_plan(UNNAMED))
        else:
            environment = NO_ENVIRONMENT
        mounted = FrozenList(
            self._mounted(
                root, indexer=indexer, taken=taken, environment=environment
            )
        )
        if len(mounted) != len(taken.dependencies):
            return None
        identity = analysis_identity(
            plan,
            taken=taken,
            environment=AnalysisEnvironment(
                location=str(root),
                version=indexer.version
                if isinstance(indexer, ProcessIndexer)
                else VERSION,
                python=raised(ENVIRONMENT.render(environment)).encode(),
                mounted=dependency_manifest(mounted),
            ),
        )
        return (
            _Job(
                root=root,
                plan=plan,
                taken=taken,
                indexer=indexer,
                mounted=mounted,
                identity=identity,
                prepared=environment if plan.environment is not None else None,
            )
            if identity is not None
            else None
        )

    def _built(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        indexer: Indexer,
        taken: BuildSources,
    ) -> Build:
        failed = FailedBuild(commit=taken.commit, commands=plan.commands)
        inputs = taken.sources | taken.settings
        if read_all(root, inputs) != inputs:
            return self.store.failure(failed)
        match self._prepared(root, plan=plan, indexer=indexer, taken=taken):
            case Ok(_Job() as job):
                pass
            case _:
                return self.store.failure(failed)
        if retained := job.retained(self.store):
            self.store.select(retained.entry, commit=taken.commit)
            return retained.stored.meta
        return self._indexed(job) or self.store.failure(failed)

    def _indexed(self, job: _Job) -> IndexManifest | None:
        with _staging(self.store.path) as work:
            staging = work / STAGING
            previous = self.store.current()
            updated = (
                job.incremental(previous, staging=staging)
                if previous is not None
                else None
            )
            meta = updated or job.complete(staging)
            if meta is None:
                return None
            published = catching(OSError)(self.store.publish)(
                staging,
                identity=job.identity.exact,
                meta=meta,
                dependencies=job.mounted,
            )
            return published.value if isinstance(published, Ok) else None
