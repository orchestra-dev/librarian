from pathlib import Path
from typing import Final, final

import pytest
from std.collections import FrozenList
lazy from std.collections import OrderedSet

from librarian.core.grouping import group
from tools.measure_verification.results import (
    SUITE,
    CaseOutcome,
    CaseResult,
    Suite,
)

RESULT_OPTION: Final = "--verification-result"
OPTIONS: Final = FrozenList((
    "-q",
    "-c",
    "pyproject.toml",
    "-p",
    "no:cacheprovider",
))


def _outcome(reports: OrderedSet[CaseOutcome]) -> CaseOutcome:
    return next(
        (
            outcome
            for outcome in (CaseOutcome.FAILED, CaseOutcome.SKIPPED)
            if outcome in reports
        ),
        CaseOutcome.PASSED,
    )


@final
class Run:
    def __init__(self) -> None:
        self.inventory = FrozenList[str]()
        self.reports = FrozenList[CaseResult]()

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        self.inventory = FrozenList(item.nodeid for item in session.items)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        self.reports = FrozenList((
            *self.reports,
            CaseResult(node=report.nodeid, outcome=CaseOutcome(report.outcome)),
        ))

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        destination: object = session.config.getoption(RESULT_OPTION)
        if isinstance(destination, Path):
            _ = destination.write_bytes(SUITE.dump_json(self.suite()))

    def suite(self) -> Suite:
        return Suite(
            inventory=self.inventory,
            outcomes=FrozenList(
                CaseResult(node=node, outcome=_outcome(reports))
                for node, reports in group(
                    (report.node, report.outcome) for report in self.reports
                ).items()
            ),
        )


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(RESULT_OPTION, type=Path, required=True)


def pytest_configure(config: pytest.Config) -> None:
    _ = config.pluginmanager.register(Run(), "verification_results")
