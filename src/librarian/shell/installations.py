from csv import reader
from functools import lru_cache
from importlib import metadata
from pathlib import Path, PurePosixPath
from typing import Final, TypedDict
lazy from collections.abc import Iterable, Iterator

from std.codec import Json, JsonValue
from std.collections import FrozenList, FrozenOrderedDict, OrderedSequence
from std.effect import effect
from std.files import resolved_path
from std.result import Ok, raised, value

from librarian.core.dependencies import Git, Installed, Local, Registry, Source
from librarian.core.indexers import UV_ENVIRONMENT
from librarian.core.lockfiles import DistributionFile, distribution_name
from librarian.shell.file_reads import glob_paths
from librarian.shell.runtime import run

DIST_INFO: Final = "lib/python*/site-packages/*.dist-info"
DIRECT_URL: Final = "direct_url.json"
FILE_URL: Final = "file:"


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


def _record_path(row: Iterable[str]) -> PurePosixPath | None:
    match row:
        case [name, _, size]:
            if size:
                _ = int(size)
            return PurePosixPath(name)
        case _:
            return None


@lru_cache(maxsize=512)
def _record(
    text: str,
    *,
    location: Path,
) -> OrderedSequence[tuple[DistributionFile, Path]] | None:
    lines = text.splitlines()
    paths = FrozenList(_record_path(row) for row in reader(lines))
    if None in paths:
        return None
    return FrozenList(
        (DistributionFile(str(path)), location / path)
        for path in paths
        if path is not None
    )


def distribution_files(
    found: metadata.PathDistribution,
) -> Iterator[DistributionFile]:
    text = found.read_text("RECORD")
    directory = str(found.locate_file(""))
    if text and (listed := _record(text, location=Path(directory))) is not None:
        return (name for name, path in listed if path.exists())
    return (DistributionFile(str(path)) for path in found.files or ())


def _located(found: metadata.PathDistribution, *, location: Path) -> Installed:
    return Installed(
        name=distribution_name(found.name),
        version=found.version,
        location=str(location),
        files=FrozenList(distribution_files(found)),
        source=_source(found),
    )


def installed(root: Path, *, listing: Iterable[str]) -> FrozenList[Installed]:
    return FrozenList(value(_installations(root, listing=listing) > run))


@effect
async def _installations(
    root: Path,
    *,
    listing: Iterable[str],
) -> Ok[OrderedSequence[Installed]]:
    distributions = (
        metadata.PathDistribution(root / found) for found in listing
    )
    return Ok(
        FrozenList([
            _located(found, location=await _location(found))
            for found in distributions
        ])
    )


async def _location(found: metadata.PathDistribution) -> Path:
    text_locate_file = str(found.locate_file(""))
    path = Path(text_locate_file)
    return raised(await (path >> resolved_path))
