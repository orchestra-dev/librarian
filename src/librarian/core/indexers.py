from enum import Enum, auto
from hashlib import sha256
from itertools import product
from pathlib import PurePosixPath
from shlex import split
from typing import Final, NewType, final
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedSequence

from librarian.core.collection import PYTEST_CONFIGS
from librarian.core.scip import IndexerPin
from librarian.core.tree import RepoPath
lazy from librarian.core.dependencies import Dependency
lazy from librarian.core.lockfiles import DistributionFile
lazy from librarian.core.scip import IndexInfo, IndexMeta


@final
@record
class Detect:
    pass


@final
@record
class Disabled:
    pass


@final
@record
class Commands:
    steps: FrozenList[str]


type Indexing = Detect | Disabled | Commands


PYTHON_SOURCES: Final = FrozenOrderedSet[str]((".py", ".pyi"))
TSCONFIG: Final = "tsconfig.json"
UV_LOCK: Final = "uv.lock"
PYPROJECT: Final = "pyproject.toml"
ENVIRONMENT_INPUTS: Final = FrozenOrderedSet((
    UV_LOCK,
    PYPROJECT,
    "uv.toml",
    ".python-version",
))
PYTHON_RESOLUTION: Final = FrozenOrderedSet[str]((
    "uv.toml",
    "pyrightconfig.json",
    "py.typed",
))
SCRIPT_RESOLUTION: Final = FrozenOrderedSet[str]((
    "tsconfig*.json",
    "jsconfig*.json",
    "package.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
))
CARGO_RESOLUTION: Final = FrozenOrderedSet[str]((
    "Cargo.lock",
    "Cargo.toml",
    "rust-toolchain",
    "rust-toolchain.toml",
    ".cargo/config",
    ".cargo/config.toml",
))
TSCONFIG_PROJECT: Final = f" {{workdir}}/{TSCONFIG}"
TYPESCRIPT_SUFFIXES: Final = FrozenOrderedSet((".ts", ".tsx"))
TYPE_ROOTS: Final = "node_modules/@types"
EVERY_FILE: Final = "**/*"
UV_RUN: Final = "uv run --frozen --all-packages "
SCIP_PYTHON_TAG: Final = "v0.6.8"
SCIP_PYTHON_PATCH: Final = (
    "eb81492990f8dd60132dbeecd974244dda300265be5073e7ae5f7d005c1dcadf"
)
SCIP_PYTHON: Final = IndexerPin(
    name="scip-python", version=f"{SCIP_PYTHON_TAG}-{SCIP_PYTHON_PATCH}"
)
UV_SYNC: Final = "uv sync --frozen --all-packages --all-groups --quiet"
UV_ENVIRONMENT: Final = "UV_PROJECT_ENVIRONMENT"
UNNAMED: Final = "project"
SCIP_TYPESCRIPT: Final = IndexerPin(
    name="@sourcegraph/scip-typescript", version="0.6.2"
)
DEPENDENCY_INDEX_FORMAT: Final = "librarian dependency index 6"
RUST_TOOLCHAIN: Final = "1.100.0"
RUST_ANALYZER: Final = IndexerPin(
    name="rust-analyzer", version=f"{RUST_TOOLCHAIN} (0ef1bc3 2026-11-09)"
)
RUST_INSTALL: Final = (
    f"rustup toolchain install {RUST_TOOLCHAIN} --profile minimal"
    f" --component {RUST_ANALYZER.name} --component rust-src --no-self-update"
)
RUST_COMPONENTS: Final = FrozenList((
    "rustup",
    "component",
    "list",
    "--toolchain",
    RUST_TOOLCHAIN,
    "--installed",
    "--quiet",
))
RUST_ANALYZER_VERSION: Final = (
    f"rustup run {RUST_TOOLCHAIN} rust-analyzer --version"
)
RUST_SCIP: Final = (
    f"rustup run {RUST_TOOLCHAIN} rust-analyzer scip . --output {{output}}"
)
RUST_ARGUMENTS: Final = FrozenList(split(RUST_SCIP))
CHECKOUT_LINK: Final = "checkout"
PYRIGHT_CONFIG: Final = "pyrightconfig.json"
TYPED_PYTHON: Final = "3.12"
SITE_PACKAGES: Final = "site-packages"
ENVIRONMENT_FILE: Final = "environment.json"
ENVIRONMENT_FLAG: Final = f" --environment {{workdir}}/{ENVIRONMENT_FILE}"
PYTHON_ENVIRONMENT: Final = (
    "python -I -c 'import json, sys, importlib.metadata as m; "
    'print(json.dumps({"paths": sys.path, "packages": [{"name": d.name, '
    '"version": d.version, "files": [str(f) for f in d.files or ()]} '
    "for d in m.distributions()]}))'"
)
MANIFEST_LEVELS: Final = 2

