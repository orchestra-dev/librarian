from itertools import zip_longest
from pathlib import Path, PurePosixPath
from typing import Final, Literal, final

import std.files
from std.codec import Json, Tags
from std.collections import FrozenList
from std.files import read
from std.record import amend, record, to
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
    column: int | None = None
    item: str | None = None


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
    kind: Literal["check", "command"]
    check: str
    scope: ScopeName
    status: Literal[
        "passed", "failed", "flaky", "skipped", "recorded", "unproven"
    ]
    reason: Reason | None
    findings: FrozenList[Diagnostic]


@final
@record(unknown="ignore")
class Stage:
    record: Literal["run"]
    status: Literal["passed", "failed", "error"]
    errors: FrozenList[str]


@final
@record
class Results:
    checks: FrozenList[Check]
    stages: FrozenList[str]
    errors: FrozenList[str]
    unrecognized_rows: int

    def valid(self, status: int) -> bool:
        terminal = self.stages[-1:] == ("passed" if status == 0 else "failed",)
        return (
            terminal
            and all(stage == "passed" for stage in self.stages[:-1])
            and len(self.stages) <= RUN_STAGES
            and (
                status != 0
                or (
                    len(self.stages) == RUN_STAGES
                    and any(row.check == "bool-rules" for row in self.checks)
                    and any(
                        row.check == "test" and "::" in row.scope
                        for row in self.checks
                    )
                )
            )
        )

    def verified(self) -> bool:
        return (
            bool(self.checks)
            and not self.unrecognized_rows
            and not self.errors
            and self.stages == ("passed", "passed")
        )

    def difference(self, other: Results) -> str | None:
        for first, second in zip_longest(self.checks, other.checks):
            if first != second:
                return f"check or test result: {first!r} != {second!r}"
        if (self.stages, self.errors) != (other.stages, other.errors):
            return f"stage verdict or diagnostics: {(self.stages, self.errors)!r} != {(other.stages, other.errors)!r}"
        return None


RUN_STAGES: Final = 4
STREAM: Final = Json(Check | Stage, tags=Tags.OMITTED)


def diagnostic_order(row: Diagnostic) -> FrozenList[str]:
    return FrozenList(
        repr(row.path),
        row.rule,
        repr(row.item),
        str(row.line),
        str(row.column),
        row.message,
    )


def check_order(row: Check) -> FrozenList[str]:
    reason = row.reason
    context = (
        (reason.text, reason.fix or "") if reason is not None else ("", "")
    )
    return FrozenList(
        row.language, row.kind, row.check, row.scope, row.status, *context
    )


def normalized_check(row: Check) -> Check:
    ordered = sorted(row.findings, key=diagnostic_order)
    findings = FrozenList.of(ordered)
    return amend(row, to(Check, findings=findings))


def check_results(path: Path) -> Results:
    text = raised(
        (path >> read >> std.files.text).on(FileNotFoundError) | Ok("") > run
    )
    rows = FrozenList.of(STREAM.parse(line) for line in text.splitlines())
    checks = FrozenList.of(
        normalized_check(row.value)
        for row in rows
        if isinstance(row, Ok) and isinstance(row.value, Check)
    )
    stages = FrozenList.of(
        row.value
        for row in rows
        if isinstance(row, Ok) and isinstance(row.value, Stage)
    )
    return Results(
        checks=FrozenList.of(sorted(checks, key=check_order)),
        stages=FrozenList.of(stage.status for stage in stages),
        errors=FrozenList.of(
            error for stage in stages for error in stage.errors
        ),
        unrecognized_rows=sum(not isinstance(row, Ok) for row in rows),
    )
