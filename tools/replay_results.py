from enum import StrEnum, auto
from importlib.metadata import version
from itertools import groupby
from os import environ
from pathlib import Path
from typing import Final, Protocol, final
lazy from collections.abc import Iterator

import pytest
from std.codec import Json, Tags, encode, validated
from std.collections import FrozenList, FrozenOrderedDict, OrderedSequence
from std.files import File
from std.record import record
from std.result import raised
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
        failures = (
            outcome
            for outcome in self.reports
            if outcome in {Outcome.FAILED, Outcome.ERROR}
        )
        match next(failures, None):
            case None:
                other = (
                    outcome
                    for outcome in self.reports
                    if outcome is not Outcome.PASSED
                )
                return next(other, None)
            case failure:
                return failure


@final
@record
class Suite:
    cases: FrozenList[CaseResult]
    version: str = ""
    problem: str = ""

    @property
    def by_node(self) -> OrderedMapping[str, Outcome | None]:
        return FrozenOrderedDict.of_pairs(
            (case.node, case.outcome) for case in self.cases
        )


RESULT_ENV: Final = "LIBRARIAN_REPLAY_RESULTS"
RESULTS: Final = Json(Suite, tags=Tags.OMITTED)
type TestStatus = (
    tuple[str, str, str | tuple[str, FrozenOrderedDict[str, bool]]] | None
)


class StatusHook(Protocol):
    def __call__(
        self,
        *,
        report: pytest.TestReport,
        config: pytest.Config,
    ) -> object: ...


def _category(
    hook: StatusHook,
    *,
    report: pytest.TestReport,
    config: pytest.Config,
) -> str:
    raw = hook(report=report, config=config)
    status = raised(validated(raw, TestStatus))
    if status is None:
        return ""
    category, _, _ = status
    return category


def _case_function(case: CaseResult) -> str:
    return case.function


def grouped_cases(
    cases: OrderedSequence[CaseResult],
) -> Iterator[tuple[str, FrozenList[CaseResult]]]:
    for function, group in groupby(
        sorted(cases, key=_case_function), key=_case_function
    ):
        yield function, FrozenList.of(group)


FINISHED: Final = (
    pytest.ExitCode.OK,
    pytest.ExitCode.TESTS_FAILED,
    pytest.ExitCode.NO_TESTS_COLLECTED,
)
OUTCOMES: Final = FrozenOrderedDict.of_pairs(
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
    match item:
        case pytest.Function():
            return item.nodeid.removesuffix(item.name) + item.originalname
        case _:
            pass
    return item.nodeid


@final
class Results:
    def __init__(self, target: Path, *, config: pytest.Config) -> None:
        self.target = target
        self.config = config
        self.reports = FrozenOrderedDict[str, FrozenList[Outcome | None]]()

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        category = _category(
            self.config.hook.pytest_report_teststatus,
            report=report,
            config=self.config,
        )
        if not category and report.passed and report.when != "call":
            return
        previous = self.reports.get(report.nodeid, FrozenList())
        reports = FrozenList(*previous, OUTCOMES.get(category))
        self.reports |= FrozenOrderedDict((report.nodeid, reports))

    def pytest_sessionfinish(
        self,
        session: pytest.Session,
        exitstatus: int,
    ) -> None:
        suite = Suite(
            cases=FrozenList.of(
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
        _ = raised(suite >> encode(RESULTS) >> File(self.target) > run)


def pytest_configure(config: pytest.Config) -> None:
    if not (target := environ.get(RESULT_ENV)):
        return
    results = Results(Path(target), config=config)
    _ = config.pluginmanager.register(results)
