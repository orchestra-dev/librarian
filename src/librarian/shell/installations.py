from csv import reader
from enum import Enum, auto
from functools import lru_cache
from importlib import metadata
from pathlib import Path, PurePosixPath
from typing import Final, TypedDict
lazy from collections.abc import Iterable, Iterator

from std.codec import Json, JsonValue
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)
from std.effect import effect
from std.files import resolved_path
from std.result import Ok, raised, value

from librarian.core.dependencies import Git, Installed, Local, Registry, Source
from librarian.core.indexers import UV_ENVIRONMENT
from librarian.core.lockfiles import DistributionFile, distribution_name
from librarian.shell.file_reads import FILE_STAT, glob_paths
from librarian.shell.runtime import run

DIST_INFO: Final = "lib/python*/site-packages/*.dist-info"
DIRECT_URL: Final = "direct_url.json"
FILE_URL: Final = "file:"


class PackageDetails(Enum):
    METADATA = auto()
    CONTENTS = auto()


class VcsInfo(TypedDict, total=False, extra_items=JsonValue):
    commit_id: str


class DirectUrl(TypedDict, total=False, extra_items=JsonValue):
    url: str
    vcs_info: VcsInfo


def uv_environment(venv: Path) -> FrozenOrderedDict[str, str]:
    return FrozenOrderedDict((
        (UV_ENVIRONMENT, str(venv)),
        ("UV_LINK_MODE", "copy"),
    ))


def venv_listing(venv: Path) -> FrozenList[str]:
    paths = value(glob_paths(venv, DIST_INFO) > run)
    return FrozenList(sorted(str(path.relative_to(venv)) for path in paths))


def _source(found: metadata.PathDistribution) -> Source:
    match found.read_text(DIRECT_URL):
        case None:
            return Registry()
        case text:
            match Json(DirectUrl).parse(text):
                case Ok({"vcs_info": {"commit_id": commit}}):
                    return Git(commit=commit)
                case Ok({"url": url}) if url.startswith(FILE_URL):
                    return Local()
                case _:
                    return Registry()


def _record_path(row: Iterable[str]) -> DistributionFile | None:
    match row:
        case [name, _, size]:
            if size:
                _ = int(size)
            return DistributionFile(str(PurePosixPath(name)))
        case _:
            return None


@lru_cache(maxsize=512)
def _record(text: str) -> OrderedSequence[DistributionFile] | None:
    lines = text.splitlines()
    paths = FrozenList(_record_path(row) for row in reader(lines))
    if None in paths:
        return None
    return FrozenList(path for path in paths if path is not None)


@lru_cache(maxsize=512)
def _paths(
    text: str,
    *,
    directory: Path,
) -> OrderedSequence[tuple[DistributionFile, Path]] | None:
    listed = _record(text)
    return (
        FrozenList((name, directory / name) for name in listed)
        if listed is not None
        else None
    )


def distribution_files(
    found: metadata.PathDistribution,
) -> Iterator[DistributionFile]:
    text = found.read_text("RECORD")
    location = str(found.locate_file(""))
    directory = Path(location)
    if text and (listed := _paths(text, directory=directory)) is not None:
        return (
            name for name, path in listed if isinstance(FILE_STAT(path), Ok)
        )
    return (DistributionFile(str(path)) for path in found.files or ())


def _located(
    found: metadata.PathDistribution,
    *,
    location: Path,
    details: PackageDetails,
) -> Installed:
    package = found.metadata
    name = package.get("Name")
    version = package.get("Version")
    if not name or not version:
        raise ValueError(location)
    return Installed(
        name=distribution_name(name),
        version=version,
        location=str(location),
        files=FrozenList(distribution_files(found))
        if details is PackageDetails.CONTENTS
        else FrozenList(),
        source=_source(found),
    )


def installed(
    root: Path,
    *,
    listing: Iterable[str],
    details: PackageDetails = PackageDetails.CONTENTS,
) -> FrozenList[Installed]:
    return FrozenList(
        value(_installations(root, listing=listing, details=details) > run)
    )


@effect
async def _installations(
    root: Path,
    *,
    listing: Iterable[str],
    details: PackageDetails,
) -> Ok[OrderedSequence[Installed]]:
    directories = FrozenList(root / found for found in listing)
    parents = FrozenOrderedSet(path.parent for path in directories)
    locations = FrozenOrderedDict([
        (parent, raised(await (parent >> resolved_path))) for parent in parents
    ])
    return Ok(
        FrozenList(
            _located(
                metadata.PathDistribution(path),
                location=locations.get(path.parent, path.parent),
                details=details,
            )
            for path in directories
        )
    )
