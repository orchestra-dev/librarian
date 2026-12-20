from enum import StrEnum, auto
from importlib.metadata import version
from itertools import groupby
from os import environ
from pathlib import Path
from typing import Final, final
lazy from collections.abc import Iterator

import pytest
from pydantic import TypeAdapter
from std.collections import FrozenList, FrozenOrderedDict, OrderedSequence
from std.files import write_bytes
from std.record import record
from std.result import Err
lazy from std.collections import OrderedMapping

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
    reports: FrozenList[Outcome | None]

    @property
    def outcome(self) -> Outcome | None:
        if None in self.reports:
            return None
        if len(self.reports) == 1:
            return next(iter(self.reports))
        return next(
            (
                outcome
                for outcome in self.reports
                if outcome in {Outcome.FAILED, Outcome.ERROR}
            ),
            next(
                (
                    outcome
                    for outcome in self.reports
                    if outcome is not Outcome.PASSED
                ),
                None,
            ),
        )


@final
@record
class Suite:
    cases: FrozenList[CaseResult]
    version: str = ""
    problem: str = ""

    @property
    def by_node(self) -> OrderedMapping[str, Outcome | None]:
        return FrozenOrderedDict(
            (case.node, case.outcome) for case in self.cases
        )


RESULT_ENV: Final = "LIBRARIAN_REPLAY_RESULTS"
RESULTS: Final = TypeAdapter(Suite)
TEST_STATUS: Final = TypeAdapter(pytest.TestShortLogReport | None)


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
        self.reports = FrozenOrderedDict[str, FrozenList[Outcome | None]]()

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        status = TEST_STATUS.validate_python(
            self.config.hook.pytest_report_teststatus(
                report=report, config=self.config
            )
        )
        category = status.category if status is not None else ""
        if not category and report.passed and report.when != "call":
            return
        previous = self.reports.get(report.nodeid, FrozenList())
        reports = FrozenList((*previous, OUTCOMES.get(category)))
        self.reports |= FrozenOrderedDict(((report.nodeid, reports),))

    def pytest_sessionfinish(
        self, session: pytest.Session, exitstatus: int
    ) -> None:
        suite = Suite(
            cases=FrozenList(
                CaseResult(
                    node=item.nodeid,
                    function=_item_function(item),
                    reports=self.reports.get(item.nodeid, FrozenList()),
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
