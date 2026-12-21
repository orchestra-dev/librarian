import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace
from functools import cache, cached_property, partial
from itertools import chain, pairwise, starmap
from pathlib import PurePosixPath, PureWindowsPath
from shlex import split
from typing import Final, Never, TypedDict, assert_never, final

from iniconfig import IniConfig, ParseError
from std.codec import Json, JsonValue, Toml, TomlValue, decode
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
    OrderedSet,
)
from std.record import record
from std.result import Err, Ok, Result, catching
from std.schema import Malformed

from librarian.core.collection import (
    DEFAULT_COLLECTION,
    PYTEST_CONFIGS,
    UNCOLLECTED,
    CollectionGlob,
    CollectionSettings,
    Miscollected,
    PytestDiscovery,
)
from librarian.core.declarations import (
    ActionName,
    BuildAction,
    Declarations,
    Misdeclared,
    Product,
)
from librarian.core.dependencies import (
    Git,
    Local,
    Locked,
    LockGraph,
    Registry,
    Requires,
)
from librarian.core.digests import FileDigest, Mode, blob_id
from librarian.core.fixtures import collect_ignore
from librarian.core.grouping import group
from librarian.core.imports import PYTHON_PACKAGE
from librarian.core.indexers import (
    PYPROJECT,
    PYTHON_SOURCES,
    TSCONFIG,
    UV_LOCK,
    detected,
)
from librarian.core.lockfiles import distribution_name
from librarian.core.packages import (
    NO_ENTRIES,
    ByName,
    ByPath,
    Entries,
    Inherited,
    Manifest,
    PackageName,
    RelativePackagePath,
    Requirement,
    Workspace,
)
from librarian.core.selection import CONFTESTS
from librarian.core.settings import (
    ConfigFormat,
    ConfigValue,
    InvalidKeyPath,
    KeyPath,
    Setting,
    config_format,
    key_path,
)
from librarian.core.symbols import ID_SEPARATOR, SymbolId, parse_symbol_id
from librarian.core.tree import (
    ROOT,
    File,
    RepoPath,
    Segment,
    classify,
    normalized,
    parse_path,
)
from librarian.shell.runtime import run
lazy from librarian.core.indexers import IndexPlan

TSCONFIG_PATH: Final = RepoPath(parts=FrozenList((Segment(TSCONFIG),)))
LOCKFILE: Final = RepoPath(parts=FrozenList((Segment(UV_LOCK),)))
PYPROJECT_PATH: Final = RepoPath(parts=FrozenList((Segment(PYPROJECT),)))
REQUIREMENT: Final = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
EMPTY: Final = FrozenOrderedDict[str, Never]()
CONDITIONS: Final = ("types", "import", "default")
CURRENT: Final = "."
COMMIT: Final = "#"
DEFAULT_GROUP: Final = "dev"
PRODUCTS_SECTION: Final = "tool.librarian-products"
DEDICATED_INI: Final = FrozenOrderedSet(("pytest.ini", ".pytest.ini"))
IGNORE: Final = "--ignore"
IGNORE_GLOB: Final = "--ignore-glob"


class Source(TypedDict, total=False, extra_items=TomlValue):
    path: str
    workspace: bool


type Declared = str | Source | FrozenList[Source]
type Exports = (
    str | FrozenList[Exports] | FrozenOrderedDict[str, Exports] | None
)
type Table = FrozenOrderedDict[str, Declared]

CargoTables: Final = TypedDict(
    "CargoTables",
    {
        "dependencies": Table,
        "dev-dependencies": Table,
        "build-dependencies": Table,
    },
    total=False,
    extra_items=TomlValue,
)
Named: Final = TypedDict(
    "Named",
    {
        "name": str,
        "dependencies": FrozenList[str],
        "optional-dependencies": FrozenOrderedDict[str, FrozenList[str]],
    },
    total=False,
    extra_items=TomlValue,
)


class Members(TypedDict, total=False, extra_items=TomlValue):
    members: FrozenList[str]
    exclude: FrozenList[str]
    dependencies: Table


CargoToml: Final = TypedDict(
    "CargoToml",
    {
        "package": Named,
        "workspace": Members,
        "target": FrozenOrderedDict[str, CargoTables],
        "dependencies": Table,
        "dev-dependencies": Table,
        "build-dependencies": Table,
    },
    total=False,
    extra_items=TomlValue,
)


