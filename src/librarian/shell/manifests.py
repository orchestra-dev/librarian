import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from functools import partial
from typing import Final, Never, TypedDict

from std.collections import FrozenList, FrozenOrderedDict
from std.decode import decoded_json, decoded_toml, validated
from std.result import Ok, Result
from std.schema import JsonValue, Malformed, TomlValue

from librarian.core.dependencies import Git, Local, Locked, Registry
from librarian.core.lockfiles import distribution_name
from librarian.core.packages import (
    NO_ENTRIES,
    ByName,
    ByPath,
    Entries,
    Inherited,
    Manifest,
    PackageName,
    Requirement,
    Workspace,
)
from librarian.core.settings import ConfigFormat, ConfigValue, config_format
from librarian.core.tree import RepoPath

REQUIREMENT: Final = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
EMPTY: Final = FrozenOrderedDict[str, Never]()
CONDITIONS: Final = ("types", "import", "default")
CURRENT: Final = "."
COMMIT: Final = "#"


class Source(TypedDict, total=False, extra_items=TomlValue):
    path: str
    workspace: bool


type Declared = str | Source | Sequence[Source]
type Exports = str | Sequence[Exports] | Mapping[str, Exports] | None
type Table = Mapping[str, Declared]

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
        "dependencies": Sequence[str],
        "optional-dependencies": Mapping[str, Sequence[str]],
    },
    total=False,
    extra_items=TomlValue,
)


class Members(TypedDict, total=False, extra_items=TomlValue):
    members: Sequence[str]
    exclude: Sequence[str]
    dependencies: Table


CargoToml: Final = TypedDict(
    "CargoToml",
    {
        "package": Named,
        "workspace": Members,
        "target": Mapping[str, CargoTables],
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
        "dependency-groups": Mapping[str, Sequence[str | Mapping[str, str]]],
        "tool": PythonTools,
    },
    total=False,
    extra_items=TomlValue,
)
PackageJson: Final = TypedDict(
    "PackageJson",
    {
        "name": str,
        "workspaces": Sequence[str] | Mapping[str, Sequence[str]],
        "dependencies": Mapping[str, str],
        "devDependencies": Mapping[str, str],
        "peerDependencies": Mapping[str, str],
        "optionalDependencies": Mapping[str, str],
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
            return ByPath(path=path)
        case {"workspace": True}:
            return Inherited(name=name)
        case _:
            return None


def _provides(table: Table) -> FrozenOrderedDict[str, Requirement]:
    return FrozenOrderedDict(
        (name, found)
        for name, declared in table.items()
        if (found := _requirement(name, declared=declared)) is not None
    )


def _workspace(
    declared: Members | None, *, provides: Mapping[str, Requirement]
) -> Workspace | None:
    match declared:
        case None:
            return None
        case members:
            return Workspace(
                members=FrozenList(members.get("members", ())),
                exclude=FrozenList(members.get("exclude", ())),
                provides=FrozenOrderedDict.of(provides),
            )


def _cargo_requires(tables: CargoToml | CargoTables) -> FrozenList[Requirement]:
    declared = (
        tables.get("dependencies", EMPTY),
        tables.get("dev-dependencies", EMPTY),
        tables.get("build-dependencies", EMPTY),
    )
    return FrozenList(
        found for table in declared for found in _provides(table).values()
    )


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
            provides=_provides(workspace.get("dependencies", EMPTY))
            if workspace is not None
            else EMPTY,
        ),
        entries=NO_ENTRIES,
    )


def _distribution(text: str | None) -> PackageName | None:
    found = REQUIREMENT.match(text) if text is not None else None
    return distribution_name(found.group(1)) if found else None


def _uv_requirement(
    name: PackageName, *, sources: Mapping[PackageName, Declared]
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
        workspace=_workspace(
            tool.get("workspace"), provides=FrozenOrderedDict(provided)
        ),
        entries=NO_ENTRIES,
    )


class LockSource(TypedDict, total=False, extra_items=TomlValue):
    git: str
    path: str
    directory: str
    editable: str
    virtual: str


class LockPackage(TypedDict, total=False, extra_items=TomlValue):
    name: str
    version: str
    source: LockSource


class UvLock(TypedDict, total=False, extra_items=TomlValue):
    package: Sequence[LockPackage]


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


def _locked(lock: UvLock) -> FrozenList[Locked]:
    return FrozenList(
        Locked(
            name=distribution_name(name),
            version=package.get("version"),
            source=_locked_source(package.get("source", LockSource())),
        )
        for package in lock.get("package", ())
        if (name := package.get("name")) is not None
    )


def read_lock(value: ConfigValue | None) -> FrozenList[Locked]:
    match validated(value, UvLock):
        case Ok(lock):
            return _locked(lock)
        case _:
            return FrozenList()


def _npm_members(json: PackageJson) -> Members | None:
    match json.get("workspaces"):
        case None:
            return None
        case Mapping() as declared:
            return Members(members=declared.get("packages", ()))
        case declared:
            return Members(members=declared)


def _targets(exports: Exports) -> FrozenList[str]:
    match exports:
        case str():
            return FrozenList((exports,))
        case None:
            return FrozenList()
        case Mapping():
            return FrozenList(
                target
                for condition in CONDITIONS
                for target in _targets(exports.get(condition))
            )
        case _:
            return FrozenList(
                target for each in exports for target in _targets(each)
            )


def _subpaths(exports: Exports) -> Mapping[str, Exports]:
    match exports:
        case Mapping() if any(key.startswith(CURRENT) for key in exports):
            return exports
        case _:
            return FrozenOrderedDict(((CURRENT, exports),))


def _entries(json: PackageJson) -> Entries:
    subpaths = _subpaths(json.get("exports"))
    fallbacks = _targets((json.get("types"), json.get("main")))
    return FrozenOrderedDict((
        *((key, _targets(value)) for key, value in subpaths.items()),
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
        workspace=_workspace(_npm_members(json), provides=EMPTY),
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
            decoded = validated(value, CargoToml)
            return _converted(decoded, convert=partial(_cargo, path=path))
        case "pyproject.toml":
            decoded = validated(value, Pyproject)
            return _converted(decoded, convert=partial(_uv, path=path))
        case "package.json":
            decoded = validated(value, PackageJson)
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
            return _value(decoded_toml(text, Mapping[str, TomlValue]))
        case ConfigFormat.JSON:
            return _value(decoded_json(text, Mapping[str, JsonValue]))
        case None:
            return None
