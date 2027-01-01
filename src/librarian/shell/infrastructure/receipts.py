from secrets import token_hex
from typing import Final, final
lazy from collections.abc import Iterable
lazy from pathlib import Path

from std.codec import Json
from std.collections import FrozenList
from std.effect import collected, do
from std.files import exclusive, file_stat, locked, optional, read, write
from std.record import record
from std.result import Ok
from std.schema import Malformed
lazy from std.effect import Effect, Steps
lazy from std.files import Held

from librarian.core.receipts import (
    Contribution,
    Coverage,
    Receipt,
    Refused,
    Started,
    combined,
)
lazy from librarian.core.receipts import Checkout, Step

RECEIPT: Final = Json(Receipt)
CONTRIBUTION: Final = Json(Contribution)

type Unsaved = OSError | Malformed


@final
@record
class Journal:
    folder: Path
    run: str

    def _path(self, step: Step) -> Path:
        return self.folder / f"executed-{step.identity()}.json"

    def record(
        self,
        step: Step,
        *,
        coverage: Coverage,
    ) -> Effect[None, Unsaved]:
        group = Contribution(run=self.run, step=step, coverage=coverage)
        return (
            Ok(group)
            >> write(CONTRIBUTION, mode="exclusive")
            >> self._path(step)
        )

    @do
    def _read(self, step: Step) -> Steps[Contribution | None, OSError]:
        found = self._path(step) >> optional(read(CONTRIBUTION))
        group = yield from (found.on(Malformed) | Ok(None))
        if group and self.run and group.run == self.run and group.step == step:
            return group
        return None

    @do
    def collect(
        self,
        steps: Iterable[Step],
    ) -> Steps[Coverage | Refused, OSError]:
        selected = FrozenList(steps)
        found = yield from collected(self._read(step) for step in selected)
        valid = FrozenList(group for group in found if group is not None)
        if len(valid) == len(selected):
            return combined(valid)
        return Refused.INCOMPLETE


@final
@record
class Ledger:
    current: Path
    receipt: Path

    def _guarded[T, E](
        self,
        work: Effect[T, E],
    ) -> Effect[T, E | Held | OSError]:
        lock = self.current.with_name(f"{self.current.name}.lock")
        return locked[lock >> exclusive()](work)

    @do
    def _started(self) -> Steps[str, Unsaved]:
        name = token_hex(16)
        yield from (Ok(name) >> write(str, mode="replace") >> self.current)
        return name

    def start(self) -> Effect[str, Unsaved | Held]:
        return self._guarded(self._started())

    def _current(self) -> Effect[str | None, OSError]:
        return (self.current >> optional(read(str))).on(Malformed) | Ok(None)

    def absent(self) -> Effect[bool, OSError]:
        found = self.current >> optional(file_stat(follow_symlinks=False))
        return found >> _missing

    @do
    def latest(self) -> Steps[Receipt | None, OSError]:
        found = self.receipt >> optional(read(RECEIPT))
        proof = yield from (found.on(Malformed) | Ok(None))
        if proof is None or not proof.run:
            return None
        current = yield from self._current()
        return proof if current == proof.run else None

    @do
    def _finished(
        self,
        started: Started,
        *,
        checkout: Effect[Checkout | None],
        coverage: Coverage | Refused,
    ) -> Steps[Receipt | Refused, Unsaved]:
        current = yield from self._current()
        if current != started.run:
            return Refused.SUPERSEDED
        match coverage:
            case Refused():
                return coverage
            case _:
                pass
        now = yield from checkout
        if started.checkout != now:
            return Refused.CHANGED
        proof = Receipt(
            run=started.run, checkout=started.checkout, coverage=coverage
        )
        if previous := (yield from self.latest()):
            return previous if previous == proof else Refused.SUPERSEDED
        yield from (Ok(proof) >> write(RECEIPT, mode="replace") >> self.receipt)
        return proof

    def finish(
        self,
        started: Started,
        *,
        checkout: Effect[Checkout | None],
        coverage: Coverage | Refused,
    ) -> Effect[Receipt | Refused, Unsaved | Held]:
        return self._guarded(
            self._finished(started, checkout=checkout, coverage=coverage)
        )


def _missing(found: object) -> bool:
    return found is None
