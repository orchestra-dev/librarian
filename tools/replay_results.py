from enum import StrEnum, auto
from importlib.metadata import version
from itertools import groupby
from os import environ
from pathlib import Path
from typing import Final, cast, final
lazy from collections.abc import Iterator

import pytest
from pydantic import TypeAdapter
from std.collections import FrozenList, FrozenOrderedDict, OrderedSequence
from std.files import write_bytes
from std.record import record
from std.result import Err

from librarian.shell.runtime import run


class Outcome(StrEnum):
    PASSED = auto()
    FAILED = auto()
    ERROR = auto()
    SKIPPED = auto()
    XFAILED = auto()
    XPASSED = auto()


@final
@record
class CaseResult:
    node: str
    function: str
    outcome: Outcome | None


@final
@record
class Suite:
    cases: FrozenList[CaseResult]
    version: str = ""
    problem: str = ""


RESULT_ENV: Final = "LIBRARIAN_REPLAY_RESULTS"
RESULTS: Final = TypeAdapter(Suite)


def _case_function(case: CaseResult) -> str:
    return case.function


def grouped_cases(
    cases: OrderedSequence[CaseResult],
) -> Iterator[tuple[str, FrozenList[CaseResult]]]:
    for function, group in groupby(
        sorted(cases, key=_case_function), key=_case_function
    ):
        yield function, FrozenList(group)


FINISHED: Final = (
    pytest.ExitCode.OK,
    pytest.ExitCode.TESTS_FAILED,
    pytest.ExitCode.NO_TESTS_COLLECTED,
)
OUTCOMES: Final = FrozenOrderedDict(
    (outcome.value, outcome)
    for outcome in (
        Outcome.PASSED,
        Outcome.FAILED,
        Outcome.ERROR,
        Outcome.SKIPPED,
        Outcome.XFAILED,
        Outcome.XPASSED,
    )
)


def _item_function(item: pytest.Item) -> str:
    if isinstance(item, pytest.Function):
        return item.nodeid.removesuffix(item.name) + item.originalname
    return item.nodeid


@final
class Results:
    def __init__(self, target: Path, *, config: pytest.Config) -> None:
        self.target = target
        self.config = config
        self.reports = FrozenOrderedDict[str, Outcome]()

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        status = cast(
            "tuple[str, str, object] | None",
            self.config.hook.pytest_report_teststatus(
                report=report, config=self.config
            ),
        )
        if status is None:
            return
        category, _, _ = status
        if outcome := OUTCOMES.get(category):
            self.reports |= FrozenOrderedDict(((report.nodeid, outcome),))

    def pytest_sessionfinish(
        self, session: pytest.Session, exitstatus: int
    ) -> None:
        suite = Suite(
            cases=FrozenList(
                CaseResult(
                    node=item.nodeid,
                    function=_item_function(item),
                    outcome=self.reports.get(item.nodeid),
                )
                for item in session.items
            ),
            version=version("pytest"),
            problem=""
            if exitstatus in FINISHED
            else f"pytest exited {exitstatus}",
        )
        if isinstance(
            written := run(write_bytes(self.target, RESULTS.dump_json(suite))),
            Err,
        ):
            raise written.error


def pytest_configure(config: pytest.Config) -> None:
    if target := environ.get(RESULT_ENV):
        _ = config.pluginmanager.register(Results(Path(target), config=config))
