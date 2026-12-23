from os import PathLike, fspath
from pathlib import Path
from sys import addaudithook, monitoring, prefix
from typing import Final, final
lazy from collections.abc import Callable, Generator, Iterable, Iterator
lazy from types import CodeType

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import stateful

from librarian.core.symbols import SymbolId, parse_symbol_id
from librarian.shell.file_reads import absolute
lazy from librarian.core.recordings import Unrecorded, unrecorded_reason
lazy from librarian.core.session_runs import (
    CaseRun,
    Code,
    ModuleRun,
    SessionRuns,
)

TOOL: Final = "librarian"
TOOL_IDS: Final = range(6)
NAME: Final = "librarian-recorder"

OPEN: Final = "open"

type Save = Callable[[SessionRuns], FrozenList[Unrecorded]]


@final
class NoFreeToolError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("every sys.monitoring tool id is in use")


@final
@stateful
class FixtureRun:
    baseid: str
    codes: FrozenList[Code]


@final
@stateful
class Window:
    codes: FrozenList[Code]
    opened: FrozenOrderedSet[Path]


EMPTY: Final = Window(codes=FrozenList(), opened=FrozenOrderedSet())
ROOT: Final = "/"


def _text(path: object) -> str | None:
    match path:
        case str():
            return path
        case PathLike():
            found = fspath(path)
            return found if isinstance(found, str) else None
        case _:
            return None


def _free_tool() -> int:
    for tool in TOOL_IDS:
        if monitoring.get_tool(tool) is None:
            return tool
    raise NoFreeToolError


def _qualname(item: pytest.Function) -> str:
    owners = (
        node.name for node in item.listchain() if isinstance(node, pytest.Class)
    )
    return ".".join((*owners, item.originalname))


def collected_symbol(item: pytest.Item, *, root: Path) -> SymbolId | None:
    match item:
        case pytest.Function() if item.path.is_relative_to(root):
            pass
        case _:
            return None
    path = item.path.relative_to(root).as_posix()
    identity = parse_symbol_id(f"{path}::{_qualname(item)}")
    return identity if isinstance(identity, SymbolId) else None


def _case(item: pytest.Function) -> str | None:
    name, original = item.name, item.originalname
    if name == original:
        return None
    return name.removeprefix(f"{original}[").removesuffix("]")


@final
@stateful
class _FixtureCodes:
    owner: Recorder

    def _fixture_runs(self, item: pytest.Function) -> Iterator[FixtureRun]:
        return (
            fixture
            for name in item.fixturenames
            for fixture in self.owner.fixtures.get(name, ())
            if item.nodeid.startswith(fixture.baseid)
        )

    def fixture_codes(self, item: pytest.Function) -> Iterator[Code]:
        return (
            code
            for fixture in self._fixture_runs(item)
            for code in fixture.codes
        )

    def codes(self) -> FrozenList[Code]:
        window = self.owner.window
        return window.codes if window is not None else FrozenList()


