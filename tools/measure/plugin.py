from collections.abc import Callable, Generator, Iterable
from contextvars import ContextVar
from functools import cache, partial
from inspect import currentframe
from os import getpid, sep
from pathlib import Path
from sys import monitoring
from types import CodeType, FrameType
from typing import Final, final

import pytest
from coverage import Coverage
from std.collections import FrozenList, OrderedSequence
from std.files import write
from std.result import raised

from librarian.shell.runtime import run
from tools.measure.calls import CALL, CALLS, LINES, OPTION, PLUGIN, Call

SOURCES: Final = FrozenList("src", "tests")
TOOL: Final = monitoring.PROFILER_ID
CONTEXT: Final = ContextVar[str]("measure_context", default="")


@final
class Recorder:
    def __init__(
        self,
        *,
        coverage: Coverage,
        roots: OrderedSequence[str],
        record: Callable[[Call], None],
    ) -> None:
        self.coverage = coverage
        self.roots = roots
        self.record = record

    def stop(self) -> None:
        monitoring.set_events(TOOL, 0)
        monitoring.free_tool_id(TOOL)
        self.coverage.stop()
        self.coverage.save()

    def __call__(self, code: CodeType, _offset: int) -> None:
        context = CONTEXT.get()
        if not context or not _ours(code.co_filename, roots=self.roots):
            return
        callee = _parent(currentframe())
        frame = _caller(_parent(callee), roots=self.roots)
        if frame is None:
            return
        self.record(
            Call(
                context=context,
                callee=code.co_filename,
                callee_line=code.co_firstlineno,
                caller=frame.f_code.co_filename,
                caller_line=frame.f_lineno or 0,
            )
        )


RECORDER: Final = pytest.StashKey[Recorder]()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(OPTION, default=None)


def _ours(filename: str, *, roots: Iterable[str]) -> bool:
    return any(filename.startswith(root) for root in roots)


def _caller(
    frame: FrameType | None,
    *,
    roots: OrderedSequence[str],
) -> FrameType | None:
    match frame:
        case None:
            return None
        case _ if _ours(frame.f_code.co_filename, roots=roots):
            return frame
        case _:
            return _caller(frame.f_back, roots=roots)


def _parent(frame: FrameType | None) -> FrameType | None:
    return frame.f_back if frame is not None else None


def _write(call: Call, *, into: Path) -> None:
    destination = into / f"{CALLS}{getpid()}.jsonl"
    line = raised(CALL.render(call)).encode() + b"\n"
    _ = raised(line >> write(bytes, mode="append") >> destination > run)


def _record(root: Path, *, into: Path) -> Recorder:
    roots = FrozenList.of(f"{root / source}{sep}" for source in SOURCES)
    coverage = Coverage(
        data_file=str(into / LINES),
        data_suffix=True,
        source=FrozenList.of(roots),
        config_file=False,
    )
    coverage.set_option("run:core", "ctrace")
    record_once = cache(partial(_write, into=into))
    recorder = Recorder(coverage=coverage, roots=roots, record=record_once)
    monitoring.use_tool_id(TOOL, PLUGIN)
    _ = monitoring.register_callback(TOOL, monitoring.events.PY_START, recorder)
    monitoring.set_events(TOOL, monitoring.events.PY_START)
    coverage.start()
    return recorder


def pytest_configure(config: pytest.Config) -> None:
    match config.getoption(OPTION):
        case str() as into:
            recorder = _record(config.rootpath, into=Path(into))
            _ = config.stash.setdefault(RECORDER, recorder)
        case _:
            pass


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(
    item: pytest.Item,
) -> Generator[None, object, object]:
    match item.config.stash.get(RECORDER, None):
        case None:
            return (yield)
        case recorder:
            _ = recorder.coverage.switch_context(item.nodeid)
            token = CONTEXT.set(item.nodeid)
            outcome = yield
            CONTEXT.reset(token)
            _ = recorder.coverage.switch_context("")
            return outcome


def pytest_unconfigure(config: pytest.Config) -> None:
    match config.stash.get(RECORDER, None):
        case None:
            pass
        case recorder:
            recorder.stop()
