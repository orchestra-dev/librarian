from functools import lru_cache
from json import dumps
from typing import Final, final
lazy from collections.abc import Iterator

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
from librarian.core.digests import (
    Digest,
    chunks_digest,
    content_digest,
    source_chunks,
)
from librarian.core.keys import unlocked
from librarian.core.lockfiles import (
    Distribution,
    Environment,
    NoTopLevel,
    module_distributions,
    pytest_plugins,
)
lazy from librarian.core.dependencies import Installed, Locked, Reinstalled
lazy from librarian.core.keys import Lock, Unlocked
lazy from librarian.shell.manifests import Lockfile

VENV: Final = ".venv"
NO_EXTRA: Final = FrozenOrderedDict[str, str](("extra", ""))


@final
class LockMarkerError(ValueError):
    def __init__(self, marker: str) -> None:
        super().__init__(
            f"the lock holds a marker that does not evaluate: {marker}"
        )


@lru_cache(maxsize=512)
def _provider_digest(distribution: Distribution) -> Digest:
    names = distribution.top_level
    data = dumps((
        distribution.name,
        None if isinstance(names, NoTopLevel) else names,
        distribution.files,
        distribution.plugin.name,
    ))
    return content_digest(data.encode())


@final
@record
class Providers:
    distributions: FrozenOrderedDict[str, Distribution]

    def listing(self) -> Iterator[str]:
        return (f"{VENV}/{each}" for each in self.distributions)

    def digest(self) -> Digest:
        return chunks_digest(
            chunk
            for name, distribution in self.distributions.items()
            for chunk in source_chunks(
                name, data=_provider_digest(distribution).encode()
            )
        )

    def environment(self) -> Environment:
        distributions = self.distributions.values()
        return Environment(
            listing=FrozenList.of(self.listing()),
            modules=module_distributions(distributions),
            plugins=FrozenOrderedSet.of(pytest_plugins(distributions)),
        )


def _applies(edge: Requires) -> bool:
    match edge.marker:
        case None:
            return True
        case marker:
            return _evaluated(marker)


def _evaluated(marker: str) -> bool:
    evaluated = _evaluate_marker(marker)
    match evaluated:
        case Err():
            raise LockMarkerError(marker) from evaluated.error
        case _:
            pass
    return evaluated.value


@catching(InvalidMarker, UndefinedComparison, UndefinedEnvironmentName)
def _evaluate_marker(marker: str) -> bool:
    return Marker(marker).evaluate(NO_EXTRA)


def applying(graph: LockGraph) -> LockGraph:
    return LockGraph(
        roots=graph.roots,
        requires=FrozenList.of(filter(_applies, graph.requires)),
    )


@final
@record
class ProjectLock:
    versions: Lock
    sources: FrozenList[Locked]
    graph: LockGraph

    @classmethod
    def of(cls, config: Lockfile, *, versions: Lock) -> ProjectLock:
        return cls(
            versions=versions,
            sources=config.sources,
            graph=applying(config.graph),
        )

    def refused(
        self,
        packages: OrderedSequence[Installed],
    ) -> Unlocked | Reinstalled | None:
        return unlocked(
            packages, lock=self.versions, applying=self.graph
        ) or reinstalled(packages, locked=self.sources)
