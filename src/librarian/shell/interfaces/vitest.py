from hashlib import sha256
from pathlib import Path
from typing import Final, TypedDict, final
lazy from collections.abc import Iterable, Sequence

from pydantic import TypeAdapter
from std.collections import FrozenList, FrozenOrderedSet
from std.record import record

from librarian.core.symbols import TOPLEVEL
from librarian.shell.application import (
    MODULE_CODE,
    CaseRun,
    Librarian,
    record_run,
    recorded,
    share_run,
)

SETUP: Final = Path(__file__).with_name("vitest_setup.mjs")
RUNS_ENV: Final = "LIBRARIAN_VITEST_RUNS"
FIRST_LINE: Final = 1


class WireStart(TypedDict):
    file: str
    line: int | None


class WireCase(TypedDict):
    file: str
    test: str | None
    starts: Sequence[WireStart]


CASE: Final = TypeAdapter(WireCase)


@final
@record
class Started:
    co_filename: str
    co_name: str
    co_firstlineno: int


def _started(start: WireStart) -> Started:
    match start["line"]:
        case None:
            return Started(
                co_filename=start["file"],
                co_name=MODULE_CODE,
                co_firstlineno=FIRST_LINE,
            )
        case line:
            return Started(
                co_filename=start["file"], co_name="", co_firstlineno=line
            )


def _run(case: WireCase) -> CaseRun:
    return CaseRun(
        path=Path(case["file"]),
        test=str(TOPLEVEL),
        case=case["test"],
        codes=FrozenList(map(_started, case["starts"])),
        opened=FrozenOrderedSet(),
    )


def _case_runs(lines: Iterable[str]) -> FrozenList[CaseRun]:
    return FrozenList(
        _run(CASE.validate_json(line)) for line in lines if line.strip()
    )


def record_vitest(librarian: Librarian, *, runs: Path) -> None:
    text = runs.read_text(encoding="utf-8")
    found = _case_runs(text.splitlines())
    run = sha256(text.encode()).hexdigest()
    record_run(librarian, run=run, recordings=recorded(librarian, runs=found))
    share_run(librarian, run=run)
