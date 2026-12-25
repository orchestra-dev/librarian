from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path, PurePosixPath
from shlex import quote, split
from subprocess import SubprocessError
from typing import Final, Protocol, TypedDict, final, override
lazy from collections.abc import Callable, Generator, Iterable

from pygit2 import Commit, Diff, GitError, init_repository
from pygit2.enums import ApplyLocation, ResetMode
from std import blocking
from std.codec import Json
from std.collections import FrozenList, FrozenOrderedDict, OrderedSequence
from std.effect import effect
from std.files import FileKind, file_kind, read, renamed, write
from std.record import record, stateful
from std.result import Err, Ok, catching, raised, value
from std.schema import camel, keyed

from librarian.core.dependencies import Dependency
from librarian.core.incremental import PYTHON_COMMANDS, script_project
from librarian.core.indexers import (
    NO_ENVIRONMENT,
    RUST_ANALYZER,
    RUST_ANALYZER_VERSION,
    RUST_ARGUMENTS,
    SCIP_PYTHON,
    SCIP_PYTHON_TAG,
    SCIP_TYPESCRIPT,
    TSCONFIG,
    UV_ENVIRONMENT,
    UV_RUN,
    JavaScript,
    Package,
    PythonEnvironment,
    PythonSearchPath,
    dependency_plan,
    indexer_pins,
    pyright_config,
    typescript_config,
)
from librarian.core.resync import IndexPolicy
from librarian.core.scip import IndexerPin
from librarian.shell.infrastructure.index.python import (
    OUTPUT,
    PythonControls,
    PythonProjection,
    PythonTools,
)
from librarian.shell.infrastructure.shared.files import (
    Removal,
    cache_home,
    ensure_directory,
    ensure_parents,
    remove_tree,
    resolved,
    scratch_directory,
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
from librarian.shell.version import VERSION
lazy from librarian.core.digests import Digest
lazy from librarian.core.indexers import (
    BuildSources,
    IndexPlan,
    InferredTsconfig,
)
lazy from librarian.core.keys import Version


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
CONFIG: Final = Json(PyrightFile, preserve_type=False)
TSCONFIG_FILE: Final = Json(TsconfigFile, preserve_type=False)
ENVIRONMENT: Final = Json(PythonEnvironment, preserve_type=False)
PACKAGES: Final = Json(Packages, preserve_type=False)
INDEX: Final = "index.scip"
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


class Indexer(Protocol):
    def index(
        self,
        root: Path,
        /,
        *,
        plan: IndexPlan,
        output: Path,
        prepared: PythonEnvironment | None,
    ) -> FrozenList[bytes]: ...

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
    patch = Path(__file__).parent.with_name(PATCHES) / SCIP_PYTHON_PATCH_FILE
    return raised(patch >> read(bytes) > run)


def _checked(commit: Commit) -> Commit:
    if str(commit.id) != SCIP_PYTHON_COMMIT:
        raise UpstreamError
    return commit


def _patched_source(source: Path) -> None:
    match _patch_source(source):
        case Err(error):
            raise UpstreamError from error
        case _:
            pass


@catching(GitError)
def _patch_source(source: Path) -> None:
    repository = init_repository(str(source))
    remote = repository.remotes.create(
        "origin", SCIP_PYTHON_UPSTREAM, f"+{SCIP_PYTHON_REF}:{SCIP_PYTHON_REF}"
    )
    _ = remote.fetch(depth=1)
    commit = _checked(repository.revparse_single(SCIP_PYTHON_REF).peel(Commit))
    repository.reset(commit.id, ResetMode.HARD)
    parse_diff = Diff.parse_diff(scip_python_patch())
    repository.apply(parse_diff, ApplyLocation.WORKDIR)


@effect
async def _bundled(built: Path, *, into: Path) -> Ok[None]:
    package = into / SCIP_PYTHON_PACKAGE
    _ = await blocking.call(partial(package.mkdir, parents=True))
    for part in SCIP_PYTHON_BUNDLE:
        _ = (built / part).rename(package / part)
    (package / "index.js").chmod(EXECUTABLE)
    entry = into / SCIP_PYTHON_ENTRY
    _ = await blocking.call(partial(entry.parent.mkdir, parents=True))
    entry.symlink_to(Path("..") / SCIP_PYTHON_PACKAGE.name / "index.js")
    return Ok(None)


def build_scip_python(_spec: IndexerPin, into: Path) -> None:
    source = into / SCIP_PYTHON_SOURCE
    downloads = into / NPM_DOWNLOADS
    _patched_source(source)
    for part in SCIP_PYTHON_WORKSPACES:
        _npm(split(NPM_CI), cwd=source / part, downloads=downloads)
    _npm(split(WEBPACK), cwd=source / SCIP_PYTHON_BUILT, downloads=downloads)
    value(_bundled(source / SCIP_PYTHON_BUILT, into=into) > run)
    remove_tree(source, mode=Removal.REQUIRED)
    remove_tree(downloads, mode=Removal.BEST_EFFORT)


BUILDS: Final = FrozenOrderedDict[IndexerPin, Install]((
    (SCIP_PYTHON, build_scip_python),
))


def pinned_install(spec: IndexerPin, into: Path) -> None:
    BUILDS.get(spec, npm_install)(spec, into)


@contextmanager
def staging_for(target: Path) -> Generator[Path]:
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
            with staging_for(target) as staging:
                self.install(spec, staging)
                _published(staging, target)
        return target / NPM_BIN / name


@final
@record
class Target:
    source: Path
    project: str
    version: str

    def format(
        self,
        command: str,
        *,
        workdir: Path,
        output: PurePosixPath,
    ) -> str:
        directory = str(resolved(workdir))
        path = str(output)
        return command.format(
            project=quote(self.project),
            version=quote(self.version),
            output=quote(path),
            workdir=quote(directory),
        )

    def python_arguments(
        self,
        command: str,
        *,
        workdir: Path,
    ) -> FrozenList[str]:
        projected = self.format(
            command.removeprefix(UV_RUN), workdir=workdir, output=OUTPUT / INDEX
        )
        _, *arguments = split(projected)
        return FrozenList(arguments)


@final
@stateful
class ProcessIndexer:
    installs: SharedInstalls
    workdir: Path
    version: Version
    environment: FrozenOrderedDict[str, str]
    start: Start = start_process
    search: str = ""
    policy: IndexPolicy = IndexPolicy.BUILD_IF_NEEDED
    projection: PythonProjection | None = None

    @override
    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, ProcessIndexer)
            and self.installs == other.installs
            and self.workdir == other.workdir
            and self.version == other.version
            and self.environment == other.environment
            and self.start == other.start
            and self.search == other.search
            and self.policy is other.policy
            and self.projection == other.projection
        )

    @override
    def __hash__(self) -> int:
        return hash((
            self.installs,
            self.workdir,
            self.version,
            self.environment,
            self.start,
            self.search,
            self.policy,
            self.projection,
        ))

    @classmethod
    def beside(
        cls,
        database: Path,
        *,
        installs: Path,
        venv: Path,
        search: str = "",
    ) -> ProcessIndexer:
        return cls(
            installs=SharedInstalls(path=installs),
            workdir=database.with_name("scip-python"),
            version=VERSION,
            environment=uv_environment(venv),
            search=search,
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
        items_split = FrozenList(split(command))
        arguments = self._resolved(items_split)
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
        configuration: PythonControls | None,
    ) -> Path:
        if FrozenList(split(command)) == RUST_ARGUMENTS:
            version = self._started(
                RUST_ANALYZER_VERSION, root=root, output=ProcessOutput.CAPTURE
            ).strip()
            if version != f"{RUST_ANALYZER.name} {RUST_ANALYZER.version}":
                raise RustAnalyzerVersionError(version)
        if command in PYTHON_COMMANDS and self.projection is not None:
            if configuration is None:
                raise OSError(self.workdir)
            with staging_for(part) as folder:
                destination = folder / "output" / INDEX
                process = self.projection.process(
                    target.python_arguments(command, workdir=self.workdir),
                    staging=folder,
                    configuration=configuration,
                )
                _ = self.start(process)
                raised(renamed(destination, to=part) > run)
            return part
        formatted = target.format(
            command, workdir=self.workdir, output=PurePosixPath(part)
        )
        _ = self._started(
            formatted,
            root=root,
            output=ProcessOutput.DIAGNOSTIC,
        )
        return part

    def scoped(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        taken: BuildSources,
        environment: PythonEnvironment,
    ) -> ProcessIndexer:
        if (
            self.policy is not IndexPolicy.LOCAL
            or not script_project(plan, taken=taken)
            or (venv := self.environment.get(UV_ENVIRONMENT)) is None
        ):
            return self
        tools = PythonTools(
            venv=Path(venv),
            program=self.installs.tool(SCIP_PYTHON),
            workdir=self.workdir,
            start=self.start,
            search=self.search,
        )
        match tools.projection(
            root, plan=plan, taken=taken, environment=environment
        ):
            case Ok(projection):
                return replace(self, projection=projection)
            case _:
                return self

    def projected_inputs(
        self,
        plan: IndexPlan,
        *,
        environment: PythonEnvironment,
    ) -> Digest | None:
        if self.projection is None:
            return None
        source = self.projection.runtime.root
        configuration = self._configure(
            plan, source=source, environment=environment
        )
        if configuration is None:
            raise OSError(self.workdir)
        target = Target(
            source=source, project=plan.project, version=self.version
        )
        command, *_ = plan.commands
        arguments = target.python_arguments(command, workdir=self.workdir)
        return self.projection.digest(arguments, configuration=configuration)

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
    ) -> PythonControls | None:
        if len(plan.commands) == 1 and indexer_pins(
            plan.commands
        ) == FrozenList((SCIP_TYPESCRIPT,)):
            return None
        checkout = resolved(source)
        config = pyright_config(
            PurePosixPath(checkout),
            search_paths=environment.paths,
            roots=plan.python_roots,
            files=plan.python_files,
        )
        configuration = PythonControls(
            config=raised(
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
            ).encode(),
            packages=raised(PACKAGES.render(environment.packages)).encode(),
        )
        if self.projection is None:
            ensure_directory(self.workdir)
            raised(configuration.place(self.workdir, checkout=checkout) > run)
        return configuration

    def _tsconfig(self, inferred: InferredTsconfig, *, root: Path) -> None:
        ensure_directory(self.workdir)
        pure_posix_path = PurePosixPath(resolved(root))
        config = typescript_config(pure_posix_path, inferred=inferred)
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
    ) -> FrozenList[bytes]:
        environment = prepared or self.prepare(root, plan=plan)
        configuration = self._configure(
            plan, source=target.source, environment=environment
        )
        if plan.tsconfig is not None:
            self._tsconfig(plan.tsconfig, root=root)
        parts = FrozenList(
            self._run(
                command,
                root=root,
                target=target,
                part=output.with_name(f"{output.name}.part{number}"),
                configuration=configuration,
            )
            for number, command in enumerate(plan.commands)
        )
        outputs = FrozenList(part.read_bytes() for part in parts)
        for part in parts:
            part.unlink()
        return outputs

    def index(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        output: Path,
        prepared: PythonEnvironment | None = None,
    ) -> FrozenList[bytes]:
        return self.index_target(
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
        parts = replace(self, workdir=output.parent).index_target(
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
        raised(b"".join(parts) >> write(bytes) >> output > run)


def indexer_cache(environment: EnvironmentVariables) -> Path:
    return cache_home(environment) / INDEXER_CACHE
