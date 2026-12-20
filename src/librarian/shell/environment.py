from importlib import metadata
from pathlib import Path
from typing import Final, final
lazy from collections.abc import Iterable

from packaging.markers import (
    InvalidMarker,
    Marker,
    UndefinedComparison,
    UndefinedEnvironmentName,
)
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)
from std.record import record
from std.result import Err, catching

from librarian.core.dependencies import (
    LockGraph,
    Requires,
    reinstalled,
)
from librarian.core.digests import Digest, chunks_digest, source_chunks
from librarian.core.keys import unlocked
from librarian.core.lockfiles import (
    NO_TOP_LEVEL,
    Distribution,
    DistributionFile,
    Environment,
    PluginRole,
    module_distributions,
    pytest_plugins,
)
from librarian.shell.file_reads import read_all
from librarian.shell.installations import venv_listing
from librarian.shell.manifests import read_lock, read_lock_graph
lazy from librarian.core.dependencies import Installed, Locked, Reinstalled
lazy from librarian.core.keys import Lock, Unlocked
lazy from librarian.core.settings import ConfigValue

VENV: Final = ".venv"
DISTRIBUTION_METADATA: Final = FrozenList((
    "METADATA",
    "RECORD",
    "top_level.txt",
    "entry_points.txt",
    "PKG-INFO",
    "installed-files.txt",
    "SOURCES.txt",
))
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


def dist_infos(root: Path) -> OrderedSequence[str]:
    return FrozenList(f"{VENV}/{each}" for each in venv_listing(root / VENV))


def environment_digest(root: Path, *, listing: Iterable[str]) -> Digest:
    paths = FrozenList(
        f"{folder}/{name}"
        for folder in listing
        for name in DISTRIBUTION_METADATA
    )
    contents = read_all(root, paths)
    return chunks_digest(
        chunk
        for path in paths
        for chunk in source_chunks(path, data=contents.get(path))
    )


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


@final
@record
class ProjectLock:
    versions: Lock
    sources: FrozenList[Locked]
    graph: LockGraph

    @classmethod
    def of(cls, config: ConfigValue | None, *, versions: Lock) -> ProjectLock:
        return cls(
            versions=versions,
            sources=read_lock(config),
            graph=applying(read_lock_graph(config)),
        )

    def refused(
        self, packages: OrderedSequence[Installed]
    ) -> Unlocked | Reinstalled | None:
        return unlocked(
            packages, lock=self.versions, applying=self.graph
        ) or reinstalled(packages, locked=self.sources)
