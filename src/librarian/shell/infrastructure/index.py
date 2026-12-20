from contextlib import contextmanager
from dataclasses import field, replace
from fcntl import LOCK_EX, LOCK_NB, flock
from functools import lru_cache, partial
from hashlib import sha256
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
from shlex import quote, split
from shutil import rmtree
from sqlite3 import DatabaseError
from stat import S_ISREG
from subprocess import SubprocessError
from sys import executable
from typing import Annotated, Final, Protocol, assert_never, final, override
lazy from collections.abc import Callable, Generator, Iterable, Iterator
lazy from sqlite3 import Connection
lazy from typing import BinaryIO

from pydantic import (
    BeforeValidator,
    ConfigDict,
    PlainSerializer,
    TypeAdapter,
    ValidationError,
    with_config,
)
from pydantic.alias_generators import to_camel
from pygit2 import Commit, Diff, GitError, init_repository
from pygit2.enums import ApplyLocation, ResetMode
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.effect import Effect, effect, threaded
from std.files import allocate_directory, renamed, write_bytes
from std.record import record, stateful
from std.result import Err, Ok, catching, raised, value

from librarian.core.dependencies import Dependency, merged, mounted
from librarian.core.digests import (
    Digest,
    chunks_digest,
    content_digest,
    source_chunks,
)
from librarian.core.graph import NO_INDEX
from librarian.core.implicit import (
    Access,
    Declared,
    DeclaredType,
    Dispatch,
    Elements,
    ImplicitCall,
    Iteration,
    TypeAlias,
    Typed,
    TypeRef,
)
from librarian.core.incremental import (
    index_context,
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
    compatible_index,
    dependency_identity,
    dependency_plan,
    indexer_pins,
    pyright_config,
    rust_source_version,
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
    IndexMeta,
    IndexRevision,
    Snapshot,
    decode_index,
    document,
    document_blobs,
    index_meta,
    indexable,
    scip_edges,
    syntax_errors,
    unchanged,
)
from librarian.core.symbols import Span
from librarian.shell.file_reads import read_all
from librarian.shell.infrastructure.shared.database import transaction
from librarian.shell.infrastructure.shared.files import (
    cache_home,
    ensure_directory,
    ensure_parents,
    open_lock,
    read_optional,
    resolved,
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
from librarian.shell.wire import Listed, WirePath, WireSymbol, wire_symbol
lazy from librarian.core.indexers import (
    Build,
    BuildSources,
    IndexPlan,
    InferredTsconfig,
)
lazy from librarian.core.keys import Version

type DocumentReader = Callable[[bytes], Decoded[Document]]

DOCUMENT: Final = TypeAdapter(Document)
PAYLOAD: Final = TypeAdapter[tuple[bytes] | None](tuple[bytes] | None)
TABLE: Final = "CREATE TABLE IF NOT EXISTS scip_documents_v2 (digest BLOB PRIMARY KEY, payload BLOB NOT NULL) WITHOUT ROWID"


def _cached_document(db: Connection, *, digest: bytes) -> Document | None:
    cached = _validated_document(db, digest=digest)
    if isinstance(cached, Ok):
        return cached.value
    getLogger(__name__).warning(
        "Rebuilding invalid cached SCIP document: %s",
        cached.error.errors(include_input=False, include_url=False),
    )
    return None


@catching(ValidationError)
def _validated_document(db: Connection, *, digest: bytes) -> Document | None:
    row = PAYLOAD.validate_python(
        db.execute(
            "SELECT payload FROM scip_documents_v2 WHERE digest = ?",
            (digest,),
        ).fetchone()
    )
    if row is None:
        return None
    (payload,) = row
    return DOCUMENT.validate_json(payload)


def _read_document(
    data: bytes, *, db: Connection, decode: DocumentReader
) -> Decoded[Document]:
    digest = sha256(data).digest()
    _ = db.execute("INSERT OR IGNORE INTO used VALUES (?)", (digest,))
    if cached := _cached_document(db, digest=digest):
        return Ok(cached)
    found = decode(data)
    if isinstance(found, Ok):
        _ = db.execute(
            "INSERT OR REPLACE INTO scip_documents_v2 VALUES (?, ?)",
            (digest, DOCUMENT.dump_json(found.value)),
        )
    return found


@final
@record
class WireElements:
    form: TypeRef
    arguments: Listed[WireDeclaredType]

    @property
    def elements(self) -> Elements:
        return Elements(
            form=self.form,
            arguments=FrozenList(
                argument.declared_type for argument in self.arguments
            ),
        )


@final
@record
class WireDeclaredType:
    members: Listed[TypeRef]
    elements: Listed[WireElements]
    sources: Listed[Typed]

    @property
    def declared_type(self) -> DeclaredType:
        return DeclaredType(
            members=self.members,
            elements=FrozenList(each.elements for each in self.elements),
            sources=self.sources,
        )


def _wire_declared_type(declared: DeclaredType) -> WireDeclaredType:
    return WireDeclaredType(
        members=declared.members,
        elements=FrozenList(
            WireElements(
                form=each.form,
                arguments=FrozenList(map(_wire_declared_type, each.arguments)),
            )
            for each in declared.elements
        ),
        sources=declared.sources,
    )


@final
@record
class WireDeclared:
    name: Span
    declared: WireDeclaredType

    @property
    def found(self) -> Declared:
        return Declared(name=self.name, declared=self.declared.declared_type)


def _wire_declared(declared: Declared) -> WireDeclared:
    return WireDeclared(
        name=declared.name, declared=_wire_declared_type(declared.declared)
    )


@final
@record
class WireTypeAlias:
    alias: TypeRef
    aliased: WireDeclaredType
    parameters: Listed[str]

    @property
    def type_alias(self) -> TypeAlias:
        return TypeAlias(
            alias=self.alias,
            aliased=self.aliased.declared_type,
            parameters=self.parameters,
        )


@final
@record
class WireDispatch:
    declared: Listed[WireDeclared]
    returns: Listed[WireDeclared]
    aliases: Listed[WireTypeAlias]
    iterations: Listed[Iteration]
    accesses: Listed[Access]

    @property
    def dispatch(self) -> Dispatch:
        return Dispatch(
            declared=FrozenList(each.found for each in self.declared),
            returns=FrozenList(each.found for each in self.returns),
            aliases=FrozenList(each.type_alias for each in self.aliases),
            iterations=self.iterations,
            accesses=self.accesses,
        )


def wire_dispatch(dispatch: Dispatch) -> WireDispatch:
    return WireDispatch(
        declared=FrozenList(map(_wire_declared, dispatch.declared)),
        returns=FrozenList(map(_wire_declared, dispatch.returns)),
        aliases=FrozenList(
            WireTypeAlias(
                alias=each.alias,
                aliased=_wire_declared_type(each.aliased),
                parameters=each.parameters,
            )
            for each in dispatch.aliases
        ),
        iterations=dispatch.iterations,
        accesses=dispatch.accesses,
    )


@final
@record
class WireSnapshot:
    path: WirePath
    hash: str
    symbols: Listed[WireSymbol]
    imports: Listed[int]
    module_names: Listed[TypeRef]
    implicit: Listed[ImplicitCall]
    dispatch: WireDispatch
    bodies: Listed[Span]

    @property
    def snapshot(self) -> Snapshot:
        return Snapshot(
            path=self.path,
            hash=self.hash,
            symbols=FrozenList(each.symbol for each in self.symbols),
            imports=self.imports,
            module_names=self.module_names,
            implicit=self.implicit,
            dispatch=self.dispatch.dispatch,
            bodies=self.bodies,
        )


def _wire_snapshot(snapshot: Snapshot) -> WireSnapshot:
    return WireSnapshot(
        path=snapshot.path,
        hash=snapshot.hash,
        symbols=FrozenList(map(wire_symbol, snapshot.symbols)),
        imports=snapshot.imports,
        module_names=snapshot.module_names,
        implicit=snapshot.implicit,
        dispatch=wire_dispatch(snapshot.dispatch),
        bodies=snapshot.bodies,
    )


@final
@record
class DependencyIndex:
    dependency: Dependency
    digest: Digest


@final
@record
class WireDependencyIndex:
    name: str
    version: str
    pin: str
    location: str
    files: Listed[str]
    environment: str
    digest: Digest

    @property
    def indexed(self) -> DependencyIndex:
        return DependencyIndex(
            dependency=Dependency(
                name=PackageName(self.name),
                version=self.version,
                pin=self.pin,
                location=self.location,
                files=FrozenList(map(DistributionFile, self.files)),
                environment=self.environment,
            ),
            digest=self.digest,
        )


def _wire_dependency(indexed: DependencyIndex) -> WireDependencyIndex:
    dependency = indexed.dependency
    return WireDependencyIndex(
        name=dependency.name,
        version=dependency.version,
        pin=dependency.pin,
        location=dependency.location,
        files=FrozenList(map(str, dependency.files)),
        environment=dependency.environment,
        digest=indexed.digest,
    )


@final
@with_config(ConfigDict(defer_build=True))
@record
class WireIndexMeta:
    commit: str | None
    files: Listed[WireSnapshot]
    commands: Listed[str]
    syntax_errors: Listed[WirePath]
    revision: IndexRevision | None
    data: Digest | None
    rust_source_version: int = 0
    indexers: Listed[IndexerPin] = FrozenList()

    @property
    def meta(self) -> IndexMeta:
        return IndexMeta(
            commit=self.commit,
            files=FrozenList(each.snapshot for each in self.files),
            commands=self.commands,
            syntax_errors=self.syntax_errors,
            rust_source_version=self.rust_source_version,
            revision=self.revision,
            data=self.data,
            indexers=self.indexers,
        )


def wire_index_meta(meta: IndexMeta) -> WireIndexMeta:
    return WireIndexMeta(
        commit=meta.commit,
        files=FrozenList(map(_wire_snapshot, meta.files)),
        commands=meta.commands,
        syntax_errors=meta.syntax_errors,
        revision=meta.revision,
        data=meta.data,
        rust_source_version=meta.rust_source_version,
        indexers=meta.indexers,
    )


@final
@record
class WireFailedBuild:
    commit: str | None
    commands: Listed[str]


@final
@record
class Package:
    name: str
    version: str
    files: Listed[str]


@final
@record
class PythonEnvironment:
    paths: Listed[str]
    packages: Listed[Package]


@final
@with_config(ConfigDict(alias_generator=to_camel, serialize_by_alias=True))
@record
class PyrightFile:
    exclude: Listed[str] = FrozenList()
    python_version: str
    include: Listed[str]
    extra_paths: Listed[str]


def _javascript_mode(allowed: object) -> object:
    if isinstance(allowed, bool):
        return JavaScript.ALLOWED if allowed else JavaScript.DISALLOWED
    return allowed


def _allows_javascript(mode: JavaScript) -> bool:
    return mode is JavaScript.ALLOWED


type WireJavaScript = Annotated[
    JavaScript,
    BeforeValidator(_javascript_mode),
    PlainSerializer(_allows_javascript),
]


@final
@with_config(ConfigDict(alias_generator=to_camel, serialize_by_alias=True))
@record
class TsconfigOptions:
    allow_js: WireJavaScript
    type_roots: Listed[str]


@final
@with_config(ConfigDict(alias_generator=to_camel, serialize_by_alias=True))
@record
class TsconfigFile:
    compiler_options: TsconfigOptions
    include: Listed[str]


type Packages = Listed[Package]
type WireDependencies = Listed[WireDependencyIndex]
NO_ENVIRONMENT: Final = PythonEnvironment(
    paths=FrozenList(), packages=FrozenList()
)
META: Final = TypeAdapter(WireIndexMeta)
FAILED: Final = TypeAdapter(WireFailedBuild)
CONFIG: Final = TypeAdapter(PyrightFile)
TSCONFIG_FILE: Final = TypeAdapter(TsconfigFile)
ENVIRONMENT: Final = TypeAdapter(PythonEnvironment)
PACKAGES: Final = TypeAdapter[Packages](Packages)
DEPENDENCIES: Final = TypeAdapter[WireDependencies](WireDependencies)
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
    spawn = partial(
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
    _ = value(run(threaded(spawn) >> _wait_for_launcher))


def _wait_for_launcher(launcher: int) -> Effect[tuple[int, int]]:
    return threaded(partial(waitpid, launcher, 0))


def _decoded(data: bytes | None) -> IndexMeta | None:
    if data is None:
        return None
    decoded = _validate_meta(data)
    return decoded.value if isinstance(decoded, Ok) else None


@catching(ValidationError)
def _validate_meta(data: bytes) -> IndexMeta:
    return META.validate_json(data).meta


def _meta_reader() -> Callable[[bytes | None], IndexMeta | None]:
    return lru_cache(maxsize=1)(_decoded)


def _failed(data: bytes | None) -> FailedBuild | None:
    if data is None:
        return None
    failed = _validate_failed(data)
    if isinstance(failed, Err):
        return None
    wire = failed.value
    return FailedBuild(commit=wire.commit, commands=wire.commands)


@catching(ValidationError)
def _validate_failed(data: bytes) -> WireFailedBuild:
    return FAILED.validate_json(data)


def unwrapped[T](decoded: Decoded[T]) -> T:
    match decoded:
        case Ok(value):
            return value
        case Err(failure):
            raise failure
        case _:
            assert_never(decoded)


def _documents(data: bytes, *, read: DocumentReader) -> Iterator[Document]:
    return (unwrapped(read(blob)) for blob in unwrapped(document_blobs(data)))


@contextmanager
def _exclusive(lock: Path) -> Generator[bool]:
    with open_lock(lock) as held:
        yield isinstance(_try_lock(held), Ok)


@catching(BlockingIOError)
def _try_lock(held: BinaryIO) -> None:
    flock(held, LOCK_EX | LOCK_NB)


class Indexer(Protocol):
    def index(
        self, root: Path, /, *, plan: IndexPlan, output: Path
    ) -> None: ...

    def dependency_environment(self, root: Path, /) -> PythonEnvironment: ...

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
    _clean_tree(downloads)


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
    value(run(threaded(partial(rmtree, source))))
    _clean_tree(downloads)


BUILDS: Final = FrozenOrderedDict[IndexerPin, Install]((
    (SCIP_PYTHON, build_scip_python),
))


def pinned_install(spec: IndexerPin, into: Path) -> None:
    BUILDS.get(spec, npm_install)(spec, into)


def _clean_tree(path: Path) -> None:
    value(run(threaded(partial(rmtree, path, ignore_errors=True))))


@contextmanager
def _staging(target: Path) -> Generator[Path]:
    staging = raised(
        run(allocate_directory(prefix=f".{target.name}-", inside=target.parent))
    )
    try:
        yield staging
    finally:
        _clean_tree(staging)


def _published(staging: Path, target: Path) -> None:
    done = run(renamed(staging, to=target))
    if isinstance(done, Err) and not value(run(threaded(target.is_dir))):
        raise done.error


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

    def tool(self, spec: IndexerPin) -> Path:
        name = PurePosixPath(spec.name).name
        target = self.path / name / spec.version
        if not value(run(threaded(target.is_dir))):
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
        cls, database: Path, *, installs: Path, venv: Path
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
        self, command: str, *, root: Path, output: ProcessOutput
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
        self, command: str, *, root: Path, target: Target, part: Path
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

    def _prepare(self, command: str, *, root: Path) -> None:
        _ = self._started(command, root=root, output=ProcessOutput.DIAGNOSTIC)

    def _environment(
        self, command: str | None, *, root: Path
    ) -> PythonEnvironment:
        match command:
            case None:
                return NO_ENVIRONMENT
            case _:
                return ENVIRONMENT.validate_json(
                    self._started(
                        command, root=root, output=ProcessOutput.CAPTURE
                    )
                )

    def _configure(
        self, plan: IndexPlan, *, source: Path, environment: PythonEnvironment
    ) -> None:
        checkout = resolved(source)
        link = self.workdir / CHECKOUT_LINK
        ensure_directory(self.workdir)
        link.unlink(missing_ok=True)
        link.symlink_to(checkout, target_is_directory=True)
        config = pyright_config(
            PurePosixPath(checkout),
            search_paths=environment.paths,
            files=plan.python_files,
        )
        _ = (self.workdir / PYRIGHT_CONFIG).write_bytes(
            CONFIG.dump_json(
                PyrightFile(
                    python_version=config.python_version,
                    include=config.include,
                    exclude=FrozenList(("**/__pycache__", "**/node_modules"))
                    if plan.python_files
                    else FrozenList(),
                    extra_paths=FrozenList(config.extra_paths),
                )
            )
        )
        _ = (self.workdir / ENVIRONMENT_FILE).write_bytes(
            PACKAGES.dump_json(environment.packages)
        )

    def _tsconfig(self, inferred: InferredTsconfig, *, root: Path) -> None:
        config = typescript_config(
            PurePosixPath(resolved(root)), inferred=inferred
        )
        _ = (self.workdir / TSCONFIG).write_bytes(
            TSCONFIG_FILE.dump_json(
                TsconfigFile(
                    compiler_options=TsconfigOptions(
                        allow_js=config.compiler_options.allow_js,
                        type_roots=config.compiler_options.type_roots,
                    ),
                    include=config.include,
                )
            )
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
        for command in plan.setup:
            self._prepare(command, root=root)
        environment = (
            prepared
            if prepared is not None
            else self._environment(plan.environment, root=root)
        )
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
        raised(
            run(
                write_bytes(
                    output, b"".join(part.read_bytes() for part in parts)
                )
            )
        )
        for part in parts:
            part.unlink()

    def index(self, root: Path, *, plan: IndexPlan, output: Path) -> None:
        self.index_target(
            root,
            plan=plan,
            target=Target(
                source=root, project=plan.project, version=self.version
            ),
            output=output,
        )

    def dependency_environment(self, root: Path, /) -> PythonEnvironment:
        return self._environment(
            dependency_plan(UNNAMED).environment, root=root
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


def _index_stamp(path: Path, meta: Path) -> str:
    data = stat_optional(path)
    if data is None or not S_ISREG(data.st_mode):
        return NO_INDEX
    found = stat_optional(meta)
    return (
        f"{file_stamp(found)}:{file_stamp(data)}"
        if found is not None
        else NO_INDEX
    )


@lru_cache(maxsize=128)
def _digest(path: Path, _stamp: str) -> Digest | None:
    data = read_optional(path)
    return content_digest(data) if data is not None else None


def _matches(path: Path, *, meta: IndexMeta) -> bool:
    found = stat_optional(path)
    return (
        meta.data is not None
        and found is not None
        and S_ISREG(found.st_mode)
        and _digest(path, file_stamp(found)) == meta.data
    )


def dependency_cache(environment: EnvironmentVariables) -> Path:
    return cache_home(environment) / DEPENDENCY_CACHE


def indexer_cache(environment: EnvironmentVariables) -> Path:
    return cache_home(environment) / INDEXER_CACHE


def _ordered_files(dependency: Dependency) -> Dependency:
    return replace(dependency, files=FrozenList(sorted(dependency.files)))


def _mounted_sources(
    dependency: Dependency, *, sources: OrderedMapping[str, bytes]
) -> OrderedMapping[str, bytes]:
    return FrozenOrderedDict(
        (dependency.mounted(path), data) for path, data in sources.items()
    )


@final
@record
class IndexDocuments:
    documents: FrozenList[Document]
    meta: IndexMeta

    def contents(self) -> IndexContents:
        return IndexContents(
            edges=scip_edges(self.documents, meta=self.meta), meta=self.meta
        )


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

    def _current(self, indexed: DependencyIndex) -> IndexMeta | None:
        entry = self._entry(indexed)
        meta = _decoded(read_optional(entry / META_FILE))
        return (
            meta
            if meta is not None
            and meta.commands == dependency_identity(indexed.dependency)
            and _matches(entry / INDEX, meta=meta)
            else None
        )

    def indexed(
        self, dependencies: Iterable[DependencyIndex]
    ) -> OrderedMapping[PackageName, IndexMeta]:
        return FrozenOrderedDict(
            (indexed.dependency.name, meta)
            for indexed in dependencies
            if (meta := self._current(indexed)) is not None
        )

    def stamp(self, indexed: DependencyIndex) -> str:
        entry = self._entry(indexed)
        stamp = _index_stamp(entry / INDEX, entry / META_FILE)
        return f"{indexed.digest}:{stamp}"

    def mounted(
        self,
        indexed: DependencyIndex,
        *,
        read: DocumentReader = document,
    ) -> IndexDocuments | None:
        entry = self._entry(indexed)
        match self._current(indexed), read_optional(entry / INDEX):
            case IndexMeta() as meta, bytes() as data if (
                content_digest(data) == meta.data
            ):
                return IndexDocuments(
                    documents=FrozenList(
                        mounted(
                            FrozenList(_documents(data, read=read)),
                            dependency=indexed.dependency,
                        )
                    ),
                    meta=meta,
                )
            case _:
                return None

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
            raised(run(_stage_sources(source, sources=sources)))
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
            meta = index_meta(
                None,
                commands=dependency_identity(dependency),
                sources=_mounted_sources(dependency, sources=sources),
                data=data,
            )
            written = work / META_FILE
            raised(
                run(write_bytes(written, META.dump_json(wire_index_meta(meta))))
            )
            raised(run(renamed(staging, to=entry / INDEX)))
            raised(run(renamed(written, to=entry / META_FILE)))
        return True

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
        indexed = DependencyIndex(
            dependency=installed,
            digest=chunks_digest(
                chain(
                    (PACKAGES.dump_json(environment.packages),),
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
        self, indexed: DependencyIndex, *, sources: OrderedMapping[str, bytes]
    ) -> bool:
        meta = self._current(indexed)
        return meta is not None and unchanged(
            meta,
            commands=meta.commands,
            sources=_mounted_sources(indexed.dependency, sources=sources),
        )


@effect
async def _stage_sources(
    root: Path, *, sources: OrderedMapping[str, bytes]
) -> Ok[None]:
    _ = await threaded(root.mkdir)
    for path, data in sources.items():
        staged = root / path
        _ = await threaded(
            partial(staged.parent.mkdir, parents=True, exist_ok=True)
        )
        raised(await write_bytes(staged, data))
    return Ok(None)


@final
@record
class IndexPaths:
    path: Path

    @property
    def dependencies_path(self) -> Path:
        return self.path.with_name(f"{self.path.name}.deps.json")

    @property
    def meta_path(self) -> Path:
        return self.path.with_name(f"{self.path.name}.json")

    @property
    def lock_path(self) -> Path:
        return self.path.with_name(f"{self.path.name}.lock")

    @property
    def failed_path(self) -> Path:
        return self.path.with_name(f"{self.path.name}.failed.json")

    @property
    def log_path(self) -> Path:
        return self.path.with_name(f"{self.path.name}.log")


@final
@stateful
class _Job:
    root: Path
    plan: IndexPlan
    taken: BuildSources
    indexer: Indexer
    mounted: bytes
    context: Digest

    def _output(self, plan: IndexPlan, *, staging: Path) -> bytes | None:
        attempted = (
            catching(OSError, SubprocessError)(self.indexer.index)(
                self.root, plan=plan, output=staging
            )
            if plan.commands
            else run(write_bytes(staging, b""))
        )
        return read_optional(staging) if isinstance(attempted, Ok) else None

    def compatible(self, recorded: IndexMeta) -> bool:
        previous = recorded.revision
        return previous is not None and (
            recorded.commands == self.plan.commands
            and compatible_index(recorded)
            and self.context == previous.context
        )

    def incremental(
        self, recorded: IndexMeta, *, path: Path, staging: Path
    ) -> IndexMeta | None:
        match (
            recorded.revision,
            narrowed(self.plan, taken=self.taken, recorded=recorded),
        ):
            case IndexRevision(), IndexPlan() as plan:
                pass
            case _:
                return None
        previous = read_optional(path)
        if previous is None or content_digest(previous) != recorded.data:
            return None
        patch = self._output(plan, staging=staging.with_suffix(".partial"))
        if patch is None:
            return None
        data = refreshed_index(previous, output=patch, files=plan.python_files)
        if data is None or isinstance(run(write_bytes(staging, data)), Err):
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
            rust_source_version=rust_source_version(plan.commands),
        )
        return replace(
            meta,
            syntax_errors=FrozenList(syntax_errors(decoded.value)),
            indexers=indexer_pins(plan.commands),
            revision=revision(
                taken=self.taken, plan=plan, context=self.context
            ),
        )


@final
@stateful
class IndexFiles:
    path: Path
    cache: DependencyIndexes
    launch: Launch = launch_detached
    documents_db: Path | None = None
    _read_meta: Callable[[bytes | None], IndexMeta | None] = field(
        default_factory=_meta_reader, init=False, compare=False, repr=False
    )

    @override
    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, IndexFiles)
            and self.path == other.path
            and self.cache == other.cache
            and self.launch == other.launch
            and self.documents_db == other.documents_db
        )

    @override
    def __hash__(self) -> int:
        return hash((self.path, self.cache, self.launch, self.documents_db))

    @classmethod
    def beside(
        cls, database: Path, *, override: str | None, cache: Path
    ) -> IndexFiles:
        path = Path(override) if override else database.with_name("index.scip")
        if override:
            ensure_parents(path.parent)
        documents = database.with_suffix(".scip-documents.db")
        return cls(
            path=path,
            cache=DependencyIndexes(path=cache),
            documents_db=None
            if resolved(path) == resolved(documents)
            else documents,
        )

    @property
    def paths(self) -> IndexPaths:
        return IndexPaths(path=self.path)

    def _dependencies(self) -> OrderedSequence[DependencyIndex]:
        data = read_optional(self.paths.dependencies_path)
        if data is None:
            return FrozenList()
        wire = _validate_dependencies(data)
        if isinstance(wire, Err):
            return FrozenList()
        return FrozenList(each.indexed for each in wire.value)

    def dependency_indexes(
        self, dependencies: Iterable[Dependency]
    ) -> FrozenOrderedDict[PackageName, IndexMeta]:
        wanted = FrozenOrderedSet(map(_ordered_files, dependencies))
        return FrozenOrderedDict.of(
            self.cache.indexed(
                indexed
                for indexed in self._dependencies()
                if indexed.dependency in wanted
            )
        )

    def mounts(self) -> FrozenOrderedDict[str, str]:
        return FrozenOrderedDict(self._mounts())

    def _mounts(self) -> Iterator[tuple[str, str]]:
        dependencies = (indexed.dependency for indexed in self._dependencies())
        return (
            (str(path), str(PurePosixPath(dependency.location, file)))
            for dependency in dependencies
            for path, file in dependency.mounts().items()
        )

    def stamp(self) -> str:
        stamp = _index_stamp(self.path, self.paths.meta_path)
        if stamp == NO_INDEX:
            return NO_INDEX
        return STAMP_SEPARATOR.join((
            stamp,
            *map(self.cache.stamp, self._dependencies()),
        ))

    def meta(self) -> IndexMeta:
        return self.built() or NO_CONTENTS.meta

    def built(self) -> IndexMeta | None:
        meta = self._read_meta(read_optional(self.paths.meta_path))
        return (
            meta
            if meta is not None and _matches(self.path, meta=meta)
            else None
        )

    def last_build(self) -> Build | None:
        return _failed(read_optional(self.paths.failed_path)) or self.built()

    def busy(self) -> bool:
        with _exclusive(self.paths.lock_path) as free:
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
                    log=self.paths.log_path,
                ),
            )
        )

    def contents(self, *, decode: DocumentReader = document) -> IndexContents:
        data = read_optional(self.path)
        if data is None:
            return NO_CONTENTS
        payload = read_optional(self.paths.meta_path)
        meta = self._read_meta(payload)
        if payload is not None and (
            meta is None or meta.data != content_digest(data)
        ):
            return NO_CONTENTS
        return self._read_index(
            data, meta=meta or NO_CONTENTS.meta, decode=decode
        ).contents()

    def _read_index(
        self, data: bytes, *, meta: IndexMeta, decode: DocumentReader
    ) -> IndexDocuments:
        if self.documents_db is not None:
            loaded = self._load_cached_documents(
                data, database=self.documents_db, meta=meta, decode=decode
            )
            if isinstance(loaded, Ok):
                return loaded.value
            getLogger(__name__).warning(
                "Unable to use SCIP document cache %s: %s",
                self.documents_db,
                loaded.error,
            )
        return self._load_documents(data, meta=meta, read=decode)

    @catching(DatabaseError)
    def _load_cached_documents(
        self,
        data: bytes,
        *,
        database: Path,
        meta: IndexMeta,
        decode: DocumentReader,
    ) -> IndexDocuments:
        with transaction(database) as db:
            _ = db.execute(TABLE)
            _ = db.execute(
                "CREATE TEMP TABLE used (digest BLOB PRIMARY KEY) WITHOUT ROWID"
            )
            loaded = self._load_documents(
                data,
                meta=meta,
                read=partial(_read_document, db=db, decode=decode),
            )
            _ = db.execute(
                "DELETE FROM scip_documents_v2 WHERE digest NOT IN (SELECT digest FROM used)"
            )
            return loaded

    def _load_documents(
        self, data: bytes, *, meta: IndexMeta, read: DocumentReader
    ) -> IndexDocuments:
        found = FrozenList(
            each
            for indexed in self._dependencies()
            if (each := self.cache.mounted(indexed, read=read)) is not None
        )
        documents = FrozenList((
            *_documents(data, read=read),
            *(doc for each in found for doc in each.documents),
        ))
        return IndexDocuments(
            documents=documents,
            meta=merged(meta, mounted=FrozenList(each.meta for each in found)),
        )

    def documents(self) -> FrozenList[Document]:
        return unwrapped(decode_index(self.path.read_bytes()))

    def write_meta(self, meta: IndexMeta) -> IndexMeta:
        _ = self.paths.meta_path.write_bytes(
            META.dump_json(wire_index_meta(meta))
        )
        return meta

    def build(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        indexer: Indexer,
        snapshot: Callable[[], BuildSources],
    ) -> Build | None:
        with _exclusive(self.paths.lock_path) as free:
            return (
                self._built(root, plan=plan, indexer=indexer, taken=snapshot())
                if free
                else None
            )

    def _failure(self, failed: FailedBuild) -> FailedBuild:
        _ = self.paths.failed_path.write_bytes(
            FAILED.dump_json(
                WireFailedBuild(commit=failed.commit, commands=failed.commands)
            )
        )
        return failed

    def _mounted(
        self, root: Path, *, indexer: Indexer, taken: BuildSources
    ) -> bytes:
        if not taken.dependencies:
            return DEPENDENCIES.dump_json(FrozenList())
        prepared = catching(OSError, SubprocessError)(
            indexer.dependency_environment
        )(root)
        if isinstance(prepared, Err):
            return DEPENDENCIES.dump_json(FrozenList())
        return DEPENDENCIES.dump_json(
            FrozenList(
                _wire_dependency(indexed)
                for dependency in taken.dependencies
                if (
                    indexed := self.cache.build(
                        root,
                        dependency=dependency,
                        indexer=indexer,
                        environment=prepared.value,
                    )
                )
                is not None
            )
        )

    def _kept(
        self,
        recorded: IndexMeta,
        *,
        job: _Job,
    ) -> IndexMeta:
        self.paths.failed_path.unlink(missing_ok=True)
        if (
            recorded.commit == job.taken.commit
            and read_optional(self.paths.dependencies_path) == job.mounted
        ):
            return recorded
        _ = self.paths.dependencies_path.write_bytes(job.mounted)
        return self.write_meta(replace(recorded, commit=job.taken.commit))

    def _built(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        indexer: Indexer,
        taken: BuildSources,
    ) -> Build:
        inputs = taken.sources | taken.settings
        if read_all(root, inputs) != inputs:
            return self._failure(
                FailedBuild(commit=taken.commit, commands=plan.commands)
            )
        mounted = self._mounted(root, indexer=indexer, taken=taken)
        job = _Job(
            root=root,
            plan=plan,
            taken=taken,
            indexer=indexer,
            mounted=mounted,
            context=index_context(
                plan,
                taken=taken,
                location=str(root),
                version=VERSION,
                mounted=mounted,
            ),
        )
        recorded = self.built()
        if recorded is None or not job.compatible(recorded):
            return self._indexed(job, recorded=None)
        if unchanged(recorded, commands=plan.commands, sources=taken.sources):
            return self._kept(recorded, job=job)
        return self._indexed(job, recorded=recorded)

    def _indexed(
        self,
        job: _Job,
        *,
        recorded: IndexMeta | None,
    ) -> Build:
        with _staging(self.path) as work:
            staging = work / STAGING
            updated = (
                job.incremental(recorded, path=self.path, staging=staging)
                if recorded is not None
                else None
            )
            meta = updated or job.complete(staging)
            if meta is None or isinstance(
                run(renamed(staging, to=self.path)), Err
            ):
                return self._failure(
                    FailedBuild(
                        commit=job.taken.commit, commands=job.plan.commands
                    )
                )
        _ = self.paths.dependencies_path.write_bytes(job.mounted)
        self.paths.failed_path.unlink(missing_ok=True)
        return self.write_meta(meta)


@catching(ValidationError)
def _validate_dependencies(data: bytes) -> FrozenList[WireDependencyIndex]:
    return DEPENDENCIES.validate_json(data)