@final
class Recorder:
    @property
    def _fixture_history(self) -> _FixtureCodes:
        return _FixtureCodes(owner=self)

    def __init__(self, save: Save) -> None:
        self._save = save
        self.window: Window | None = None
        self.fixtures = FrozenOrderedDict[str, FrozenList[FixtureRun]]()
        self._runs = FrozenList[CaseRun]()
        self._collected = FrozenOrderedDict[Path, Window]()
        self._root = ROOT
        self._unrecorded = FrozenList[Unrecorded]()
        self._tool = _free_tool()
        addaudithook(self._on_audit)

    def _on_audit(self, event: str, args: Iterable[object]) -> None:
        if event == OPEN and self.window is not None:
            self._audit(args)

    def _audit(self, args: Iterable[object]) -> None:
        window = self.window
        if window is None:
            return
        match FrozenList(args):
            case [target, *_] if (text := _text(target)) is not None:
                self.window = Window(
                    codes=window.codes,
                    opened=FrozenOrderedSet((
                        *window.opened,
                        absolute(Path(text)),
                    )),
                )
            case _:
                return

    def start(self, root: Path) -> None:
        self._root = str(root)
        _ = monitoring.use_tool_id(self._tool, TOOL)
        _ = monitoring.register_callback(
            self._tool, monitoring.events.PY_START, self._started
        )
        monitoring.set_events(self._tool, monitoring.events.PY_START)

    def _stop(self) -> None:
        monitoring.set_events(self._tool, monitoring.events.NO_EVENTS)
        _ = monitoring.register_callback(
            self._tool, monitoring.events.PY_START, None
        )
        monitoring.free_tool_id(self._tool)

    def _started(self, code: CodeType, *_offset: int) -> object:
        window = self.window
        filename = code.co_filename
        if (
            window is not None
            and filename.startswith(self._root)
            and not filename.startswith(prefix)
        ):
            location = Code(
                co_filename=filename,
                co_name=code.co_name,
                co_firstlineno=code.co_firstlineno,
            )
            self.window = Window(
                codes=window.codes + FrozenList((location,)),
                opened=window.opened,
            )
        return monitoring.DISABLE

    def _open(self) -> None:
        self.window = EMPTY
        monitoring.restart_events()

    def _close(self) -> Window:
        found = self.window
        self.window = None
        return found if found is not None else EMPTY

    def collect(
        self,
        collector: pytest.Collector,
    ) -> Generator[None, pytest.CollectReport, pytest.CollectReport]:
        match collector:
            case pytest.Module(path=path):
                self._open()
                found = yield
                self._collected |= FrozenOrderedDict(((path, self._close()),))
                return found
            case _:
                return (yield)

    def set_up(
        self,
        fixturedef: pytest.FixtureDef[object],
    ) -> Generator[None, object, object]:
        before = len(self._fixture_history.codes())
        found = yield
        name = fixturedef.argname
        run = FixtureRun(
            baseid=fixturedef.baseid,
            codes=self._fixture_history.codes()[before:],
        )
        self.fixtures |= FrozenOrderedDict((
            (name, FrozenList((*self.fixtures.get(name, ()), run))),
        ))
        return found

    def run(self, item: pytest.Item) -> Generator[None, object, object]:
        self._open()
        found = yield
        window = self._close()
        match item:
            case pytest.Function():
                run = CaseRun(
                    path=item.path,
                    test=_qualname(item),
                    case=_case(item),
                    codes=FrozenList((
                        *window.codes,
                        *self._fixture_history.fixture_codes(item),
                    )),
                    opened=window.opened,
                )
                self._runs += FrozenList((run,))
            case _:
                pass
        return found

    def _modules(self) -> Iterator[ModuleRun]:
        ran = FrozenOrderedSet(run.path for run in self._runs)
        return (
            ModuleRun(path=path, codes=window.codes, opened=window.opened)
            for path, window in self._collected.items()
            if path in ran
        )

    def finish(self) -> None:
        self.window = None
        self._stop()
        modules = FrozenList(self._modules())
        self._unrecorded = self._save(
            SessionRuns(modules=modules, cases=self._runs)
        )

    def summarize(self, reporter: pytest.TerminalReporter) -> None:
        for each in self._unrecorded:
            reporter.write_line(
                f"{NAME}: not recorded: {unrecorded_reason(each)}"
            )


RECORDER: Final = pytest.StashKey[Recorder]()


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(
    collector: pytest.Collector,
) -> Generator[None, pytest.CollectReport, pytest.CollectReport]:
    match collector.config.stash.get(RECORDER, None):
        case None:
            return (yield)
        case recorder:
            report = yield from recorder.collect(collector)
            return report


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(
    fixturedef: pytest.FixtureDef[object],
    request: pytest.FixtureRequest,
) -> Generator[None, object, object]:
    match request.config.stash.get(RECORDER, None):
        case None:
            return (yield)
        case recorder:
            fixture = yield from recorder.set_up(fixturedef)
            return fixture


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(
    item: pytest.Item,
) -> Generator[None, object, object]:
    match item.config.stash.get(RECORDER, None):
        case None:
            return (yield)
        case recorder:
            result = yield from recorder.run(item)
            return result


def pytest_sessionfinish(session: pytest.Session) -> None:
    match session.config.stash.get(RECORDER, None):
        case None:
            pass
        case recorder:
            recorder.finish()


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter,
    config: pytest.Config,
) -> None:
    match config.stash.get(RECORDER, None):
        case None:
            pass
        case recorder:
            recorder.summarize(terminalreporter)
