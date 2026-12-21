from typing import Final, final
lazy from collections.abc import Callable, Iterable
lazy from pathlib import Path

from std.codec import Json
from std.collections import FrozenList
from std.files import file_stat, read, write
from std.record import record
from std.result import Err, Ok, raised
lazy from std.collections import OrderedSequence

from librarian.core.receipts import (
    Contribution,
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

    def record(self, step: Step, *, executions: Iterable[str]) -> None:
        group = Contribution(
            run=self.run, step=step, executions=FrozenList(executions)
        )
        saved = (
            group >> write(CONTRIBUTION, mode="exclusive") >> self._path(step)
        )
        raised(run(saved))

    def _read(self, step: Step) -> Contribution | None:
        match run(self._path(step) >> read(CONTRIBUTION)):
            case Ok(group) if (
                self.run and group.run == self.run and group.step == step
            ):
                return group
            case _:
                return None

    def collect(self, steps: Iterable[Step]) -> FrozenList[str] | Refused:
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

    def start(self, name: str) -> None:
        with waiting(self._lock()):
            previous = self._receipt()
            if (
                not name
                or self._current() == name
                or (previous is not None and previous.run == name)
            ):
                message = "each run needs a distinct nonempty name"
                raise ValueError(message)
            raised(run(name >> write(str, mode="replace") >> self.current))

    def finish(
        self,
        started: Started,
        *,
        checkout: Callable[[], Checkout | None],
        executions: OrderedSequence[str] | Refused,
    ) -> Receipt | Refused:
        with waiting(self._lock()):
            if self._current() != started.run:
                return Refused.SUPERSEDED
            if isinstance(executions, Refused):
                return executions
            if started.checkout != checkout():
                return Refused.CHANGED
            proof = Receipt(
                run=started.run,
                checkout=started.checkout,
                executions=FrozenList(executions),
            )
            if previous := self.latest():
                return previous if previous == proof else Refused.SUPERSEDED
            raised(run(proof >> write(RECEIPT, mode="replace") >> self.receipt))
        return proof

    def _current(self) -> str | None:
        match run(self.current >> read(str)):
            case Ok(name):
                return name
            case _:
                return None

    def absent(self) -> bool:
        match run(self.current >> file_stat(follow_symlinks=False)):
            case Err(FileNotFoundError()):
                return True
            case _:
                return False

    def latest(self) -> Receipt | None:
        proof = self._receipt()
        return (
            proof
            if proof is not None and proof.run == self._current()
            else None
        )

    def _receipt(self) -> Receipt | None:
        match run(self.receipt >> read(RECEIPT)):
            case Ok(proof) if proof.run:
                return proof
            case _:
                return None