class UvTool(TypedDict, total=False, extra_items=TomlValue):
    sources: Table
    workspace: Members


class PythonTools(TypedDict, total=False, extra_items=TomlValue):
    uv: UvTool


Pyproject: Final = TypedDict(
    "Pyproject",
    {
        "project": Named,
        "dependency-groups": FrozenOrderedDict[
            str, FrozenList[str | FrozenOrderedDict[str, str]]
        ],
        "tool": PythonTools,
    },
    total=False,
    extra_items=TomlValue,
)


class LibrarianTool(TypedDict, total=False, closed=True):
    data: FrozenList[str]
    reads: FrozenOrderedDict[str, FrozenList[str]]
    always: FrozenList[str]


@final
@record
class ProductTable:
    command: FrozenList[str]
    inputs: FrozenList[str]
    artifact: str
    consumers: FrozenList[str]
    verifies: FrozenOrderedDict[str, FrozenList[str]]


DeclaringTools: Final = TypedDict(
    "DeclaringTools",
    {"librarian": LibrarianTool, "librarian-products": TomlValue},
    total=False,
    extra_items=TomlValue,
)


class Declaring(TypedDict, total=False, extra_items=TomlValue):
    tool: DeclaringTools


type Listed = str | FrozenList[str]


class PytestOptions(TypedDict, total=False, extra_items=TomlValue):
    pythonpath: Listed
    python_files: Listed
    python_classes: Listed
    python_functions: Listed
    testpaths: Listed
    norecursedirs: Listed
    addopts: Listed


class CollectingTools(TypedDict, total=False, extra_items=TomlValue):
    pytest: FrozenOrderedDict[str, TomlValue]


class Collecting(TypedDict, total=False, extra_items=TomlValue):
    tool: CollectingTools


PackageJson: Final = TypedDict(
    "PackageJson",
    {
        "name": str,
        "workspaces": FrozenList[str] | FrozenOrderedDict[str, FrozenList[str]],
        "dependencies": FrozenOrderedDict[str, str],
        "devDependencies": FrozenOrderedDict[str, str],
        "peerDependencies": FrozenOrderedDict[str, str],
        "optionalDependencies": FrozenOrderedDict[str, str],
        "exports": Exports,
        "types": str,
        "main": str,
    },
    total=False,
    extra_items=JsonValue,
)


def _requirement(name: str, *, declared: Declared | None) -> Requirement | None:
    match declared:
        case {"path": str() as path}:
            return ByPath(path=RelativePackagePath(path))
        case {"workspace": True}:
            return Inherited(name=name)
        case _:
            return None


def _provides(
    table: OrderedMapping[str, Declared] | None,
) -> Iterator[tuple[str, Requirement]]:
    if table is not None:
        for name, declared in table.items():
            if found := _requirement(name, declared=declared):
                yield name, found


def _workspace(
    declared: Members | None,
    *,
    provides: Iterable[tuple[str, Requirement]] = (),
) -> Workspace | None:
    match declared:
        case None:
            return None
        case members:
            return Workspace(
                members=FrozenList(members.get("members", ())),
                exclude=FrozenList(members.get("exclude", ())),
                provides=FrozenOrderedDict(provides),
            )


def _cargo_requires(tables: CargoToml | CargoTables) -> Iterator[Requirement]:
    declared = (
        tables.get("dependencies"),
        tables.get("dev-dependencies"),
        tables.get("build-dependencies"),
    )
    return (found for table in declared for _, found in _provides(table))


def _cargo(toml: CargoToml, *, path: RepoPath) -> Manifest:
    workspace = toml.get("workspace")
    package = toml.get("package", Named())
    targets = toml.get("target", EMPTY).values()
    return Manifest(
        path=path,
        name=PackageName(name)
        if (name := package.get("name")) is not None
        else None,
        requires=FrozenList(
            found
            for tables in (toml, *targets)
            for found in _cargo_requires(tables)
        ),
        workspace=_workspace(
            workspace,
            provides=_provides(workspace.get("dependencies"))
            if workspace is not None
            else (),
        ),
        entries=NO_ENTRIES,
    )


def _distribution(text: str | None) -> PackageName | None:
    found = REQUIREMENT.match(text) if text is not None else None
    return distribution_name(found.group(1)) if found else None


