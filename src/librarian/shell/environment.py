from importlib import metadata
from pathlib import Path
from typing import Final, TypedDict, final
lazy from collections.abc import Sequence

from packaging.markers import (
    InvalidMarker,
    Marker,
    UndefinedComparison,
    UndefinedEnvironmentName,
)
from std.collections import FrozenList, FrozenOrderedDict
from std.decode import decoded_json
from std.result import Ok
from std.schema import JsonValue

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
    Distribution,
    Environment,
    distribution_name,
    module_distributions,
    pytest_plugins,
)

VENV: Final = ".venv"
DIST_INFO: Final = "lib/python*/site-packages/*.dist-info"
PYTEST_PLUGINS: Final = "pytest11"
NO_EXTRA: Final = FrozenOrderedDict[str, str]((("extra", ""),))
DIRECT_URL: Final = "direct_url.json"
FILE_URL: Final = "file:"


class VcsInfo(TypedDict, total=False, extra_items=JsonValue):
    commit_id: str


class DirectUrl(TypedDict, total=False, extra_items=JsonValue):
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
        top_level=FrozenList(names.splitlines()) if names is not None else None,
        files=FrozenList(str(path) for path in found.files or ()),
        plugin=bool(found.entry_points.select(group=PYTEST_PLUGINS)),
    )


def venv_listing(venv: Path) -> FrozenList[str]:
    return FrozenList(
        sorted(str(found.relative_to(venv)) for found in venv.glob(DIST_INFO))
    )


def dist_infos(root: Path) -> FrozenList[str]:
    return FrozenList(f"{VENV}/{each}" for each in venv_listing(root / VENV))


def environment(root: Path, *, listing: Sequence[str]) -> Environment:
    distributions = FrozenList(
        _installed(metadata.PathDistribution(root / found)) for found in listing
    )
    return Environment(
        listing=FrozenList(listing),
        modules=module_distributions(distributions),
        plugins=pytest_plugins(distributions),
    )


def _source(found: metadata.PathDistribution) -> Source:
    match found.read_text(DIRECT_URL):
        case None:
            return Registry()
        case text:
            match decoded_json(text, DirectUrl):
                case Ok({"vcs_info": {"commit_id": commit}}):
                    return Git(commit=commit)
                case Ok({"url": url}) if url.startswith(FILE_URL):
                    return Local()
                case _:
                    return Registry()


def _located(found: metadata.PathDistribution) -> Installed:
    return Installed(
        name=distribution_name(found.name),
        version=found.version,
        location=str(Path(str(found.locate_file(""))).resolve()),
        files=FrozenList(str(path) for path in found.files or ()),
        source=_source(found),
    )


def installed(root: Path, *, listing: Sequence[str]) -> FrozenList[Installed]:
    return FrozenList(
        _located(metadata.PathDistribution(root / found)) for found in listing
    )


def _applies(edge: Requires) -> bool:
    match edge.marker:
        case None:
            return True
        case marker:
            return _evaluated(marker)


def _evaluated(marker: str) -> bool:
    try:
        return Marker(marker).evaluate(NO_EXTRA)
    except (
        InvalidMarker,
        UndefinedComparison,
        UndefinedEnvironmentName,
    ) as failed:
        raise LockMarkerError(marker) from failed


def applying(graph: LockGraph) -> LockGraph:
    return LockGraph(
        roots=graph.roots,
        requires=FrozenList(filter(_applies, graph.requires)),
    )
