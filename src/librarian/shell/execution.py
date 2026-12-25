from contextlib import ExitStack, contextmanager
from dataclasses import field
from functools import partial
from time import sleep
from typing import Final, final
lazy from collections.abc import Callable, Generator, Iterable, Iterator
lazy from pathlib import Path

from std.collections import FrozenOrderedDict, FrozenOrderedSet
from std.record import stateful
lazy from std.collections import (
    OrderedMapping,
    OrderedSequence,
    OrderedSet,
)

from librarian.core.receipts import Started
from librarian.shell.infrastructure import workers
from librarian.shell.infrastructure.index.commands import (
    SharedInstalls,
    indexer_cache,
)
from librarian.shell.infrastructure.receipts import Journal, Ledger
lazy from librarian.core.receipts import (
    Checkout,
    Coverage,
    Receipt,
    Refused,
    Step,
)
lazy from librarian.core.scip import IndexerPin
lazy from librarian.shell.process_environment import EnvironmentVariables


def indexer_directory(
    spec: IndexerPin,
    *,
    environment: EnvironmentVariables,
) -> Path:
    return SharedInstalls(path=indexer_cache(environment)).directory(spec)


@final
@stateful
class Output:
    write: Callable[[str], object]
    tell: Callable[[str], object]


type Task[P] = Callable[[P, Output], int]
NO_DEPENDENTS: Final = FrozenOrderedSet[str]()


def _redirect[P](
    write: workers.Write,
    tell: workers.Write,
    *,
    task: Task[P],
    stage: P,
) -> int:
    return task(stage, Output(write=write, tell=tell))


@final
@stateful
class Workers:
    folder: Path
    size: int = field(default_factory=workers.capacity)
    pause: Callable[[float], object] = sleep

    @property
    def _slots(self) -> workers.Slots:
        return workers.Slots(
            folder=self.folder, size=self.size, pause=self.pause
        )

    @contextmanager
    def expand(self) -> Generator[int]:
        with self._slots.expand() as count:
            yield count

    def _group[P](
        self,
        tasks: OrderedMapping[str, Task[P]],
        *,
        stage: P,
        output: Output,
    ) -> Iterator[tuple[str, int]]:
        if not tasks:
            return
        slots = self._slots
        if len(tasks) == 1:
            with slots.worker():
                for name, task in tasks.items():
                    yield (
                        name,
                        workers.invoked(
                            partial(_redirect, task=task, stage=stage),
                            write=output.write,
                            tell=output.tell,
                        ),
                    )
            return
        with ExitStack() as stack:
            started = FrozenOrderedDict(
                (
                    name,
                    workers.started(
                        partial(_redirect, task=task, stage=stage),
                        slots=slots,
                        stack=stack,
                    ),
                )
                for name, task in tasks.items()
            )
            for name, worker in started.items():
                yield name, worker.join(write=output.write, tell=output.tell)

    def _stage[P](
        self,
        tasks: OrderedMapping[str, Task[P]],
        *,
        stage: P,
        output: Output,
        last: OrderedSet[str],
    ) -> OrderedMapping[str, int]:
        statuses = FrozenOrderedDict(
            result
            for group in (
                FrozenOrderedDict(
                    (name, task)
                    for name, task in tasks.items()
                    if name not in last
                ),
                FrozenOrderedDict(
                    (name, task) for name, task in tasks.items() if name in last
                ),
            )
            for result in self._group(group, stage=stage, output=output)
        )
        return FrozenOrderedDict(
            (name, statuses.get(name, workers.UNFINISHED)) for name in tasks
        )

    def run[P](
        self,
        tasks: OrderedMapping[str, Task[P]],
        *,
        stages: OrderedSequence[P],
        output: Output,
        last: OrderedSet[str] = NO_DEPENDENTS,
    ) -> OrderedMapping[str, int]:
        for stage in stages:
            statuses = self._stage(tasks, stage=stage, output=output, last=last)
            if any(statuses.values()):
                return statuses
        return FrozenOrderedDict((name, 0) for name in tasks if stages)


@final
@stateful
class Runs:
    current: Path
    receipt: Path
    checkout: Callable[[], Checkout | None]

    @property
    def _ledger(self) -> Ledger:
        return Ledger(current=self.current, receipt=self.receipt)

    def start(self) -> Started | None:
        name = self._ledger.start()
        if checkout := self.checkout():
            return Started(run=name, checkout=checkout)
        return None

    def finish(
        self,
        started: Started,
        *,
        folder: Path,
        steps: Iterable[Step],
    ) -> Receipt | Refused:
        collected = Journal(folder=folder, run=started.run).collect(steps)
        return self._ledger.finish(
            started, checkout=self.checkout, coverage=collected
        )

    def _supplied(self, imported: Receipt | None) -> Receipt | None:
        if imported is None:
            return self._ledger.latest()
        return imported if self._ledger.absent() else None

    def accepted(self, *, imported: Receipt | None = None) -> Receipt | None:
        proof = self._supplied(imported)
        if proof is None or not proof.valid(self.checkout()):
            return None
        return proof if self._supplied(imported) == proof else None


def record(step: Step, *, run: str, folder: Path, coverage: Coverage) -> None:
    Journal(folder=folder, run=run).record(step, coverage=coverage)


def collect(
    folder: Path,
    *,
    run: str,
    steps: Iterable[Step],
) -> Coverage | Refused:
    return Journal(folder=folder, run=run).collect(steps)