def _uv_requirement(
    name: PackageName, *, sources: OrderedMapping[PackageName, Declared]
) -> Requirement | None:
    match sources.get(name):
        case None:
            return Inherited(name=name)
        case {"workspace": True}:
            return ByName(name=name)
        case declared:
            return _requirement(name, declared=declared)


def _uv_tool(tools: PythonTools) -> UvTool:
    return tools.get("uv", UvTool())


def _uv(toml: Pyproject, *, path: RepoPath) -> Manifest:
    project = toml.get("project", Named())
    tool = _uv_tool(toml.get("tool", PythonTools()))
    sources = FrozenOrderedDict(
        (name, declared)
        for text, declared in tool.get("sources", EMPTY).items()
        if (name := _distribution(text)) is not None
    )
    listed = (
        project.get("dependencies", ()),
        *project.get("optional-dependencies", EMPTY).values(),
        *toml.get("dependency-groups", EMPTY).values(),
    )
    names = FrozenList(
        _distribution(text)
        for entries in listed
        for text in entries
        if isinstance(text, str)
    )
    provided: Iterator[tuple[str, Requirement]] = (
        (name, found)
        for name in sources
        if (found := _uv_requirement(name, sources=sources)) is not None
    )
    return Manifest(
        path=path,
        name=_distribution(project.get("name")),
        requires=FrozenList(
            found
            for name in names
            if name is not None
            and (found := _uv_requirement(name, sources=sources)) is not None
        ),
        workspace=_workspace(tool.get("workspace"), provides=provided),
        entries=NO_ENTRIES,
    )


class LockSource(TypedDict, total=False, extra_items=TomlValue):
    git: str
    path: str
    directory: str
    editable: str
    virtual: str


class LockDependency(TypedDict, total=False, extra_items=TomlValue):
    name: str
    extra: FrozenList[str]
    marker: str


type LockDependencies = FrozenList[LockDependency]

LockPackage: Final = TypedDict(
    "LockPackage",
    {
        "name": str,
        "version": str,
        "source": LockSource,
        "dependencies": LockDependencies,
        "optional-dependencies": FrozenOrderedDict[str, LockDependencies],
        "dev-dependencies": FrozenOrderedDict[str, LockDependencies],
    },
    total=False,
    extra_items=TomlValue,
)


class LockManifest(TypedDict, total=False, extra_items=TomlValue):
    members: FrozenList[str]


class UvLock(TypedDict, total=False, extra_items=TomlValue):
    package: FrozenList[LockPackage]
    manifest: LockManifest


def _locked_source(source: LockSource) -> Git | Local | Registry:
    match source:
        case {"git": str() as url}:
            _, _, commit = url.rpartition(COMMIT)
            return Git(commit=commit)
        case (
            {"path": str()}
            | {"directory": str()}
            | {"editable": str()}
            | {"virtual": str()}
        ):
            return Local()
        case _:
            return Registry()


def _locked(lock: UvLock) -> Iterator[Locked]:
    return (
        Locked(
            name=distribution_name(name),
            version=package.get("version"),
            source=_locked_source(package.get("source", LockSource())),
        )
        for package in lock.get("package", ())
        if (name := package.get("name")) is not None
    )


def _requires(
    package: PackageName,
    *,
    extra: str | None,
    dependencies: Iterable[LockDependency],
) -> Iterator[Requires]:
    return (
        Requires(
            package=package,
            extra=extra,
            needs=distribution_name(name),
            extras=FrozenList(dependency.get("extra", ())),
            marker=dependency.get("marker"),
        )
        for dependency in dependencies
        if (name := dependency.get("name")) is not None
    )


def _package_requires(package: LockPackage) -> Iterator[Requires]:
    name = distribution_name(package.get("name", ""))
    groups = package.get("dev-dependencies", EMPTY)
    return chain(
        _requires(
            name, extra=None, dependencies=package.get("dependencies", ())
        ),
        _requires(name, extra=None, dependencies=groups.get(DEFAULT_GROUP, ())),
        *(
            _requires(name, extra=extra, dependencies=dependencies)
            for extra, dependencies in package.get(
                "optional-dependencies", EMPTY
            ).items()
        ),
    )


def _root(package: LockPackage) -> bool:
    match package.get("source", LockSource()):
        case {"editable": "."} | {"virtual": "."}:
            return True
        case _:
            return False


