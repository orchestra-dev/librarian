from sys import monitoring
from typing import Final, final

import pytest

from librarian.shell.runtime import run

OPTION: Final = "--runtime-starts"
PLUGIN: Final = "tools.runtime_starts.plugin"
TOTAL: Final = "runtime_starts"
TOOL: Final = monitoring.OPTIMIZER_ID
STARTED: Final = type(run).__lt__.__code__


@final
class Starts:
    def __init__(self) -> None:
        self.total = 0

    def __call__(self, _code: object, _offset: int) -> None:
        self.total += 1

    def add(self, output: object) -> None:
        match output:
            case {"runtime_starts": int() as found}:
                self.total += found
            case _:
                pass


STARTS: Final = pytest.StashKey[Starts]()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(OPTION, action="store_true", default=False)


def pytest_configure(config: pytest.Config) -> None:
    if not config.getoption(OPTION) or monitoring.get_tool(TOOL) is not None:
        return
    starts = config.stash.setdefault(STARTS, Starts())
    monitoring.use_tool_id(TOOL, PLUGIN)
    _ = monitoring.register_callback(TOOL, monitoring.events.PY_START, starts)
    monitoring.set_local_events(TOOL, STARTED, monitoring.events.PY_START)


def pytest_sessionfinish(session: pytest.Session) -> None:
    starts = session.config.stash.get(STARTS, None)
    output = getattr(session.config, "workeroutput", None)
    if starts is not None and isinstance(output, dict):
        output[TOTAL] = starts.total


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: object) -> None:
    config = getattr(node, "config", None)
    if isinstance(config, pytest.Config):
        starts = config.stash.get(STARTS, None)
        if starts is not None:
            starts.add(getattr(node, "workeroutput", None))


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    starts = terminalreporter.config.stash.get(STARTS, None)
    if starts is not None:
        terminalreporter.write_line(f"runtime starts: {starts.total}")


def pytest_unconfigure(config: pytest.Config) -> None:
    if config.stash.get(STARTS, None) is not None:
        monitoring.set_local_events(TOOL, STARTED, 0)
        monitoring.free_tool_id(TOOL)
