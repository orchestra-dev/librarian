from secrets import token_hex
from typing import Final, final
lazy from collections.abc import Callable, Iterable
lazy from pathlib import Path

from std.codec import Json
from std.collections import FrozenList
from std.files import file_stat, read, write
from std.record import record
from std.result import Err, Ok, raised

from librarian.core.receipts import (
    Contribution,
    Coverage,
    Receipt,
    Refused,
    Started,
    combined,
)
from librarian.shell.infrastructure.shared.files import waiting
from librarian.shell.runtime import run
lazy from librarian.core.receipts import Checkout, Step

RECEIPT: Final = Json(Receipt)
CONTRIBUTION: Final = Json(Contribution)


@final
@record
class Journal:
    folder: Path
    run: str

    def _path(self, step: Step) -> Path:
        return self.folder / f"executed-{step.identity()}.json"

    def record(self, step: Step, *, coverage: Coverage) -> None:
        group = Contribution(run=self.run, step=step, coverage=coverage)
        saved = (
            group >> write(CONTRIBUTION, mode="exclusive") >> self._path(step)
        )
        raised(saved > run)

    def _read(self, step: Step) -> Contribution | None:
        match self._path(step) >> read(CONTRIBUTION) > run:
            case Ok(group) if (
                self.run and group.run == self.run and group.step == step
            ):
                return group
            case _:
                return None

    def collect(self, steps: Iterable[Step]) -> Coverage | Refused:
        selected = FrozenList(steps)
        valid = FrozenList(
            group
            for step in selected
            if (group := self._read(step)) is not None
        )
        return (
            combined(valid)
            if len(valid) == len(selected)
            else Refused.INCOMPLETE
        )


@final
@record
class Ledger:
    current: Path
    receipt: Path

    def _lock(self) -> Path:
        return self.current.with_name(f"{self.current.name}.lock")

    def start(self) -> str:
        name = token_hex(16)
        with waiting(self._lock()):
            raised(name >> write(str, mode="replace") >> self.current > run)
        return name

    def finish(
        self,
        started: Started,
        *,
        checkout: Callable[[], Checkout | None],
        coverage: Coverage | Refused,
    ) -> Receipt | Refused:
        with waiting(self._lock()):
            if self._current() != started.run:
                return Refused.SUPERSEDED
            match coverage:
                case Refused():
                    return coverage
                case _:
                    pass
            if started.checkout != checkout():
                return Refused.CHANGED
            proof = Receipt(
                run=started.run,
                checkout=started.checkout,
                coverage=coverage,
            )
            if previous := self.latest():
                return previous if previous == proof else Refused.SUPERSEDED
            raised(
                proof >> write(RECEIPT, mode="replace") >> self.receipt > run
            )
        return proof

    def _current(self) -> str | None:
        match self.current >> read(str) > run:
            case Ok(name):
                return name
            case _:
                return None

    def absent(self) -> bool:
        match self.current >> file_stat(follow_symlinks=False) > run:
            case Err(FileNotFoundError()):
                return True
            case _:
                return False

    def latest(self) -> Receipt | None:
        match self.receipt >> read(RECEIPT) > run:
            case Ok(proof) if proof.run and self._current() == proof.run:
                return proof
            case _:
                return None