def _members(manifest: LockManifest) -> OrderedSequence[str]:
    return manifest.get("members", FrozenList())


def _lock_graph(lock: UvLock) -> LockGraph:
    packages = lock.get("package", ())
    members = _members(lock.get("manifest", LockManifest()))
    return LockGraph(
        roots=FrozenOrderedSet((
            *map(distribution_name, members),
            *(
                distribution_name(name)
                for package in packages
                if _root(package) and (name := package.get("name")) is not None
            ),
        )),
        requires=FrozenList(
            each for package in packages for each in _package_requires(package)
        ),
    )


@final
@record
class Lockfile:
    sources: FrozenList[Locked]
    graph: LockGraph


def _lock_config(value: ConfigValue | None) -> Lockfile:
    parsed = run(Ok(value) >> decode(UvLock))
    lock = parsed.value if isinstance(parsed, Ok) else UvLock()
    return Lockfile(sources=FrozenList(_locked(lock)), graph=_lock_graph(lock))


def read_lock(data: bytes | None) -> Lockfile:
    return _lock_config(config_value(LOCKFILE, data=data))


def _npm_members(json: PackageJson) -> Members | None:
    match json.get("workspaces"):
        case None:
            return None
        case FrozenOrderedDict() as declared:
            return Members(members=declared.get("packages", FrozenList()))
        case declared:
            return Members(members=declared)


def _targets(exports: Exports) -> Iterator[str]:
    match exports:
        case str():
            yield exports
        case None:
            return
        case FrozenOrderedDict():
            for condition in CONDITIONS:
                yield from _targets(exports.get(condition))
        case _:
            for each in exports:
                yield from _targets(each)


def _subpaths(exports: Exports) -> FrozenOrderedDict[str, Exports]:
    match exports:
        case FrozenOrderedDict() if any(
            key.startswith(CURRENT) for key in exports
        ):
            return exports
        case _:
            return FrozenOrderedDict(((CURRENT, exports),))


def _entries(json: PackageJson) -> Entries:
    subpaths = _subpaths(json.get("exports"))
    fallbacks = _targets(FrozenList((json.get("types"), json.get("main"))))
    return FrozenOrderedDict((
        *(
            (key, FrozenList(_targets(value)))
            for key, value in subpaths.items()
        ),
        (CURRENT, FrozenList((*_targets(subpaths.get(CURRENT)), *fallbacks))),
    ))


def _npm(json: PackageJson, *, path: RepoPath) -> Manifest:
    tables = (
        json.get("dependencies", EMPTY),
        json.get("devDependencies", EMPTY),
        json.get("peerDependencies", EMPTY),
        json.get("optionalDependencies", EMPTY),
    )
    return Manifest(
        path=path,
        name=PackageName(name)
        if (name := json.get("name")) is not None
        else None,
        requires=FrozenList(
            ByName(name=PackageName(name)) for table in tables for name in table
        ),
        workspace=_workspace(_npm_members(json)),
        entries=_entries(json),
    )


def _converted[T](
    decoded: Result[T, Malformed], *, convert: Callable[[T], Manifest]
) -> Manifest | None:
    match decoded:
        case Ok(value):
            return convert(value)
        case _:
            return None


def read_manifest(
    path: RepoPath, *, value: ConfigValue | None
) -> Manifest | None:
    match path.name:
        case "Cargo.toml":
            decoded = run(Ok(value) >> decode(CargoToml))
            return _converted(decoded, convert=partial(_cargo, path=path))
        case "pyproject.toml":
            decoded = run(Ok(value) >> decode(Pyproject))
            return _converted(decoded, convert=partial(_uv, path=path))
        case "package.json":
            decoded = run(Ok(value) >> decode(PackageJson))
            return _converted(decoded, convert=partial(_npm, path=path))
        case _:
            return None


def _value(decoded: Result[ConfigValue, Malformed]) -> ConfigValue | None:
    match decoded:
        case Ok(value):
            return value
        case _:
            return None


def read_config(path: RepoPath, *, text: str) -> ConfigValue | None:
    match config_format(path):
        case ConfigFormat.TOML:
            return _value(Toml.parse(text))
        case ConfigFormat.JSON:
            match _value(Json.parse(text)):
                case dict() as config:
                    return config
                case _:
                    return None
        case None:
            return None