PythonSourcePath = NewType("PythonSourcePath", str)
PythonSearchPath = NewType("PythonSearchPath", str)


class IndexTrigger(Enum):
    AUTOMATIC = auto()
    RETRY_FAILED = auto()


class TsconfigPresence(Enum):
    PRESENT = auto()
    ABSENT = auto()


class UvLockPresence(Enum):
    PRESENT = auto()
    ABSENT = auto()


class JavaScript(Enum):
    ALLOWED = auto()
    DISALLOWED = auto()


class TsconfigSupport(Enum):
    INFER = auto()
    UNUSED = auto()


class IndexerRuntime(Enum):
    UV = auto()
    SYSTEM = auto()


@final
@record
class Indexer:
    language: str
    pin: IndexerPin
    setup: FrozenList[str]
    command: str
    suffixes: FrozenOrderedSet[str]
    names: FrozenOrderedSet[str]
    tsconfig_support: TsconfigSupport
    runtime: IndexerRuntime
    resolution: FrozenOrderedSet[str]

    def manifest(self, path: PurePosixPath) -> bool:
        return path.name in self.names and len(path.parts) <= MANIFEST_LEVELS

    def matches(self, file_name: str) -> bool:
        pure = PurePosixPath(file_name)
        return pure.suffix in self.suffixes or self.manifest(pure)

    def starts_on(self, file_name: str) -> bool:
        if self.names:
            return self.manifest(PurePosixPath(file_name))
        return self.matches(file_name)

    def resolves(self, path: PurePosixPath) -> bool:
        return any(path.match(setting) for setting in self.resolution)


@final
@record
class InferredTsconfig:
    allow_js: JavaScript


@final
@record
class IndexPlan:
    project: str
    setup: FrozenList[str]
    commands: FrozenList[str]
    environment: str | None
    tsconfig: InferredTsconfig | None
    python_files: FrozenList[PythonSourcePath] = FrozenList()
    python_roots: FrozenList[RepoPath] = FrozenList()


@final
@record
class CompilerOptions:
    allow_js: JavaScript
    type_roots: FrozenList[str]


@final
@record
class TypescriptConfig:
    compiler_options: CompilerOptions
    include: FrozenList[str]


@final
@record
class PyrightConfig:
    python_version: str
    include: FrozenList[str]
    extra_paths: FrozenList[PythonSearchPath]


PYTHON_INDEXER: Final = Indexer(
    language="python",
    pin=SCIP_PYTHON,
    setup=FrozenList(),
    command=f"{SCIP_PYTHON} index --cwd {{workdir}} --target-only {{workdir}}/{CHECKOUT_LINK} --project-name {{project}} --project-version {{version}} --output {{output}} --quiet",
    suffixes=PYTHON_SOURCES,
    names=FrozenOrderedSet(),
    tsconfig_support=TsconfigSupport.UNUSED,
    runtime=IndexerRuntime.UV,
    resolution=PYTHON_RESOLUTION,
)
INDEXERS: Final = FrozenList((
    PYTHON_INDEXER,
    Indexer(
        language="typescript",
        pin=SCIP_TYPESCRIPT,
        setup=FrozenList(),
        command=f"npx --yes {SCIP_TYPESCRIPT} index --output {{output}}",
        suffixes=FrozenOrderedSet((
            ".ts",
            ".tsx",
            ".mts",
            ".cts",
            ".js",
            ".jsx",
            ".mjs",
            ".cjs",
        )),
        names=FrozenOrderedSet(),
        tsconfig_support=TsconfigSupport.INFER,
        runtime=IndexerRuntime.SYSTEM,
        resolution=SCRIPT_RESOLUTION,
    ),
    Indexer(
        language="rust",
        pin=RUST_ANALYZER,
        setup=FrozenList((RUST_INSTALL,)),
        command=RUST_SCIP,
        suffixes=FrozenOrderedSet((".rs",)),
        names=FrozenOrderedSet(("Cargo.toml",)),
        tsconfig_support=TsconfigSupport.UNUSED,
        runtime=IndexerRuntime.SYSTEM,
        resolution=CARGO_RESOLUTION,
    ),
))


