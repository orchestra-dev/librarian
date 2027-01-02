from functools import partial
from pathlib import Path, PurePosixPath
from shlex import quote, split
from subprocess import CalledProcessError, SubprocessError
from typing import Final, Never, Protocol, TypedDict, final, override
lazy from collections.abc import Callable, Iterable

from pygit2 import Commit, Diff, GitError, init_repository
from pygit2.enums import ApplyLocation, ResetMode
from std import blocking, effect
from std.codec import Json, Tags
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)
from std.effect import Steps, collected, do
from std.files import (
    File,
    FileKind,
    ensured_directory,
    file_kind,
    read,
    renamed,
    resolved_path,
    unlinked,
)
from std.record import amend, record, stateful, to
from std.result import Err, FailureError, Ok, catching, raised
from std.schema import camel, keyed
lazy from std.effect import Effect
lazy from std.schema import Malformed

from librarian.core.dependencies import Dependency
from librarian.core.indexers import (
    CHECKOUT_LINK,
    ENVIRONMENT_FILE,
    NO_ENVIRONMENT,
    PYRIGHT_CONFIG,
    RUST_ANALYZER,
    RUST_ANALYZER_VERSION,
    RUST_ARGUMENTS,
    RUST_COMPONENTS,
    RUST_INSTALL,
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
    rust_installed,
    typescript_config,
)
from librarian.core.resync import IndexPolicy
from librarian.core.scip import IndexerPin
from librarian.shell.index_progress import (
    PreparationReleased,
    check_request,
    queued,
    release_preparation,
    reporting,
)
from librarian.shell.infrastructure.index.python import PythonTools
from librarian.shell.infrastructure.index.runtime import (
    OUTPUT,
    Controls,
    ProjectedIndex,
    claim_inputs,
    project_inputs,
)
from librarian.shell.infrastructure.index.typescript import TypescriptTools
from librarian.shell.infrastructure.shared.files import (
    Removal,
    Waiting,
    cache_home,
    directories_below,
    in_turn,
    removed_tree,
    scratch,
)
from librarian.shell.infrastructure.shared.processes import (
    Inherit,
    Process,
    ProcessOutput,
    Start,
    Stopped,
    start_process,
)
from librarian.shell.installations import uv_environment
from librarian.shell.process_environment import EnvironmentVariables
from librarian.shell.version import VERSION
lazy from librarian.core.digests import Digest
lazy from librarian.core.indexers import (
    BuildSources,
    IndexPlan,
    InferredTsconfig,
)
lazy from librarian.core.keys import Version
lazy from librarian.shell.file_reads import DirectoryReads
lazy from librarian.shell.infrastructure.index.runtime import NodeRuntime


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
CONFIG: Final = Json(PyrightFile, tags=Tags.OMITTED)
TSCONFIG_FILE: Final = Json(TsconfigFile, tags=Tags.OMITTED)
ENVIRONMENT: Final = Json(PythonEnvironment, tags=Tags.OMITTED)
PACKAGES: Final = Json(Packages, tags=Tags.OMITTED)
INDEX: Final = "index.scip"
INDEXER_CACHE: Final = "librarian/indexers"
NPM_CACHE: Final = "npm_config_cache"
SHARED_PINS: Final = FrozenOrderedDict.of_pairs(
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
SCIP_PYTHON_WORKSPACES: Final = FrozenList(
    ".", "packages/pyright-internal", "packages/pyright-scip"
)
NPM_CI: Final = "npm ci --ignore-scripts --no-audit --no-fund --loglevel=error"
WEBPACK: Final = "npx --no-install webpack --mode production"
SCIP_PYTHON_BUILT: Final = PurePosixPath("packages/pyright-scip")
SCIP_PYTHON_BUNDLE: Final = FrozenList("index.js", "dist")
SCIP_PYTHON_PACKAGE: Final = PurePosixPath("node_modules/scip-python")
SCIP_PYTHON_ENTRY: Final = NPM_BIN / "scip-python"
EXECUTABLE: Final = 0o755


type Uncompiled = Stopped | FailureError | Malformed


class Indexer(Protocol):
    def index(
        self,
        root: Path,
        /,
        *,
        plan: IndexPlan,
        output: Path,
        prepared: PythonEnvironment,
    ) -> Effect[FrozenList[bytes], Uncompiled]: ...

    def prepare(
        self,
        root: Path,
        /,
        *,
        plan: IndexPlan,
    ) -> Effect[PythonEnvironment, Uncompiled]: ...

    def index_dependency(
        self,
        root: Path,
        /,
        *,
        dependency: Dependency,
        source: Path,
        environment: PythonEnvironment,
        output: Path,
    ) -> Effect[None, Uncompiled]: ...


type Install = Callable[[IndexerPin, Path], Effect[None, Stopped]]


@final
class ChangedProjectError(OSError):
    def __init__(self, root: Path) -> None:
        super().__init__(f"project inputs changed before compilation in {root}")


@final
class RustAnalyzerVersionError(SubprocessError):
    def __init__(self, version: str) -> None:
        super().__init__(f"unexpected rust-analyzer version: {version}")


@final
class IndexerError(SubprocessError):
    def __init__(
        self,
        pin: IndexerPin,
        *,
        problem: Uncompiled,
    ) -> None:
        super().__init__(f"indexing failed for {pin}")
        self.pin: Final = pin
        self.problem: Final = problem


def _npm(
    arguments: Iterable[str],
    *,
    cwd: Path,
    downloads: Path,
) -> Effect[str, Stopped]:
    return start_process(
        Process(
            arguments=FrozenList.of(arguments),
            cwd=cwd,
            environment=FrozenOrderedDict((NPM_CACHE, str(downloads))),
            output=ProcessOutput.DIAGNOSTIC,
        )
    )


@do
def npm_install(spec: IndexerPin, into: Path) -> Steps[None, Stopped]:
    downloads = into / NPM_DOWNLOADS
    yield from _npm(
        (*split(NPM_INSTALL), str(into), str(spec)),
        cwd=into,
        downloads=downloads,
    )
    yield from removed_tree(downloads, mode=Removal.BEST_EFFORT)


@final
class UpstreamError(OSError):
    @override
    def __str__(self) -> str:
        return (
            f"librarian: cannot build scip-python {SCIP_PYTHON_TAG} as commit"
            f" {SCIP_PYTHON_COMMIT} of {SCIP_PYTHON_UPSTREAM} with its patch"
        )


def scip_python_patch() -> Effect[bytes, OSError]:
    patch = Path(__file__).parent.with_name(PATCHES) / SCIP_PYTHON_PATCH_FILE
    return patch >> read


def _checked(commit: Commit) -> Commit:
    if str(commit.id) != SCIP_PYTHON_COMMIT:
        raise UpstreamError
    return commit


def _patched_source(source: Path, *, patch: bytes) -> None:
    match _patch_source(source, patch=patch):
        case Err(error):
            raise UpstreamError from error
        case _:
            pass


@catching(GitError)
def _patch_source(source: Path, *, patch: bytes) -> None:
    repository = init_repository(str(source))
    remote = repository.remotes.create(
        "origin", SCIP_PYTHON_UPSTREAM, f"+{SCIP_PYTHON_REF}:{SCIP_PYTHON_REF}"
    )
    _ = remote.fetch(depth=1)
    commit = _checked(repository.revparse_single(SCIP_PYTHON_REF).peel(Commit))
    repository.reset(commit.id, ResetMode.HARD)
    repository.apply(Diff.parse_diff(patch), ApplyLocation.WORKDIR)


@effect.effect
async def _bundled(built: Path, *, into: Path) -> Ok[None]:
    package = into / SCIP_PYTHON_PACKAGE
    raised(await (package >> ensured_directory))
    for part in SCIP_PYTHON_BUNDLE:
        _ = (built / part).rename(package / part)
    (package / "index.js").chmod(EXECUTABLE)
    entry = into / SCIP_PYTHON_ENTRY
    raised(await (entry.parent >> ensured_directory))
    entry.symlink_to(Path("..") / SCIP_PYTHON_PACKAGE.name / "index.js")
    return Ok(None)


@effect.catching(OSError)
@do
def build_scip_python(_spec: IndexerPin, into: Path) -> Steps[None, Stopped]:
    source = into / SCIP_PYTHON_SOURCE
    downloads = into / NPM_DOWNLOADS
    patch = yield from scip_python_patch()
    yield from (source >> blocking.step(_patched_source)(patch=patch))
    for part in SCIP_PYTHON_WORKSPACES:
        yield from _npm(split(NPM_CI), cwd=source / part, downloads=downloads)
    built = source / SCIP_PYTHON_BUILT
    yield from _npm(split(WEBPACK), cwd=built, downloads=downloads)
    yield from _bundled(built, into=into)
    yield from removed_tree(source, mode=Removal.REQUIRED)
    yield from removed_tree(downloads, mode=Removal.BEST_EFFORT)


BUILDS: Final = FrozenOrderedDict[IndexerPin, Install]((
    SCIP_PYTHON,
    build_scip_python,
))


def pinned_install(spec: IndexerPin, into: Path) -> Effect[None, Stopped]:
    return BUILDS.get(spec, npm_install)(spec, into)


@do
def _installed(target: Path) -> Steps[bool, Never]:
    kind = yield from (target >> file_kind).merged()
    return kind is FileKind.DIRECTORY


@do
def _published(staging: Path, *, target: Path) -> Steps[None, OSError]:
    match (yield from renamed(staging, to=target).merged()):
        case OSError() as error:
            if not (yield from _installed(target)):
                yield from Err(error)
        case _:
            pass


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

    @do
    def _filled(
        self,
        staging: Path,
        *,
        spec: IndexerPin,
        target: Path,
    ) -> Steps[None, Stopped]:
        yield from self.install(spec, staging)
        yield from _published(staging, target=target)

    @do
    def tool(self, spec: IndexerPin) -> Steps[Path, Stopped]:
        name = PurePosixPath(spec.name).name
        target = self.directory(spec)
        if not (yield from _installed(target)):
            yield from (target.parent >> ensured_directory)
            yield from scratch(
                partial(self._filled, spec=spec, target=target),
                prefix=f".{target.name}-",
                inside=target.parent,
            )
        return target / NPM_BIN / name


@record
class Target:
    source: Path
    project: str
    version: str

    @do
    def install_controls(
        self,
        controls: OrderedSequence[tuple[str, Controls]],
        *,
        workdir: Path,
        projection: ProjectedIndex | None,
    ) -> Steps[None, OSError]:
        installed = FrozenOrderedSet.of(
            configuration
            for command, configuration in controls
            if configuration.files
            and (projection is None or command not in projection.commands)
        )
        if not installed:
            return
        yield from directories_below(workdir.parent, workdir)
        for configuration in installed:
            yield from configuration.place(workdir, checkout=self.source)

    def format(
        self,
        command: str,
        *,
        workdir: Path,
        output: PurePosixPath,
    ) -> str:
        directory, path = str(workdir), str(output)
        return command.format(
            project=quote(self.project),
            version=quote(self.version),
            output=quote(path),
            workdir=quote(directory),
        )

    def arguments(
        self,
        command: str,
        *,
        workdir: Path,
    ) -> FrozenList[str]:
        projected = self.format(
            command.removeprefix(UV_RUN), workdir=workdir, output=OUTPUT / INDEX
        )
        match split(projected):
            case ["npx", "--yes", _, *arguments] | [_, *arguments]:
                return FrozenList.of(arguments)
            case _:
                raise ValueError(command)


def _python_controls(
    plan: IndexPlan,
    *,
    checkout: Path,
    environment: PythonEnvironment,
) -> Controls:
    config = pyright_config(
        PurePosixPath(checkout),
        search_paths=environment.paths,
        roots=plan.python_roots,
        files=plan.python_files,
    )
    config_bytes = raised(
        CONFIG.render(
            PyrightFile(
                python_version=config.python_version,
                include=config.include,
                exclude=FrozenList("**/__pycache__", "**/node_modules")
                if plan.python_files
                else FrozenList(),
                extra_paths=config.extra_paths,
            )
        )
    ).encode()
    packages = raised(PACKAGES.render(environment.packages)).encode()
    return Controls(
        files=FrozenOrderedDict(
            (PurePosixPath(PYRIGHT_CONFIG), config_bytes),
            (PurePosixPath(ENVIRONMENT_FILE), packages),
        ),
        link=PurePosixPath(CHECKOUT_LINK),
    )


def _typescript_controls(
    inferred: InferredTsconfig,
    *,
    checkout: Path,
) -> Controls:
    config = typescript_config(PurePosixPath(checkout), inferred=inferred)
    rendered = raised(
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
    return Controls(
        files=FrozenOrderedDict((PurePosixPath(TSCONFIG), rendered))
    )


NO_CONTROLS: Final = Controls(files=FrozenOrderedDict())


def _controls(
    plan: IndexPlan,
    *,
    checkout: Path,
    environment: PythonEnvironment,
) -> OrderedSequence[tuple[str, Controls]]:
    scripts = FrozenOrderedSet.of(
        command
        for command in plan.commands
        if indexer_pins((command,)) == FrozenList(SCIP_TYPESCRIPT)
    )
    python = (
        _python_controls(plan, checkout=checkout, environment=environment)
        if any(command not in scripts for command in plan.commands)
        else NO_CONTROLS
    )
    typescript = (
        _typescript_controls(plan.tsconfig, checkout=checkout)
        if plan.tsconfig is not None
        else NO_CONTROLS
    )
    return FrozenList.of(
        (command, typescript if command in scripts else python)
        for command in plan.commands
    )


@do
def _retained(
    command: str,
    *,
    projection: ProjectedIndex | None,
    root: Path,
) -> Steps[bytes | None, ChangedProjectError]:
    if projection is None:
        return None
    if command in projection.commands:
        part = projection.retained.get(command)
        if part is not None:
            [pin] = indexer_pins((command,))
            yield from reporting(f"Reusing verified {pin.name} output")
        return part
    intact = yield from (root >> blocking.step(projection.inputs.intact))
    if not intact:
        yield from Err(ChangedProjectError(root))
    return None


@do
def _identified(
    command: str,
    *,
    compiling: Effect[Path, Uncompiled],
) -> Steps[Path, Uncompiled]:
    match (yield from compiling.merged()):
        case Path() as part:
            return part
        case error:
            pass
    match indexer_pins((command,)):
        case [pin, *_]:
            failed = yield from Err(IndexerError(pin, problem=error))
        case _:
            failed = yield from Err(error)
    return failed


@do
def _analyzing[T, E](work: Effect[T, E]) -> Steps[T, E]:
    release_preparation(PreparationReleased(reason="analyzer-admitted"))
    done = yield from work
    return done


def _admitted[T, E](
    command: str,
    *,
    work: Effect[T, E],
    claim_lock: Path | None,
    resumed: Callable[[], None] | None,
) -> Effect[T, E | OSError]:
    pins = indexer_pins((command,))
    if claim_lock is None or pins != (RUST_ANALYZER,):
        return work
    message = "Waiting for rust-analyzer in another worktree of this repository"
    notices = Waiting(
        blocked=partial(queued, message), check=check_request, resumed=resumed
    )
    return in_turn(claim_lock, _analyzing(work), notices=notices)


@do
def _compiled_apart(
    staging: Path,
    *,
    processes: Callable[[Path], Effect[FrozenList[Process], OSError]],
    start: Start,
    part: Path,
) -> Steps[None, Stopped]:
    for process in (yield from processes(staging)):
        yield from start(process)
    yield from renamed(staging / "output" / INDEX, to=part)


@stateful
class ProcessIndexer:
    installs: SharedInstalls
    workdir: Path
    version: Version
    environment: FrozenOrderedDict[str, str]
    start: Start = start_process
    search: str = ""
    policy: IndexPolicy = IndexPolicy.BUILD_IF_NEEDED
    projection: ProjectedIndex | None = None
    directories: DirectoryReads | None = None
    claim_lock: Path | None = None
    resumed: Callable[[], None] | None = None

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
            and self.claim_lock == other.claim_lock
            and self.resumed == other.resumed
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
            self.claim_lock,
            self.resumed,
        ))

    @classmethod
    def beside(
        cls,
        database: Path,
        *,
        installs: Path,
        venv: Path,
        search: str = "",
        claim_lock: Path | None = None,
    ) -> ProcessIndexer:
        return cls(
            installs=SharedInstalls(path=installs),
            workdir=database.with_name("scip-python"),
            version=VERSION,
            environment=uv_environment(venv),
            search=search,
            claim_lock=claim_lock,
        )

    @do
    def _resolved(
        self,
        arguments: OrderedSequence[str],
    ) -> Steps[FrozenList[str], Stopped]:
        match arguments:
            case ["npx", "--yes", spec, *rest] | [spec, *rest] if (
                pin := SHARED_PINS.get(spec)
            ) is not None:
                tool = yield from self.installs.tool(pin)
                return FrozenList(str(tool), *rest)
            case [first, *rest]:
                others = yield from self._resolved(FrozenList.of(rest))
                return FrozenList(first, *others)
            case _:
                return FrozenList()

    @do
    def _started(
        self,
        command: str,
        *,
        root: Path,
        output: ProcessOutput,
    ) -> Steps[str, Stopped]:
        words = FrozenList.of(split(command))
        arguments = yield from self._resolved(words)
        program, *_ = arguments
        text = yield from self.start(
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
        return text

    @effect.catching(OSError, SubprocessError, FailureError)
    @do
    def _run(
        self,
        command: str,
        *,
        root: Path,
        target: Target,
        part: Path,
        configuration: Controls,
    ) -> Steps[Path, Uncompiled]:
        if pins := indexer_pins((command,)):
            [pin] = pins
            yield from reporting(f"Running {pin.name}")
        if FrozenList.of(split(command)) == RUST_ARGUMENTS:
            found = yield from self._started(
                RUST_ANALYZER_VERSION, root=root, output=ProcessOutput.CAPTURE
            )
            version = found.strip()
            if version != f"{RUST_ANALYZER.name} {RUST_ANALYZER.version}":
                yield from Err(RustAnalyzerVersionError(version))
        workdir = yield from (self.workdir >> resolved_path)
        if (
            self.projection is not None
            and (view := self.projection.commands.get(command)) is not None
        ):
            processes = partial(
                view.processes,
                arguments=target.arguments(command, workdir=workdir),
                configuration=configuration,
            )
            yield from scratch(
                partial(
                    _compiled_apart,
                    processes=processes,
                    start=self.start,
                    part=part,
                ),
                prefix=f".{part.name}-",
                inside=part.parent,
            )
            return part
        formatted = target.format(
            command, workdir=workdir, output=PurePosixPath(part)
        )
        yield from self._started(
            formatted, root=root, output=ProcessOutput.DIAGNOSTIC
        )
        return part

    @do
    def scoped(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        taken: BuildSources,
        environment: PythonEnvironment,
    ) -> Steps[ProcessIndexer, Stopped]:
        fresh = amend(self, to(ProcessIndexer, projection=None))
        if (venv := self.environment.get(UV_ENVIRONMENT)) is None:
            return fresh
        match self.policy:
            case IndexPolicy.LOCAL:
                reading = blocking.step(project_inputs)
            case IndexPolicy.CLAIM:
                reading = blocking.step(claim_inputs)
            case _:
                return fresh
        inputs = yield from (root >> reading(taken=taken, plan=plan))
        if inputs is None:
            return fresh
        scripts = amend(
            plan, to(IndexPlan, commands=FrozenList.of(inputs.selection))
        )
        available = yield from self._runtimes(
            root, venv=Path(venv), plan=scripts, environment=environment
        )
        projecting = blocking.step(ProjectedIndex.prepare)
        projection = yield from (
            inputs >> projecting(runtimes=available, reads=self.directories)
        )
        if self.policy is IndexPolicy.CLAIM and (
            projection is None
            or projection.commands.keys() != inputs.selection.keys()
        ):
            return fresh
        return amend(fresh, to(ProcessIndexer, projection=projection))

    @do
    def _runtimes(
        self,
        root: Path,
        *,
        venv: Path,
        plan: IndexPlan,
        environment: PythonEnvironment,
    ) -> Steps[FrozenList[tuple[str, NodeRuntime]], Stopped]:
        python, *others = plan.commands
        program = yield from self.installs.tool(SCIP_PYTHON)
        tools = PythonTools(
            venv=venv,
            program=program,
            workdir=self.workdir,
            start=self.start,
            search=self.search,
        )
        first = yield from (
            tools.runtime(root, environment=environment) | Ok(None)
        )
        if plan.tsconfig is None or not others:
            found = FrozenList((python, first))
        else:
            [scripts] = others
            launcher = yield from self.installs.tool(SCIP_TYPESCRIPT)
            typescript = TypescriptTools(
                program=launcher,
                workdir=self.workdir,
                start=self.start,
                search=self.search,
            )
            second = yield from (
                typescript.runtime(root, reads=self.directories) | Ok(None)
            )
            found = FrozenList((python, first), (scripts, second))
        return FrozenList.of(
            (command, view) for command, view in found if view is not None
        )

    @do
    def projected_inputs(
        self,
        plan: IndexPlan,
        *,
        environment: PythonEnvironment,
    ) -> Steps[FrozenOrderedDict[str, Digest], OSError]:
        if self.projection is None:
            return FrozenOrderedDict()
        source, workdir = yield from collected(
            path >> resolved_path
            for path in (self.projection.root, self.workdir)
        )
        target = Target(
            source=source, project=plan.project, version=self.version
        )
        controls = _controls(plan, checkout=source, environment=environment)
        views = self.projection.commands
        invocations = FrozenOrderedDict.of_pairs(
            (
                command,
                (
                    view,
                    view.digest(
                        target.arguments(command, workdir=workdir),
                        configuration=configuration,
                    ),
                ),
            )
            for command, configuration in controls
            if (view := views.get(command)) is not None
        )
        claimed = self.policy is IndexPolicy.CLAIM
        return FrozenOrderedDict.of_pairs(
            (command, view.complete_digest(digest) if claimed else digest)
            for command, (view, digest) in invocations.items()
        )

    @do
    def _rust_installed(self, root: Path) -> Steps[bool, Stopped]:
        settings = FrozenOrderedDict(("RUSTUP_AUTO_INSTALL", "0"))
        probe = Process(
            arguments=RUST_COMPONENTS,
            cwd=root,
            environment=self.environment | settings,
            output=ProcessOutput.CAPTURE,
        )
        match (yield from self.start(probe).merged()):
            case str() as inventory:
                return rust_installed(inventory)
            case CalledProcessError(returncode=status) if status >= 0:
                return False
            case UnicodeError():
                return False
            case failure:
                failed = yield from Err(failure)
                return failed

    @do
    def prepare(
        self,
        root: Path,
        /,
        *,
        plan: IndexPlan,
    ) -> Steps[PythonEnvironment, Uncompiled]:
        for command in plan.setup:
            if command == RUST_INSTALL and (
                yield from self._rust_installed(root)
            ):
                continue
            yield from self._started(
                command, root=root, output=ProcessOutput.DIAGNOSTIC
            )
        if plan.environment is None:
            return NO_ENVIRONMENT
        text = yield from self._started(
            plan.environment, root=root, output=ProcessOutput.CAPTURE
        )
        found = yield from ENVIRONMENT.parse(text)
        return found

    @do
    def _part(
        self,
        command: str,
        *,
        root: Path,
        target: Target,
        part: Path,
        configuration: Controls,
    ) -> Steps[bytes, Uncompiled]:
        claimed = self.policy is IndexPolicy.CLAIM
        kept = yield from _retained(
            command, projection=self.projection if claimed else None, root=root
        )
        if kept is not None:
            return kept
        compiling = self._run(
            command,
            root=root,
            target=target,
            part=part,
            configuration=configuration,
        )
        written = yield from _admitted(
            command,
            work=_identified(command, compiling=compiling),
            claim_lock=self.claim_lock if claimed else None,
            resumed=self.resumed,
        )
        data = yield from (written >> read)
        yield from (written >> unlinked)
        return data

    @do
    def index_target(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        target: Target,
        output: Path,
        prepared: PythonEnvironment,
    ) -> Steps[FrozenList[bytes], Uncompiled]:
        checkout = yield from (target.source >> resolved_path)
        controls = _controls(plan, checkout=checkout, environment=prepared)
        yield from amend(target, to(Target, source=checkout)).install_controls(
            controls, workdir=self.workdir, projection=self.projection
        )
        parts = yield from collected(
            (
                self._part(
                    command,
                    root=root,
                    target=target,
                    part=output.with_name(f"{output.name}.part{number}"),
                    configuration=configuration,
                )
                for number, (command, configuration) in enumerate(controls)
            ),
            at_once=1,
        )
        return parts

    def index(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        output: Path,
        prepared: PythonEnvironment,
    ) -> Effect[FrozenList[bytes], Uncompiled]:
        return self.index_target(
            root,
            plan=plan,
            prepared=prepared,
            target=Target(
                source=root, project=plan.project, version=self.version
            ),
            output=output,
        )

    @do
    def index_dependency(
        self,
        root: Path,
        *,
        dependency: Dependency,
        source: Path,
        environment: PythonEnvironment,
        output: Path,
    ) -> Steps[None, Uncompiled]:
        apart = amend(
            self, to(ProcessIndexer, workdir=output.parent, projection=None)
        )
        parts = yield from apart.index_target(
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
        yield from (b"".join(parts) >> File(output))


def indexer_cache(environment: EnvironmentVariables) -> Path:
    return cache_home(environment) / INDEXER_CACHE
