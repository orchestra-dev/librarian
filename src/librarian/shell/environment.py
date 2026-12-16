from functools import partial
from importlib import metadata
from pathlib import Path
from typing import Final, TypedDict, final
lazy from collections.abc import Callable, Iterable, Iterator

from packaging.markers import (
    InvalidMarker,
    Marker,
    UndefinedComparison,
    UndefinedEnvironmentName,
)
from std.codec import as_type
from std.codec.json import Value, decode
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)
from std.effect import effect, threaded
from std.result import Err, Ok, catching, value

from librarian.core.dependencies import (
    Git,
    Installed,
    Local,
    LockGraph,
    Registry,
    Requires,
    Source,
)
from librarian.core.lockfiles import (
    NO_TOP_LEVEL,
    Distribution,
    DistributionFile,
    Environment,
    PluginRole,
    distribution_name,
    module_distributions,
    pytest_plugins,
)
from librarian.shell.runtime import run

VENV: Final = ".venv"
DIST_INFO: Final = "lib/python*/site-packages/*.dist-info"
PYTEST_PLUGINS: Final = "pytest11"
NO_EXTRA: Final = FrozenOrderedDict[str, str]((("extra", ""),))
DIRECT_URL: Final = "direct_url.json"
FILE_URL: Final = "file:"


class VcsInfo(TypedDict, total=False, extra_items=Value):
    commit_id: str


class DirectUrl(TypedDict, total=False, extra_items=Value):
    url: str
    vcs_info: VcsInfo


@final
class LockMarkerError(ValueError):
    def __init__(self, marker: str) -> None:
        super().__init__(
            f"the lock holds a marker that does not evaluate: {marker}"
        )


def _installed(found: metadata.Distribution) -> Distribution:
    names = found.read_text("top_level.txt")
    return Distribution(
        name=found.name,
        top_level=FrozenList(names.splitlines())
        if names is not None
        else NO_TOP_LEVEL,
        files=FrozenList(
            DistributionFile(str(path)) for path in found.files or ()
        ),
        plugin=PluginRole.PYTEST
        if found.entry_points.select(group=PYTEST_PLUGINS)
        else PluginRole.ORDINARY,
    )


def venv_listing(venv: Path) -> FrozenList[str]:
    return value(run(threaded(partial(_venv_listing, venv, glob=venv.glob))))


def _venv_listing(
    venv: Path, *, glob: Callable[[str], Iterator[Path]]
) -> FrozenList[str]:
    return FrozenList(
        sorted(str(found.relative_to(venv)) for found in glob(DIST_INFO))
    )


def dist_infos(root: Path) -> OrderedSequence[str]:
    return FrozenList(f"{VENV}/{each}" for each in venv_listing(root / VENV))


def environment(root: Path, *, listing: Iterable[str]) -> Environment:
    paths = FrozenList(listing)
    distributions = FrozenList(
        _installed(metadata.PathDistribution(root / found)) for found in paths
    )
    return Environment(
        listing=paths,
        modules=module_distributions(distributions),
        plugins=FrozenOrderedSet(pytest_plugins(distributions)),
    )


def _source(found: metadata.PathDistribution) -> Source:
    match found.read_text(DIRECT_URL):
        case None:
            return Registry()
        case text:
            match decode(text) >> as_type[DirectUrl]:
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
    return FrozenList(value(run(_installations(root, listing=listing))))


@effect
async def _installations(
    root: Path, *, listing: Iterable[str]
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
    path = Path(str(found.locate_file("")))
    return value(await threaded(path.resolve))


def _applies(edge: Requires) -> bool:
    match edge.marker:
        case None:
            return True
        case marker:
            return _evaluated(marker)


def _evaluated(marker: str) -> bool:
    evaluated = _evaluate_marker(marker)
    if isinstance(evaluated, Err):
        raise LockMarkerError(marker) from evaluated.error
    return evaluated.value


@catching(InvalidMarker, UndefinedComparison, UndefinedEnvironmentName)
def _evaluate_marker(marker: str) -> bool:
    return Marker(marker).evaluate(NO_EXTRA)


def applying(graph: LockGraph) -> LockGraph:
    return LockGraph(
        roots=graph.roots,
        requires=FrozenList(filter(_applies, graph.requires)),
    )
