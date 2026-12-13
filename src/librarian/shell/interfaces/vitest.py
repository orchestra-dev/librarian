from hashlib import sha256
from pathlib import Path
from typing import Final, final
lazy from collections.abc import Iterable

from pydantic import TypeAdapter
from std.collections import FrozenList, FrozenOrderedSet
from std.record import record

from librarian.core.symbols import TOPLEVEL
from librarian.shell.application import (
    MODULE_CODE,
    CaseRun,
    Librarian,
    ModuleRun,
    SessionRuns,
    recorded,
    share_run,
)
from librarian.shell.wire import Listed
lazy from librarian.core.recordings import Unrecorded

SETUP: Final = Path(__file__).with_name("vitest_setup.mjs")
RUNS_ENV: Final = "LIBRARIAN_VITEST_RUNS"
FIRST_LINE: Final = 1


@final
@record
class WireStart:
    file: str
    line: int | None


@final
@record
class WireCase:
    file: str
    test: str | None
    starts: Listed[WireStart]


CASE: Final = TypeAdapter(WireCase)


@final
@record
class Started:
    co_filename: str
    co_name: str
    co_firstlineno: int


def _started(start: WireStart) -> Started:
    match start.line:
        case None:
            return Started(
                co_filename=start.file,
                co_name=MODULE_CODE,
                co_firstlineno=FIRST_LINE,
            )
        case line:
            return Started(
                co_filename=start.file, co_name="", co_firstlineno=line
            )


def _codes(case: WireCase) -> FrozenList[Started]:
    return FrozenList(map(_started, case.starts))


def _module(case: WireCase) -> ModuleRun:
    return ModuleRun(
        path=Path(case.file), codes=_codes(case), opened=FrozenOrderedSet()
    )


def _case(case: WireCase, *, name: str) -> CaseRun:
    return CaseRun(
        path=Path(case.file),
        test=str(TOPLEVEL),
        case=name,
        codes=_codes(case),
        opened=FrozenOrderedSet(),
    )


def _session_runs(lines: Iterable[str]) -> SessionRuns:
    cases = FrozenList(
        CASE.validate_json(line) for line in lines if line.strip()
    )
    return SessionRuns(
        modules=FrozenList(
            _module(each) for each in cases if each.test is None
        ),
        cases=FrozenList(
            _case(each, name=name)
            for each in cases
            if (name := each.test) is not None
        ),
    )


def record_vitest(
    librarian: Librarian, *, runs: Path
) -> FrozenList[Unrecorded]:
    text = runs.read_text(encoding="utf-8")
    run = sha256(text.encode()).hexdigest()
    found = recorded(librarian, runs=_session_runs(text.splitlines()))
    librarian.graph.record(run, recordings=found.recordings)
    share_run(librarian, run=run)
    return found.unrecorded
