lazy from collections.abc import Iterable

from std.result import raised
from std.runtime import run
lazy from pygit2 import Repository

from librarian.shell.infrastructure.notes import store
lazy from librarian.core.observations import Kind, Refused, Synced
lazy from librarian.shell.infrastructure.notes.transport import (
    ReplaceRefs,
    SnapshotRemote,
)
lazy from librarian.shell.process_environment import ProcessEnvironment


def sync(
    repository: Repository,
    *,
    kinds: Iterable[Kind],
    remote: str,
    environment: ProcessEnvironment,
    replacing: ReplaceRefs | None = None,
) -> Synced | Refused:
    syncing = store.sync(
        repository,
        kinds=kinds,
        remote=remote,
        environment=environment,
        replacing=replacing,
    )
    return raised(syncing > run)


def fetched(
    repository: Repository,
    *,
    kinds: Iterable[Kind],
    remote: str,
    environment: ProcessEnvironment,
) -> Synced | Refused:
    fetching = store.fetched(
        repository, kinds=kinds, remote=remote, environment=environment
    )
    return raised(fetching > run)


def prune_runs(remote: SnapshotRemote, *, before: int) -> Synced | Refused:
    return raised(store.prune_runs(remote, before=before) > run)
