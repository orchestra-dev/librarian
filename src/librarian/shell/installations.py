from importlib import metadata
from pathlib import Path
from typing import Final, TypedDict
lazy from collections.abc import Iterable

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


def _located(found: metadata.PathDistribution, *, location: Path) -> Installed:
    return Installed(
        name=distribution_name(found.name),
        version=found.version,
        location=str(location),
        files=FrozenList(
            DistributionFile(str(path)) for path in found.files or ()
        ),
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