def rust_installed(output: str) -> bool:
    components = FrozenOrderedSet(output.splitlines())
    prefix = RUST_ANALYZER.name + "-"
    return "rust-src" in components and any(
        f"cargo-{host}" in components
        and f"rustc-{host}" in components
        and f"rust-std-{host}" in components
        for component in components
        if component.startswith(prefix)
        and (host := component.removeprefix(prefix))
    )


def wanted(files: OrderedSequence[str]) -> OrderedSequence[Indexer]:
    return FrozenList(
        indexer
        for indexer in INDEXERS
        if any(indexer.starts_on(path) for path in files)
    )


def command_for(
    indexer: Indexer,
    *,
    has_tsconfig: TsconfigPresence,
    has_uv_lock: UvLockPresence,
) -> str:
    in_uv = (
        indexer.runtime is IndexerRuntime.UV
        and has_uv_lock is UvLockPresence.PRESENT
    )
    prefix = UV_RUN if in_uv else ""
    environment = ENVIRONMENT_FLAG if in_uv else ""
    tsconfig = (
        TSCONFIG_PROJECT
        if indexer.tsconfig_support is TsconfigSupport.INFER
        and has_tsconfig is TsconfigPresence.ABSENT
        else ""
    )
    return prefix + indexer.command + environment + tsconfig


def _analyzer_commands() -> Iterator[tuple[FrozenList[str], Indexer]]:
    for indexer, tsconfig, uv_lock in product(
        INDEXERS, TsconfigPresence, UvLockPresence
    ):
        command = command_for(
            indexer, has_tsconfig=tsconfig, has_uv_lock=uv_lock
        )
        yield FrozenList(split(command)), indexer


ANALYZER_COMMANDS: Final = FrozenOrderedDict(_analyzer_commands())


def indexer_pins(commands: Iterable[str]) -> FrozenList[IndexerPin]:
    tokens = (FrozenList(split(command)) for command in commands)
    pins = FrozenOrderedSet(
        indexer.pin
        for command in tokens
        if (indexer := ANALYZER_COMMANDS.get(command)) is not None
    )
    return FrozenList(pins)


def environment_command(
    indexers: Iterable[Indexer],
    *,
    has_uv_lock: UvLockPresence,
) -> str | None:
    in_uv = has_uv_lock is UvLockPresence.PRESENT and any(
        indexer.runtime is IndexerRuntime.UV for indexer in indexers
    )
    return UV_RUN + PYTHON_ENVIRONMENT if in_uv else None


def _linked(root: PurePosixPath, *, path: PurePosixPath) -> bool:
    return path.is_relative_to(root) and path.name != SITE_PACKAGES


def pyright_config(
    root: PurePosixPath,
    *,
    search_paths: Iterable[str],
    roots: Iterable[RepoPath] = (),
    files: Iterable[str] = (),
) -> PyrightConfig:
    linked = FrozenOrderedSet((
        *(
            str(PurePosixPath(CHECKOUT_LINK) / PurePosixPath(*path.parts))
            for path in roots
        ),
        CHECKOUT_LINK,
        *(
            str(PurePosixPath(CHECKOUT_LINK) / path.relative_to(root))
            for path in map(PurePosixPath, search_paths)
            if _linked(root, path=path)
        ),
    ))
    return PyrightConfig(
        python_version=TYPED_PYTHON,
        include=FrozenList(
            str(PurePosixPath(CHECKOUT_LINK) / path) for path in files
        )
        or FrozenList((CHECKOUT_LINK,)),
        extra_paths=FrozenList(map(PythonSearchPath, linked)),
    )


def inferred_tsconfig(file_names: Iterable[str]) -> InferredTsconfig:
    return InferredTsconfig(
        allow_js=JavaScript.DISALLOWED
        if any(
            PurePosixPath(path).suffix in TYPESCRIPT_SUFFIXES
            for path in file_names
        )
        else JavaScript.ALLOWED
    )


def typescript_config(
    root: PurePosixPath,
    *,
    inferred: InferredTsconfig,
) -> TypescriptConfig:
    return TypescriptConfig(
        compiler_options=CompilerOptions(
            allow_js=inferred.allow_js,
            type_roots=FrozenList((str(root / TYPE_ROOTS),)),
        ),
        include=FrozenList((str(root / EVERY_FILE),)),
    )


def project_name(name: str | None) -> str:
    return name or UNNAMED