def config_value(path: RepoPath, *, data: bytes | None) -> ConfigValue | None:
    return (
        read_config(path, text=data.decode(errors="replace"))
        if data is not None
        else None
    )


def _path(text: str) -> RepoPath | Misdeclared:
    match parse_path(text):
        case RepoPath() as found:
            return found
        case _:
            return Misdeclared(entry=text, reason="not a repository path")


def _symbol(text: str) -> SymbolId | Misdeclared:
    match parse_symbol_id(text):
        case SymbolId() as found:
            return found
        case _:
            return Misdeclared(entry=text, reason="not a symbol id")


def _target(text: str) -> RepoPath | SymbolId | Misdeclared:
    return _symbol(text) if ID_SEPARATOR in text else _path(text)


def _valid[T](found: Iterable[T | Misdeclared]) -> Iterator[T] | Misdeclared:
    listed = FrozenList(found)
    wrong = (each for each in listed if isinstance(each, Misdeclared))
    if error := next(wrong, None):
        return error
    return (each for each in listed if not isinstance(each, Misdeclared))


def _read(
    text: str, targets: Iterable[str]
) -> tuple[SymbolId, FrozenOrderedSet[RepoPath | SymbolId]] | Misdeclared:
    symbol = _symbol(text)
    found = _valid(map(_target, targets))
    if isinstance(symbol, Misdeclared):
        return symbol
    if isinstance(found, Misdeclared):
        return found
    return symbol, FrozenOrderedSet(found)


def _declarations(tools: DeclaringTools) -> Declarations | Misdeclared:
    tool = tools.get("librarian", LibrarianTool())
    data = _valid(map(_path, tool.get("data", ())))
    reads = _valid(starmap(_read, tool.get("reads", EMPTY).items()))
    always = _valid(map(_symbol, tool.get("always", ())))
    if isinstance(data, Misdeclared):
        return data
    if isinstance(reads, Misdeclared):
        return reads
    if isinstance(always, Misdeclared):
        return always
    return Declarations(
        data=FrozenOrderedSet(data),
        reads=FrozenOrderedDict(reads),
        always=FrozenOrderedSet(always),
        products=_products(tools.get("librarian-products", EMPTY)),
    )


def _verification(manifest: str, key: str) -> Setting | Misdeclared:
    match target := (_path(manifest), key_path(key)):
        case RepoPath() as file, KeyPath() as path:
            return Setting(file=classify(file), path=path)
        case Misdeclared() as wrong, _:
            return wrong
        case _, InvalidKeyPath(text=text):
            return Misdeclared(entry=text, reason="not a setting path")
        case _:
            assert_never(target)


def _product(name: str, entry: ProductTable) -> Product | Misdeclared:
    artifact = _path(entry.artifact)
    inputs = _valid(map(_path, entry.inputs))
    consumers = _valid(map(_target, entry.consumers))
    verifies = _valid(
        _verification(manifest, key)
        for manifest, settings in entry.verifies.items()
        for key in settings
    )
    if isinstance(artifact, Misdeclared):
        return artifact
    if isinstance(inputs, Misdeclared):
        return inputs
    if isinstance(consumers, Misdeclared):
        return consumers
    if isinstance(verifies, Misdeclared):
        return verifies
    if not entry.command:
        return Misdeclared(entry=name, reason="no producer command")
    return Product(
        producer=BuildAction(
            name=ActionName(name),
            command=entry.command,
        ),
        inputs=FrozenList(inputs),
        artifact=artifact,
        consumers=FrozenList(consumers),
        verifies=FrozenList(verifies),
    )


def _products(value: TomlValue) -> FrozenList[Product] | Misdeclared:
    match decoded := run(
        Ok(value) >> decode(FrozenOrderedDict[str, ProductTable])
    ):
        case Ok(products):
            found = _valid(starmap(_product, products.items()))
            return (
                replace(found, section=PRODUCTS_SECTION)
                if isinstance(found, Misdeclared)
                else FrozenList(found)
            )
        case Err(malformed):
            return Misdeclared(
                entry="products",
                reason=malformed.message,
                section=PRODUCTS_SECTION,
            )
        case _:
            assert_never(decoded)


