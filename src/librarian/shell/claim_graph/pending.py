from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from threading import Lock
from typing import Final, final
lazy from collections.abc import Callable, Generator
lazy from contextlib import ExitStack
lazy from pathlib import Path

from std.collections import FrozenOrderedDict
from std.effect import Steps, do
from std.record import record
from std.result import Ok
lazy from std.effect import Effect

from librarian.core.collection import fixture_config
from librarian.core.graph import NO_INDEX
from librarian.core.languages import spec_for
from librarian.core.resync import SyncedFilePath
from librarian.shell.graph_nodes import project_parses, sharing_parses
from librarian.shell.index_progress import check_request, report
from librarian.shell.infrastructure.shared.files import LOCK_POLL_SECONDS
lazy from librarian.core.collection import PytestDiscovery
lazy from librarian.core.digests import Digest
lazy from librarian.core.resync import Synced
lazy from librarian.core.sync import WorktreeStatus
lazy from librarian.shell.claim_graph.sources import ClaimSources
lazy from librarian.shell.infrastructure.graph import GraphStore, PinnedGraph


@final
@record
class _Source:
    common: Path
    commit: str
    parser: Digest
    fixtures: Digest
    files: FrozenOrderedDict[SyncedFilePath, Digest]

    def matches(self, root: Synced) -> bool:
        return (
            root.index == NO_INDEX
            and root.projection is not None
            and not root.resolutions
            and root.parser == self.parser
            and root.fixture_config == self.fixtures
            and root.files == self.files
        )


@final
@record
class _Saved:
    store: GraphStore
    projection: Digest
    stamp: str


@final
class _PendingGraph:
    def __init__(self, source: _Source) -> None:
        self.source: Final = source
        self.lock: Final = Lock()
        self.saved: _Saved | None = None

    def remember(self, store: GraphStore, *, root: Synced) -> None:
        if (
            root.projection is not None
            and self.source.matches(root)
            and (stamp := store.snapshot_stamp()) is not None
        ):
            self.saved = _Saved(
                store=store, projection=root.projection, stamp=stamp
            )

    def read(
        self,
        session: ExitStack,
        *,
        parser: Digest | None,
    ) -> PinnedGraph | None:
        saved = self.saved
        if saved is None:
            return None
        match saved.store.read_snapshot(session, stamp=saved.stamp):
            case Ok(graph) if graph is not None and (
                graph.root.projection == saved.projection
                and self.source.matches(graph.root)
                and parser == self.source.parser
            ):
                report("Using the matching source graph from a linked worktree")
                return graph
            case _:
                self.saved = None
                return None


type PendingGraphs = Callable[[_Source], _PendingGraph]
_PENDING: Final = ContextVar[PendingGraphs | None](
    "pending_claim_graphs", default=None
)


@contextmanager
def project_graphs() -> Generator[None]:
    slots = lru_cache(maxsize=2)(_PendingGraph)
    lock = Lock()

    def shared(source: _Source) -> _PendingGraph:
        with lock:
            return slots(source)

    with project_parses(), _PENDING.set(shared):
        yield


@do
def _in_project[T, E](
    work: Effect[T, E],
    *,
    graphs: PendingGraphs | None,
) -> Steps[T, E]:
    _ = _PENDING.set(graphs)
    done = yield from work
    return done


def in_project[T, E](work: Effect[T, E]) -> Effect[T, E]:
    return _in_project(sharing_parses(work), graphs=_PENDING.get())


@contextmanager
def pending_graph(
    shared: ClaimSources | None,
    *,
    status: WorktreeStatus,
    collection: PytestDiscovery,
    parser: Digest | None,
) -> Generator[_PendingGraph | None]:
    match _PENDING.get(), shared:
        case project, available if (
            project is not None and available is not None and parser is not None
        ):
            pass
        case _:
            yield None
            return
    source = _Source(
        common=available.path,
        commit=available.commit,
        parser=parser,
        fixtures=fixture_config(collection),
        files=FrozenOrderedDict.of_pairs(
            (SyncedFilePath(path), digest)
            for path, digest in status.unchanged.items()
            if spec_for(path) is not None
        ),
    )
    selected = project(source)
    if selected.lock.locked():
        report("Waiting for the matching source graph in this project")
    while not selected.lock.acquire(timeout=LOCK_POLL_SECONDS):
        check_request()
    try:
        check_request()
        yield selected
    finally:
        selected.lock.release()
