from sys import monitoring

import pytest

from tools.runtime_starts.plugin import OPTION, PLUGIN, TOOL

STARTING = """
from pathlib import Path

from std.files import file_stat

from librarian.shell.runtime import run


def test_two_starts(tmp_path: Path) -> None:
    for _ in range(2):
        _ = tmp_path >> file_stat(follow_symlinks=True) > run
"""


@pytest.fixture
def uncounted() -> None:
    if monitoring.get_tool(TOOL) is not None:
        pytest.skip("this run already counts runtime starts")


@pytest.mark.usefixtures("uncounted")
def test_the_summary_counts_every_start(pytester: pytest.Pytester) -> None:
    _ = pytester.makepyfile(STARTING)
    result = pytester.runpytest_inprocess("-p", PLUGIN, OPTION, "-n", "0")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["runtime starts: 2"])
    assert monitoring.get_tool(TOOL) is None


@pytest.mark.usefixtures("uncounted")
def test_no_summary_without_the_option(pytester: pytest.Pytester) -> None:
    _ = pytester.makepyfile(STARTING)
    result = pytester.runpytest_inprocess("-p", PLUGIN, "-n", "0")
    result.assert_outcomes(passed=1)
    result.stdout.no_fnmatch_line("runtime starts:*")
