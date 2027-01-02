from typing import Protocol, final
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenOrderedDict, FrozenOrderedSet
from std.record import record, stateful
lazy from pygit2 import Repository
lazy from std.collections import OrderedMapping, OrderedSet

from librarian.shell.infrastructure.notes import proofs, store
from librarian.shell.infrastructure.notes.data import outcome_oid
from librarian.shell.infrastructure.notes.transport import SnapshotRemote
from librarian.shell.outcome_scope import OUTCOME_REVISION, OUTCOME_SCOPE
lazy from librarian.core.keys import Key
lazy from librarian.core.observations import Refused, Synced
lazy from librarian.core.outcomes import Noted, Outcome, OutcomeValues
lazy from librarian.shell.outcome_publication import publish, retire
lazy from librarian.shell.outcome_request import Publication
lazy from librarian.shell.process_environment import (
    EnvironmentVariables,
    ProcessEnvironment,
)


class OutcomeStore(Protocol):
    def put(self, observed: OutcomeValues) -> None: ...

    def reject_reads(self, keys: Iterable[Key]) -> None: ...

    def rejected_reads(self, keys: Iterable[Key]) -> OrderedSet[Key]: ...

    def noted(
        self,
        keys: Iterable[Key],
    ) -> OrderedMapping[Key, Noted | None]: ...


class VerificationSnapshot(Protocol):
    @property
    def versions(self) -> OrderedMapping[str, str]: ...

    def proof(self) -> str | None: ...

    def publish(self, message: str) -> bool: ...


def outcomes_at(
    repository: Repository,
    *,
    environment: EnvironmentVariables,
) -> OutcomeStore:
    return store.outcomes_at(repository, environment=environment)


def private_outcomes(repository: Repository, *, name: str) -> OutcomeStore:
    return store.Outcomes.private(repository, name=name)


def local_outcomes(repository: Repository) -> Iterator[Outcome]:
    return (seen.outcome for seen in store.local_observations(repository))


def has_staged_outcomes(
    repository: Repository,
    *,
    revision: str,
    environment: EnvironmentVariables,
) -> bool:
    return (
        store.staged_tip(
            repository, revision=outcome_oid(revision), environment=environment
        )
        is not None
    )


@final
@record
class PublicationState:
    main: str | None


@final
@stateful
class Results:
    repository: Repository
    environment: ProcessEnvironment
    remote: str = "origin"

    def fetch(self) -> Synced | Refused:
        return store.fetched(
            self.repository,
            kinds=store.KINDS,
            remote=self.remote,
            environment=self.environment,
        )

    def fetch_runs(self) -> Synced | Refused:
        unscoped = FrozenOrderedDict.of_pairs(
            (name, value)
            for name, value in self.environment.items()
            if name not in {OUTCOME_SCOPE, OUTCOME_REVISION}
        )
        return store.fetched(
            self.repository,
            kinds=(store.RUNS,),
            remote=self.remote,
            environment=unscoped,
        )

    def sync(self) -> Synced | Refused:
        return store.sync(
            self.repository,
            kinds=store.KINDS,
            remote=self.remote,
            environment=self.environment,
        )

    def _remote(self) -> SnapshotRemote:
        return SnapshotRemote(
            repository=self.repository,
            remote=self.remote,
            environment=self.environment,
        )

    def publication_state(self) -> PublicationState | None:
        scoped, main = self._remote().publication_state()
        if not scoped:
            return None
        return PublicationState(main=str(main) if main is not None else None)

    def pull_requests(self) -> OrderedSet[int]:
        remote = self._remote()
        return FrozenOrderedSet.of(remote.pull_requests())

    def snapshot(
        self,
        *,
        number: int,
        channel: str,
        slot: int,
    ) -> VerificationSnapshot | None:
        return proofs.snapshot(
            self._remote(), number=number, channel=channel, slot=slot
        )

    def publish(self, request: Publication) -> bool:
        return publish(self._remote(), request=request)

    def retire(self, *, number: int) -> bool:
        return retire(self._remote(), number=number)

    def prune_runs(self, *, before: int) -> Synced | Refused:
        return store.prune_runs(self._remote(), before=before)
