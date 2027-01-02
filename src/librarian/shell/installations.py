from csv import Error, reader
from email import message_from_string
from enum import Enum, auto
from functools import lru_cache, partial
from io import StringIO
from pathlib import Path, PurePosixPath
from stat import S_ISREG
from typing import Final, NotRequired, TypedDict, final
lazy from collections.abc import Callable, Iterable

from iniconfig import IniConfig, ParseError
from std import blocking, effect
from std.codec import Json, JsonValue
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    OrderedMapping,
    OrderedSequence,
)
from std.consumers import duplicated
from std.effect import do, settled
from std.files import FileKind, file_stat, resolved_path
from std.record import record
from std.result import Err, Ok, catching, raised
lazy from std.effect import Effect, Steps

from librarian.core.dependencies import Git, Installed, Local, Registry, Source
from librarian.core.indexers import UV_ENVIRONMENT, uses_python
from librarian.core.lockfiles import (
    NO_TOP_LEVEL,
    Distribution,
    DistributionFile,
    PluginRole,
    distribution_name,
)
from librarian.shell.file_reads import (
    FILE_BYTES,
    FILE_LSTAT,
    OpenDirectory,
    directory_names,
    in_directory,
)
lazy from librarian.core.packages import PackageName
lazy from librarian.shell.file_reads import DirectoryReads

DIRECT_URL: Final = "direct_url.json"
FILE_URL: Final = "file:"
PYTEST_PLUGINS: Final = "pytest11"
SOURCE_KINDS: Final = ("vcs_info", "dir_info", "archive_info")


class PackageDetails(Enum):
    METADATA = auto()
    CONTENTS = auto()
    PROVIDERS = auto()


class VcsInfo(TypedDict, extra_items=JsonValue):
    vcs: str
    commit_id: str


class DirectUrl(TypedDict, extra_items=JsonValue):
    url: str
    vcs_info: NotRequired[VcsInfo]
    dir_info: NotRequired[FrozenOrderedDict[str, JsonValue]]
    archive_info: NotRequired[FrozenOrderedDict[str, JsonValue]]


def uv_environment(venv: Path) -> FrozenOrderedDict[str, str]:
    return FrozenOrderedDict(
        (UV_ENVIRONMENT, str(venv)), ("UV_LINK_MODE", "copy")
    )


@catching(OSError)
def site_packages(venv: Path) -> FrozenList[Path]:
    library = venv / "lib"
    unix = (
        library / name / "site-packages"
        for name in directory_names(library)
        if name.startswith("python")
    )
    return FrozenList(*unix, venv / "Lib" / "site-packages")


def _text(path: Path) -> str | None:
    match found := FILE_LSTAT(path):
        case Err(FileNotFoundError()):
            return None
        case _:
            if not S_ISREG(raised(found).st_mode):
                raise OSError(path)
            return raised(FILE_BYTES(path)).decode()


@lru_cache(maxsize=512)
def _source(text: str | None) -> Source:
    if text is None:
        return Registry()
    match Json(DirectUrl).parse(text):
        case Ok(origin) if (
            origin.get("url")
            and sum(name in origin for name in SOURCE_KINDS) == 1
        ):
            pass
        case _:
            raise ValueError(DIRECT_URL)
    match origin:
        case {"vcs_info": {"vcs": "git", "commit_id": commit}} if commit:
            return Git(commit=commit)
        case {"url": url, "dir_info": _} if url.startswith(FILE_URL):
            return Local()
        case {"archive_info": _}:
            return Registry()
        case _:
            raise ValueError(DIRECT_URL)


@lru_cache(maxsize=512)
def _identity(text: str) -> tuple[PackageName, str]:
    package = message_from_string(text)
    names = package.get_all("Name")
    versions = package.get_all("Version")
    match names, versions:
        case [name], [version] if name and version and not package.defects:
            return distribution_name(name), version
        case _:
            raise ValueError((names, versions))


def _record_path(row: Iterable[str]) -> DistributionFile:
    match row:
        case [name, _, size] if name:
            if size:
                _ = int(size)
            return DistributionFile(str(PurePosixPath(name)))
        case _:
            raise ValueError(row)


@lru_cache(maxsize=512)
def _record(text: str) -> OrderedSequence[DistributionFile]:
    rows = reader(StringIO(text, newline=""), strict=True)
    return FrozenList.of(_record_path(row) for row in rows)


def _files(
    info: Path,
    *,
    site: OpenDirectory,
) -> OrderedSequence[DistributionFile]:
    if not (text := _text(info / "RECORD")):
        raise ValueError(info)
    return site.files(_record(text))


def _located(
    info: Path,
    *,
    location: Path,
    details: PackageDetails,
    site: OpenDirectory,
) -> Installed:
    if not (text := _text(info / "METADATA")):
        raise ValueError(info)
    name, version = _identity(text)
    return Installed(
        name=name,
        version=version,
        location=str(location),
        files=FrozenList.of(_files(info, site=site))
        if details is not PackageDetails.METADATA
        else FrozenList(),
        source=_source(_text(info / DIRECT_URL)),
    )


