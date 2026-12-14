from importlib import metadata
from pathlib import Path
from typing import Final, final
lazy from collections.abc import Sequence

from packaging.markers import (
    InvalidMarker,
    Marker,
    UndefinedComparison,
    UndefinedEnvironmentName,
)
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.dependencies import Installed, LockGraph, Requires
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


def dist_infos(root: Path) -> FrozenList[str]:
    return FrozenList(
        sorted(
            str(found.relative_to(root))
            for found in (root / VENV).glob(DIST_INFO)
        )
    )


def environment(root: Path, *, listing: Sequence[str]) -> Environment:
    distributions = FrozenList(
        _installed(metadata.PathDistribution(root / found)) for found in listing
    )
    return Environment(
        listing=FrozenList(listing),
        modules=module_distributions(distributions),
        plugins=pytest_plugins(distributions),
    )


def _located(found: metadata.PathDistribution) -> Installed:
    return Installed(
        name=distribution_name(found.name),
        version=found.version,
        location=str(Path(str(found.locate_file(""))).resolve()),
        files=FrozenList(str(path) for path in found.files or ()),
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
