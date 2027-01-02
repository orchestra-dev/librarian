from contextlib import ExitStack, contextmanager
from enum import Enum, auto
from functools import partial
from time import sleep
from typing import Final, final
lazy from collections.abc import Callable, Generator, Iterable, Iterator
lazy from pathlib import Path

from std import blocking
from std.collections import FrozenOrderedDict, FrozenOrderedSet
from std.effect import do
from std.record import field, stateful
from std.result import raised
lazy from std.collections import (
    OrderedMapping,
    OrderedSequence,
    OrderedSet,
)
lazy from std.effect import Effect, Steps

from librarian.core.receipts import Started
from librarian.shell import runtime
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
lazy from librarian.shell.infrastructure.receipts import Unsaved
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


class Staging(Enum):
    IN_TURN = auto()
    TOGETHER = auto()


def _at[P](_: None, output: Output, /, *, task: Task[P], stage: P) -> int:
    return task(stage, output)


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

    def _group[K, P](
        self,
        tasks: OrderedMapping[K, Task[P]],
        *,
        stage: P,
        output: Output,
    ) -> Iterator[tuple[K, int]]:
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
            started = FrozenOrderedDict.of_pairs(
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
        statuses = FrozenOrderedDict.of_pairs(
            result
            for group in (
                FrozenOrderedDict.of_pairs(
                    (name, task)
                    for name, task in tasks.items()
                    if name not in last
                ),
                FrozenOrderedDict.of_pairs(
                    (name, task) for name, task in tasks.items() if name in last
                ),
            )
            for result in self._group(group, stage=stage, output=output)
        )
        return FrozenOrderedDict.of_pairs(
            (name, statuses.get(name, workers.UNFINISHED)) for name in tasks
        )

    def _together[P](
        self,
        tasks: OrderedMapping[str, Task[P]],
        *,
        stages: OrderedSequence[P],
        output: Output,
        last: OrderedSet[str],
    ) -> OrderedMapping[str, int]:
        every: FrozenOrderedDict[tuple[str, int], Task[None]] = (
            FrozenOrderedDict.of_pairs(
                ((name, number), partial(_at, task=task, stage=stage))
                for number, stage in enumerate(stages)
                for name, task in tasks.items()
            )
        )
        statuses = FrozenOrderedDict.of_pairs(
            result
            for group in (
                FrozenOrderedDict.of_pairs(
                    ((name, number), task)
                    for (name, number), task in every.items()
                    if name not in last
                ),
                FrozenOrderedDict.of_pairs(
                    ((name, number), task)
                    for (name, number), task in every.items()
                    if name in last
                ),
            )
            for result in self._group(group, stage=None, output=output)
        )
        return FrozenOrderedDict.of_pairs(
            (
                name,
                max(
                    statuses.get((name, number), workers.UNFINISHED)
                    for number, _ in enumerate(stages)
                ),
            )
            for name in tasks
            if stages
        )

    def run[P](
        self,
        tasks: OrderedMapping[str, Task[P]],
        *,
        stages: OrderedSequence[P],
        output: Output,
        last: OrderedSet[str] = NO_DEPENDENTS,
        staging: Staging = Staging.IN_TURN,
    ) -> OrderedMapping[str, int]:
        if staging is Staging.TOGETHER:
            return self._together(
                tasks, stages=stages, output=output, last=last
            )
        for stage in stages:
            statuses = self._stage(tasks, stage=stage, output=output, last=last)
            if any(statuses.values()):
                return statuses
        return FrozenOrderedDict.of_pairs((name, 0) for name in tasks if stages)


@final
@stateful
class Runs:
    current: Path
    receipt: Path
    checkout: Callable[[], Checkout | None]

    @property
    def _ledger(self) -> Ledger:
        return Ledger(current=self.current, receipt=self.receipt)

    @property
    def _checkout(self) -> Effect[Checkout | None]:
        return blocking.call(self.checkout)

    def start(self) -> Started | None:
        name = raised(self._ledger.start() > runtime.run)
        if checkout := self.checkout():
            return Started(run=name, checkout=checkout)
        return None

    @do
    def _finished(
        self,
        started: Started,
        *,
        folder: Path,
        steps: Iterable[Step],
    ) -> Steps[Receipt | Refused, Unsaved]:
        journal = Journal(folder=folder, run=started.run)
        coverage = yield from journal.collect(steps)
        proof = yield from self._ledger.finish(
            started, checkout=self._checkout, coverage=coverage
        )
        return proof

    def finish(
        self,
        started: Started,
        *,
        folder: Path,
        steps: Iterable[Step],
    ) -> Receipt | Refused:
        return raised(
            self._finished(started, folder=folder, steps=steps) > runtime.run
        )

    @do
    def _supplied(
        self,
        imported: Receipt | None,
    ) -> Steps[Receipt | None, OSError]:
        if imported is None:
            latest = yield from self._ledger.latest()
            return latest
        absent = yield from self._ledger.absent()
        return imported if absent else None

    @do
    def _accepted(
        self,
        imported: Receipt | None,
    ) -> Steps[Receipt | None, OSError]:
        proof = yield from self._supplied(imported)
        if proof is None:
            return None
        checkout = yield from self._checkout
        if not proof.valid(checkout):
            return None
        again = yield from self._supplied(imported)
        return proof if again == proof else None

    def accepted(self, *, imported: Receipt | None = None) -> Receipt | None:
        return raised(self._accepted(imported) > runtime.run)


def record(step: Step, *, run: str, folder: Path, coverage: Coverage) -> None:
    journal = Journal(folder=folder, run=run)
    _ = raised(journal.record(step, coverage=coverage) > runtime.run)


def collect(
    folder: Path,
    *,
    run: str,
    steps: Iterable[Step],
) -> Coverage | Refused:
    journal = Journal(folder=folder, run=run)
    return raised(journal.collect(steps) > runtime.run)