def read_declarations(value: ConfigValue | None) -> Declarations | Misdeclared:
    match checked := run(Ok(value or EMPTY) >> decode(Declaring)):
        case Ok(declaring):
            return _declarations(declaring.get("tool", DeclaringTools()))
        case Err(malformed):
            return Misdeclared(entry="tool.librarian", reason=malformed.message)
        case _:
            assert_never(checked)


def _words(found: Listed | None, *, default: Iterable[str]) -> FrozenList[str]:
    match found:
        case None:
            return FrozenList(default)
        case str():
            return FrozenList(split(found))
        case _:
            return FrozenList(found)


def _option(tokens: OrderedSequence[str], *, flag: str) -> FrozenList[str]:
    joined = f"{flag}="
    return FrozenList((
        *(
            each.removeprefix(joined)
            for each in tokens
            if each.startswith(joined)
        ),
        *(value for each, value in pairwise(tokens) if each == flag),
    ))


def _glob(text: str) -> CollectionGlob:
    return CollectionGlob(normalized(text))


def _python_root(text: str) -> RepoPath | Miscollected:
    path = PurePosixPath(text)
    if path == PurePosixPath(CURRENT):
        return ROOT
    if (
        not PureWindowsPath(text).drive
        and "\\" not in text
        and "\0" not in text
        and isinstance(parsed := parse_path(str(path)), RepoPath)
    ):
        return parsed
    return Miscollected(
        reason=f"pythonpath entry {text!r} must stay inside the tracked checkout"
    )


@catching(ValueError)
def _collection(tool: PytestOptions) -> CollectionSettings | Miscollected:
    default = DEFAULT_COLLECTION
    options = _words(tool.get("addopts"), default=())
    if any(
        item.startswith((
            "pythonpath=",
            "-opythonpath=",
            "--override-ini=pythonpath=",
        ))
        for item in options
    ):
        return Miscollected(
            reason="Declare pythonpath in pytest settings instead of overriding it in addopts"
        )
    roots = FrozenList(
        map(_python_root, _words(tool.get("pythonpath"), default=()))
    )
    if wrong := next(
        (each for each in roots if isinstance(each, Miscollected)), None
    ):
        return wrong
    return CollectionSettings(
        pythonpath=FrozenList(
            each for each in roots if isinstance(each, RepoPath)
        ),
        files=FrozenList(
            map(
                CollectionGlob,
                _words(
                    tool.get("python_files"),
                    default=default.files,
                ),
            )
        ),
        classes=_words(
            tool.get("python_classes"),
            default=default.classes,
        ),
        functions=_words(
            tool.get("python_functions"),
            default=default.functions,
        ),
        paths=FrozenList(
            map(
                _glob,
                _words(tool.get("testpaths"), default=()),
            )
        ),
        skipped=_words(
            tool.get("norecursedirs"),
            default=default.skipped,
        ),
        ignored=FrozenOrderedSet(
            found
            for each in _option(options, flag=IGNORE)
            if isinstance(found := parse_path(normalized(each)), RepoPath)
        ),
        ignored_globs=FrozenList(
            map(_glob, _option(options, flag=IGNORE_GLOB))
        ),
    )


def _settings(tool: PytestOptions) -> CollectionSettings | Miscollected:
    collected = _collection(tool)
    if isinstance(collected, Err):
        return Miscollected(reason=str(collected.error))
    return collected.value


def read_collection(
    value: ConfigValue | None,
) -> CollectionSettings | Miscollected | None:
    match checked := run(Ok(value or EMPTY) >> decode(Collecting)):
        case Ok(collecting):
            tools = collecting.get("tool", CollectingTools())
            if not (section := tools.get("pytest")):
                return None
            native = FrozenOrderedDict(
                (key, setting)
                for key, setting in section.items()
                if key != "ini_options"
            )
            ini = section.get("ini_options")
            if native and ini:
                return Miscollected(
                    reason="Choose one of [tool.pytest] and [tool.pytest.ini_options]"
                )
            return _native_table(native) if native else _table(ini or EMPTY)
        case Err(malformed):
            return Miscollected(reason=malformed.message)
        case _:
            assert_never(checked)


@catching(ParseError)
def _ini(path: RepoPath, *, text: str) -> IniConfig:
    return IniConfig.parse(str(path), data=text, strip_inline_comments=False)


