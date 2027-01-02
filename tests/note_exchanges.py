lazy from collections.abc import Iterable

from std.result import raised
from std.runtime import run
lazy from pygit2 import Repository
lazy from std.collections import OrderedMapping

from librarian.shell.infrastructure.notes import store
lazy from librarian.core.observations import Kind, Refused, Synced


def sync(
    repository: Repository,
    *,
    kinds: Iterable[Kind],
    remote: str,
    environment: OrderedMapping[str, str],
) -> Synced | Refused:
    syncing = store.sync(
        repository,
        kinds=kinds,
        remote=remote,
        environment=environment,
    )
    return raised(syncing > run)


def fetched(
    repository: Repository,
    *,
    kinds: Iterable[Kind],
    remote: str,
    environment: OrderedMapping[str, str],
) -> Synced | Refused:
    fetching = store.fetched(
        repository, kinds=kinds, remote=remote, environment=environment
    )
    return raised(fetching > run)
