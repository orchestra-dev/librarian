from importlib.util import find_spec
from sys import monitoring
from typing import Final, Protocol, final, runtime_checkable
lazy from types import CodeType

import pytest

OPTION: Final = "--runtime-starts"
PLUGIN: Final = "tools.runtime_starts.plugin"
RUNTIME: Final = "librarian.shell.runtime"
STARTED: Final = "_Run._run"
TOOL: Final = monitoring.OPTIMIZER_ID


def _source(module: str) -> str | None:
    found = find_spec(module)
    return found.origin if found is not None else None


@runtime_checkable
class WorkerOutput(Protocol):
    def update(self, /, **values: int) -> None: ...


@final
class Starts:
    def __init__(self) -> None:
        self.total = 0
        self._source = _source(RUNTIME)

    def __call__(self, code: CodeType, _offset: int) -> object:
        if code.co_qualname != STARTED or code.co_filename != self._source:
            return monitoring.DISABLE
        self.total += 1
        return None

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
    monitoring.set_events(TOOL, monitoring.events.PY_START)


def pytest_sessionfinish(session: pytest.Session) -> None:
    starts = session.config.stash.get(STARTS, None)
    if starts is None:
        return
    output: object = getattr(session.config, "workeroutput", None)
    match output:
        case WorkerOutput():
            output.update(runtime_starts=starts.total)
        case _:
            pass


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: object) -> None:
    match getattr(node, "config", None):
        case pytest.Config() as config:
            starts = config.stash.get(STARTS, None)
        case _:
            return
    if starts is None:
        return
    starts.add(getattr(node, "workeroutput", None))


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    starts = terminalreporter.config.stash.get(STARTS, None)
    if starts is None:
        return
    terminalreporter.write_line(f"runtime starts: {starts.total}")


def pytest_unconfigure(config: pytest.Config) -> None:
    if config.stash.get(STARTS, None) is None:
        return
    monitoring.set_events(TOOL, 0)
    monitoring.free_tool_id(TOOL)