def plan(
    files: Iterable[str],
    *,
    project: str,
    has_tsconfig: TsconfigPresence,
    has_uv_lock: UvLockPresence,
) -> IndexPlan:
    all_files = FrozenList(files)
    ready = wanted(all_files)
    environment = environment_command(ready, has_uv_lock=has_uv_lock)
    return IndexPlan(
        project=project,
        python_files=FrozenList(
            PythonSourcePath(path)
            for path in all_files
            if PYTHON_INDEXER.matches(path)
        ),
        setup=FrozenList((
            *((UV_SYNC,) if environment else ()),
            *(step for indexer in ready for step in indexer.setup),
        )),
        commands=FrozenList(
            command_for(
                indexer, has_tsconfig=has_tsconfig, has_uv_lock=has_uv_lock
            )
            for indexer in ready
        ),
        environment=environment,
        tsconfig=inferred_tsconfig(all_files)
        if has_tsconfig is TsconfigPresence.ABSENT
        and any(
            indexer.tsconfig_support is TsconfigSupport.INFER
            for indexer in ready
        )
        else None,
    )


def detected(files: OrderedSequence[str], *, project: str) -> IndexPlan:
    return plan(
        files,
        project=project,
        has_tsconfig=TsconfigPresence.PRESENT
        if TSCONFIG in files
        else TsconfigPresence.ABSENT,
        has_uv_lock=UvLockPresence.PRESENT
        if UV_LOCK in files
        else UvLockPresence.ABSENT,
    )


def dependency_identity(dependency: Dependency) -> FrozenList[str]:
    return FrozenList((
        DEPENDENCY_INDEX_FORMAT,
        *dependency_plan(dependency.name).commands,
        sha256("\n".join(sorted(dependency.files)).encode()).hexdigest(),
    ))


def dependency_plan(project: str) -> IndexPlan:
    return IndexPlan(
        project=project,
        setup=FrozenList(),
        commands=FrozenList((
            command_for(
                PYTHON_INDEXER,
                has_tsconfig=TsconfigPresence.PRESENT,
                has_uv_lock=UvLockPresence.PRESENT,
            ),
        )),
        environment=environment_command(
            FrozenList((PYTHON_INDEXER,)), has_uv_lock=UvLockPresence.PRESENT
        ),
        tsconfig=None,
    )


def given(commands: Iterable[str], *, project: str) -> IndexPlan:
    return IndexPlan(
        project=project,
        setup=FrozenList(),
        commands=FrozenList(commands),
        environment=None,
        tsconfig=None,
    )


def indexed(file_name: str) -> bool:
    return any(indexer.matches(file_name) for indexer in INDEXERS)


def _python_setting(path: PurePosixPath) -> bool:
    return path.name in PYTEST_CONFIGS or path.name in ENVIRONMENT_INPUTS


def _python_input(file_name: str) -> bool:
    pure = PurePosixPath(file_name)
    return (
        pure.suffix in PYTHON_INDEXER.suffixes
        or _python_setting(pure)
        or PYTHON_INDEXER.resolves(pure)
    )


def uses_python(tracked: Iterable[str]) -> bool:
    return any(map(_python_input, tracked))


def index_setting(file_name: str) -> bool:
    pure = PurePosixPath(file_name)
    return _python_setting(pure) or any(
        indexer.resolves(pure) for indexer in INDEXERS
    )


def expected_index_input(file_name: str) -> bool:
    return any(indexer.starts_on(file_name) for indexer in INDEXERS)


def compatible_index(built: IndexInfo) -> bool:
    return built.indexers == indexer_pins(built.commands)


@final
@record
class BuildSources:
    commit: str | None
    sources: FrozenOrderedDict[str, bytes]
    dependencies: FrozenList[Dependency] = FrozenList()
    settings: FrozenOrderedDict[str, bytes] = FrozenOrderedDict()
    tracked: FrozenOrderedSet[str] = FrozenOrderedSet[str]()


@final
@record
class FailedBuild:
    commit: str | None
    commands: FrozenList[str]


type Build = IndexInfo | FailedBuild


@final
@record
class IndexSource:
    commands: FrozenList[str]
    changed: FrozenList[str] | None
    staged: FrozenList[str]


def _outdated(built: Build, *, source: IndexSource) -> bool:
    match source.changed:
        case None:
            return True
        case changed:
            touched = (*changed, *source.staged)
            return (
                built.commands != source.commands
                or any(map(index_setting, touched))
                or any(map(indexed, touched))
            )


def stale(built: Build | None, *, source: IndexSource) -> bool:
    match built:
        case None:
            return bool(source.commands)
        case meta:
            return bool(source.commands) and (
                (isinstance(meta, IndexMeta) and not compatible_index(meta))
                or _outdated(meta, source=source)
            )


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


NO_ENVIRONMENT: Final = PythonEnvironment(
    paths=FrozenList(), packages=FrozenList()
)
