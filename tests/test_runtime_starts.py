from sys import monitoring
from typing import Final

import pytest
from std.collections import FrozenList

from tools.runtime_starts.plugin import OPTION, PLUGIN, TOOL

STARTING: Final = """
from pathlib import Path

from std.files import file_stat

from librarian.shell.runtime import run


def test_two_starts(tmp_path: Path) -> None:
    for _ in range(2):
        _ = tmp_path >> file_stat(follow_symlinks=True) > run
"""
COUNTED: Final = FrozenList(("runtime starts: 2",))


def _leave_a_counted_run() -> None:
    if monitoring.get_tool(TOOL) is not None:
        pytest.skip("this run already counts runtime starts")


def test_the_summary_counts_every_start(pytester: pytest.Pytester) -> None:
    _leave_a_counted_run()
    _ = pytester.makepyfile(STARTING)
    result = pytester.runpytest_inprocess("-p", PLUGIN, OPTION, "-n", "0")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(COUNTED)
    assert monitoring.get_tool(TOOL) is None


def test_no_summary_without_the_option(pytester: pytest.Pytester) -> None:
    _leave_a_counted_run()
    _ = pytester.makepyfile(STARTING)
    result = pytester.runpytest_inprocess("-p", PLUGIN, "-n", "0")
    result.assert_outcomes(passed=1)
    result.stdout.no_fnmatch_line("runtime starts:*")
