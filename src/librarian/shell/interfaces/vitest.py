from hashlib import sha256
from pathlib import Path
from typing import Annotated, Final, Literal, assert_never, final
lazy from collections.abc import Iterable

from pydantic import Field, TypeAdapter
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

SETUP: Final = Path(__file__).with_name("vitest_recorder") / "setup.ts"
RUNS_ENV: Final = "LIBRARIAN_VITEST_RUNS"
FIRST_LINE: Final = 1


@final
@record
class WireModuleStart:
    kind: Literal["module"]
    file: str


@final
@record
class WireFunctionStart:
    kind: Literal["function"]
    file: str
    line: int


type WireStart = Annotated[
    WireModuleStart | WireFunctionStart, Field(discriminator="kind")
]


@final
@record
class WireImport:
    kind: Literal["import"]
    file: str
    starts: Listed[WireStart]


@final
@record
class WireTest:
    kind: Literal["test"]
    file: str
    test: str
    starts: Listed[WireStart]


type WireCase = Annotated[WireImport | WireTest, Field(discriminator="kind")]


CASE: Final[TypeAdapter[WireCase]] = TypeAdapter(WireCase)


@final
@record
class Started:
    co_filename: str
    co_name: str
    co_firstlineno: int


def _started(start: WireStart) -> Started:
    match start:
        case WireModuleStart(file=file):
            return Started(
                co_filename=file, co_name=MODULE_CODE, co_firstlineno=FIRST_LINE
            )
        case WireFunctionStart(file=file, line=line):
            return Started(co_filename=file, co_name="", co_firstlineno=line)
        case _:
            assert_never(start)


def _codes(case: WireImport | WireTest) -> FrozenList[Started]:
    return FrozenList(map(_started, case.starts))


def _module(case: WireImport) -> ModuleRun:
    return ModuleRun(
        path=Path(case.file), codes=_codes(case), opened=FrozenOrderedSet()
    )


def _case(case: WireTest) -> CaseRun:
    return CaseRun(
        path=Path(case.file),
        test=str(TOPLEVEL),
        case=case.test,
        codes=_codes(case),
        opened=FrozenOrderedSet(),
    )


def _session_runs(lines: Iterable[str]) -> SessionRuns:
    cases = FrozenList(
        CASE.validate_json(line) for line in lines if line.strip()
    )
    return SessionRuns(
        modules=FrozenList(
            _module(each) for each in cases if isinstance(each, WireImport)
        ),
        cases=FrozenList(
            _case(each) for each in cases if isinstance(each, WireTest)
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