def _ini_collection(
    path: RepoPath, *, text: str
) -> CollectionSettings | Miscollected | None:
    parsed = _ini(path, text=text)
    if isinstance(parsed, Err):
        return Miscollected(reason=str(parsed.error))
    sections = parsed.value.sections
    section = "tool:pytest" if path.name == "setup.cfg" else "pytest"
    options = sections.get(section)
    if options is not None:
        return _table(FrozenOrderedDict(options.items()))
    if path.name == "setup.cfg" and "pytest" in sections:
        return Miscollected(reason=f"{path} requires [tool:pytest]")
    return DEFAULT_COLLECTION if path.name in DEDICATED_INI else None


def _native_table(
    value: OrderedMapping[str, TomlValue],
) -> CollectionSettings | Miscollected:
    if isinstance(value.get("pythonpath"), str):
        return Miscollected(
            reason="Native TOML pythonpath requires a list of paths"
        )
    return _table(FrozenOrderedDict.of(value))


def _table(value: ConfigValue) -> CollectionSettings | Miscollected:
    result = run(Ok(value) >> decode(PytestOptions))
    if isinstance(result, Err):
        return Miscollected(reason=result.error.message)
    return _settings(result.value)


type SourceBatch = Callable[[OrderedSequence[str]], OrderedMapping[str, bytes]]


@final
class ConfigReads:
    def __init__(
        self, contents: SourceBatch, *, tracked: Iterable[str]
    ) -> None:
        self._contents = contents
        self.tracked: Final = FrozenOrderedSet(tracked)
        self._bytes = FrozenOrderedDict[RepoPath, bytes | None]()
        self._value = cache(config_value)
        self._digest = cache(blob_id)

    def data(self, path: RepoPath) -> bytes | None:
        if path not in self._bytes:
            self.load((path,))
        return self._bytes.get(path)

    def load(
        self, paths: Iterable[RepoPath], *, contents: SourceBatch | None = None
    ) -> None:
        missing = FrozenList(
            path
            for path in paths
            if path not in self._bytes
            and (contents is not None or str(path) in self.tracked)
        )
        if not missing:
            return
        read = contents or self._contents
        found = read(FrozenList(map(str, missing)))
        self._bytes |= FrozenOrderedDict(
            (path, found.get(str(path))) for path in missing
        )

    def value(self, path: RepoPath) -> ConfigValue | None:
        return self._value(path, data=self.data(path))

    @cached_property
    def collection(self) -> PytestDiscovery | Miscollected:
        configs = (
            parse_path(name)
            for name in self.tracked
            if PurePosixPath(name).name in PYTEST_CONFIGS
        )
        paths = FrozenOrderedSet(
            path
            for path in configs
            if isinstance(path, RepoPath)
            and classify(path).role not in UNCOLLECTED
        )
        self.load(paths)
        return _collection_settings(paths, reads=self)

    def plan(self, *, project: str) -> IndexPlan:
        missing = FrozenOrderedSet(
            str(path)
            for path in (TSCONFIG_PATH, LOCKFILE)
            if self.data(path) is None
        )
        plan = detected(
            FrozenList(path for path in self.tracked if path not in missing),
            project=project,
        )
        if plan.python_files and isinstance(self.collection, PytestDiscovery):
            return replace(plan, python_roots=self.collection.python_roots)
        return plan

    @cached_property
    def project(self) -> Manifest | None:
        return read_manifest(PYPROJECT_PATH, value=self.value(PYPROJECT_PATH))

    def manifest(self, path: RepoPath) -> Manifest | None:
        return (
            self.project
            if path == PYPROJECT_PATH
            else read_manifest(path, value=self.value(path))
        )

    @cached_property
    def lock(self) -> Lockfile:
        return _lock_config(self.value(LOCKFILE))

    def matches(self, files: OrderedMapping[RepoPath, FileDigest]) -> bool:
        return all(
            self._matches(data, digest=files.get(path))
            for path, data in self._bytes.items()
        )

    def _matches(
        self, data: bytes | None, *, digest: FileDigest | None
    ) -> bool:
        if digest is None:
            return data is None
        return (
            data is not None
            and digest.mode is not Mode.SYMLINK
            and self._digest(data) == digest.content
        )


def _from_file(
    path: RepoPath,
    *,
    reads: ConfigReads,
) -> CollectionSettings | Miscollected | None:
    if path.parent == ROOT and path.name == "pyproject.toml":
        return read_collection(reads.value(path))
    source = reads.data(path)
    if source is None:
        return None
    if config_format(path) != ConfigFormat.TOML:
        return _ini_collection(path, text=source.decode(errors="replace"))
    return _toml_collection(path, value=reads.value(path))


