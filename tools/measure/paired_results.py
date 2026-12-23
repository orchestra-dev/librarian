from pathlib import Path, PurePosixPath
from typing import Final, Literal, final

from std.codec import Json
from std.collections import FrozenList
from std.files import read
from std.record import record
from std.result import Ok, raised

from librarian.core.verification import ScopeName
from librarian.shell.runtime import run


@final
@record
class Diagnostic:
    rule: str
    message: str
    path: PurePosixPath | None = None
    line: int | None = None


@final
@record
class Reason:
    text: str
    fix: str | None = None


@final
@record(unknown="ignore")
class Check:
    record: Literal["check"]
    language: str
    kind: str
    check: str
    scope: ScopeName
    status: str
    reason: Reason | None
    findings: FrozenList[Diagnostic]


@final
@record(unknown="ignore")
class Stage:
    record: Literal["run"]
    status: str
    errors: FrozenList[str]


@final
@record
class Results:
    checks: FrozenList[Check]
    stages: FrozenList[str]
    errors: FrozenList[str]
    unrecognized_rows: int


STREAM: Final = Json(Check | Stage, preserve_type=False)


def check_order(row: Check) -> FrozenList[str]:
    reason = row.reason
    context = (
        (reason.text, reason.fix or "") if reason is not None else ("", "")
    )
    return FrozenList((
        row.language,
        row.kind,
        row.check,
        row.scope,
        row.status,
        *context,
    ))


def check_results(path: Path) -> Results:
    text = raised((path >> read(str)).on(FileNotFoundError) | Ok("") > run)
    rows = FrozenList(STREAM.parse(line) for line in text.splitlines())
    checks = FrozenList(
        row.value
        for row in rows
        if isinstance(row, Ok) and isinstance(row.value, Check)
    )
    stages = FrozenList(
        row.value
        for row in rows
        if isinstance(row, Ok) and isinstance(row.value, Stage)
    )
    return Results(
        checks=FrozenList(sorted(checks, key=check_order)),
        stages=FrozenList(stage.status for stage in stages),
        errors=FrozenList(error for stage in stages for error in stage.errors),
        unrecognized_rows=sum(not isinstance(row, Ok) for row in rows),
    )