@catching(ParseError)
@lru_cache(maxsize=512)
def _plugin(text: str | None) -> PluginRole:
    if not text:
        return PluginRole.ORDINARY
    lines = "\n".join(line.strip() for line in text.splitlines())
    entries = IniConfig.parse(
        "entry_points.txt", data=lines, strip_inline_comments=False
    )
    return (
        PluginRole.PYTEST
        if entries.sections.get(PYTEST_PLUGINS)
        else PluginRole.ORDINARY
    )


def _provider(info: Path, *, package: Installed) -> Distribution:
    names = _text(info / "top_level.txt")
    entries = _text(info / "entry_points.txt")
    return Distribution(
        name=package.name,
        top_level=FrozenList.of(names.splitlines())
        if names is not None
        else NO_TOP_LEVEL,
        files=FrozenList() if names is not None else package.files,
        plugin=raised(_plugin(entries)),
    )


@final
class InstallationError(OSError):
    def __init__(self, venv: Path) -> None:
        super().__init__(f"Cannot validate the installation at {venv}")


@final
@record
class _Package:
    installed: Installed
    provider: Distribution | None


@final
@record
class Inventory:
    packages: FrozenList[Installed]
    providers: FrozenOrderedDict[str, Distribution]

    @classmethod
    def for_checkout(
        cls,
        venv: Path,
        *,
        tracked: Iterable[str],
        details: PackageDetails,
        reads: DirectoryReads | None = None,
    ) -> Effect[Inventory, InstallationError]:
        if uses_python(tracked):
            return cls.at(venv, details=details, reads=reads)
        return settled(Ok(NOTHING_INSTALLED))

    @classmethod
    def at(
        cls,
        venv: Path,
        *,
        details: PackageDetails,
        reads: DirectoryReads | None = None,
    ) -> Effect[Inventory, InstallationError]:
        scanning = _inventory(venv, details=details, reads=reads)
        return (scanning >> cls._of).failing_as(partial(_invalid, venv))

    @classmethod
    def _of(cls, packages: OrderedMapping[str, _Package]) -> Inventory:
        return cls(
            packages=FrozenList.of(
                item.installed for item in packages.values()
            ),
            providers=FrozenOrderedDict.of_pairs(
                (name, item.provider)
                for name, item in packages.items()
                if item.provider is not None
            ),
        )


NOTHING_INSTALLED: Final = Inventory(
    packages=FrozenList(), providers=FrozenOrderedDict()
)
type Unscanned = OSError | ValueError | ParseError | Error


def _invalid(venv: Path, _error: Unscanned) -> InstallationError:
    return InstallationError(venv)


@do
def _inventory(
    venv: Path,
    *,
    details: PackageDetails,
    reads: DirectoryReads | None,
) -> Steps[OrderedMapping[str, _Package], Unscanned]:
    sites = yield from blocking.call(partial(site_packages, venv))
    scanning = (
        _packages(parent, venv=venv, details=details, reads=reads)
        for parent in sorted(sites)
    )
    found = yield from effect.collected(scanning)
    packages = FrozenOrderedDict.of_pairs(
        item for site in found for item in site
    )
    names = (package.installed.name for package in packages.values())
    if repeated := (names ^ duplicated(at_most=1)):
        refused = yield from Err(ValueError(repeated))
        return refused
    return packages


@do
def _located_listing[T, E](
    parent: Path,
    *,
    listed: Callable[[Path], Effect[T, E]],
) -> Steps[T, E | OSError]:
    location = yield from (parent >> resolved_path)
    found = yield from listed(location)
    return found


type _Site = OrderedSequence[tuple[str, _Package]]
NO_PACKAGES: Final = FrozenList[tuple[str, _Package]]()


@do
def _packages(
    parent: Path,
    *,
    venv: Path,
    details: PackageDetails,
    reads: DirectoryReads | None,
) -> Steps[_Site, Unscanned]:
    present = yield from (
        (parent >> file_stat).on(FileNotFoundError) | Ok(None)
    ).on(NotADirectoryError) | Ok(None)
    if present is None:
        return NO_PACKAGES
    relative = parent.relative_to(venv)

    def package(info: Path, *, location: Path, site: OpenDirectory) -> _Package:
        if site.kind(info.name) is not FileKind.DIRECTORY:
            raise OSError(info)
        found = _located(info, location=location, details=details, site=site)
        return _Package(
            installed=found,
            provider=_provider(info, package=found)
            if details is PackageDetails.PROVIDERS
            else None,
        )

    @catching(ValueError, ParseError, Error)
    def capture(
        location: Path,
        site: OpenDirectory,
    ) -> OrderedSequence[tuple[str, _Package]]:
        return FrozenList.of(
            (
                str(relative / name),
                package(parent / name, location=location, site=site),
            )
            for name in sorted(site.listing())
            if name.endswith(".dist-info")
        )

    def listed(location: Path) -> Effect[_Site, Unscanned]:
        return in_directory(
            parent, read=partial(capture, location), reads=reads
        )

    found = yield from _located_listing(parent, listed=listed)
    return found