def _toml_collection(
    path: RepoPath, *, value: ConfigValue | None
) -> CollectionSettings | Miscollected | None:
    if value is None:
        return Miscollected(reason=f"Invalid TOML in {path}")
    if path.name == "pyproject.toml":
        return read_collection(value)
    result = run(Ok(value) >> decode(CollectingTools))
    if isinstance(result, Err):
        return Miscollected(reason=result.error.message)
    tables = result.value
    pytest = tables.get("pytest")
    if pytest is not None:
        return _native_table(pytest)
    if any(not isinstance(item, FrozenOrderedDict) for item in tables.values()):
        return Miscollected(reason=f"{path} requires a [pytest] table")
    return DEFAULT_COLLECTION


def _local_settings(
    paths: OrderedSet[RepoPath],
    *,
    reads: ConfigReads,
) -> Iterator[CollectionSettings | Miscollected]:
    for directory in FrozenOrderedSet(path.parent for path in paths):
        candidates = (
            _from_file(path, reads=reads)
            for name in PYTEST_CONFIGS
            if (path := directory.child(name)) in paths
        )
        match next((each for each in candidates if each is not None), None):
            case Miscollected() as wrong:
                yield wrong
                return
            case CollectionSettings() as local:
                roots = FrozenList(
                    RepoPath(parts=FrozenList((*directory.parts, *path.parts)))
                    for path in local.pythonpath
                )
                yield replace(local, root=directory, pythonpath=roots)
            case _:
                pass


def _import_name(path: PurePosixPath) -> PurePosixPath:
    return path.parent if path.name in PYTHON_PACKAGE else path.with_suffix("")


def _ambiguous_module(
    roots: OrderedSequence[RepoPath], *, tracked: OrderedSet[str]
) -> Miscollected | None:
    directories = FrozenOrderedSet((ROOT, *roots))
    if len(directories) == 1:
        return None
    sources = FrozenList(
        path
        for name in tracked
        if (path := PurePosixPath(name)).suffix in PYTHON_SOURCES
    )
    providers = group(
        (_import_name(path.relative_to(directory)), directory)
        for directory in map(PurePosixPath, map(str, directories))
        for path in sources
        if path.is_relative_to(directory)
    )
    return next(
        (
            Miscollected(
                reason=f"Multiple pythonpath roots provide {module} in {', '.join(map(str, locations))}"
            )
            for module, locations in providers.items()
            if len(locations) > 1
        ),
        None,
    )


def _collection_settings(
    paths: OrderedSet[RepoPath],
    *,
    reads: ConfigReads,
) -> PytestDiscovery | Miscollected:
    local = FrozenList(_local_settings(paths, reads=reads))
    if wrong := next(
        (each for each in local if isinstance(each, Miscollected)), None
    ):
        return wrong
    collection = PytestDiscovery(
        settings=FrozenOrderedDict(
            (each.root, each)
            for each in local
            if isinstance(each, CollectionSettings)
        ),
    )
    roots = collection.python_roots
    if any(each.pythonpath != roots for each in collection.settings.values()):
        return Miscollected(
            reason="Conflicting pythonpath settings cannot share one Python index"
        )
    for root in roots:
        prefix = f"{root}/"
        if root.parts and not any(
            name.startswith(prefix) for name in reads.tracked
        ):
            return Miscollected(
                reason=f"pythonpath entry {root} is not a tracked directory"
            )
    return _ambiguous_module(roots, tracked=reads.tracked) or collection


def collection_ignores(
    collection: PytestDiscovery,
    *,
    files: Iterable[File],
    reads: ConfigReads,
) -> PytestDiscovery:
    conftests = FrozenList(
        file.path
        for file in files
        if file.path.name in CONFTESTS and file.role not in UNCOLLECTED
    )
    reads.load(conftests)
    ignores = FrozenList(
        collect_ignore(source, directory=path.parent)
        for path in conftests
        if (source := reads.data(path)) is not None
    )
    return replace(
        collection,
        ignored=FrozenOrderedSet(
            found for values in ignores for found in values.paths
        ),
        ignored_globs=FrozenList(
            found for values in ignores for found in values.patterns
        ),
    )
