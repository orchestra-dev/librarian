from os import PathLike, environ, fspath
from pathlib import Path
from sys import addaudithook, monitoring, prefix
from typing import Final, assert_never, final
from uuid import uuid4
lazy from collections.abc import Callable, Generator, Sequence
lazy from types import CodeType

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

lazy from librarian.core.recordings import (
    UnknownModule,
    UnparsableTest,
    Unrecorded,
)
lazy from librarian.core.units import UnknownTest
lazy from librarian.shell.application import (
    CaseRun,
    Librarian,
    ModuleRun,
    SessionRuns,
    recorded,
    share_run,
)

TOOL: Final = "librarian"
WORKER_ENV: Final = "PYTEST_XDIST_WORKER"
RUN_ENV: Final = "LIBRARIAN_RECORDED_RUN"
TOOL_IDS: Final = range(6)
NAME: Final = "librarian-recorder"

OPEN: Final = "open"

type Save = Callable[[SessionRuns], FrozenList[Unrecorded]]


@final
class NoFreeToolError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("every sys.monitoring tool id is in use")


@final
@record
class FixtureRun:
    baseid: str
    codes: FrozenList[CodeType]


@final
@record
class Window:
    codes: FrozenList[CodeType]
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


def _case(item: pytest.Function) -> str | None:
    name, original = item.name, item.originalname
    if name == original:
        return None
    return name.removeprefix(f"{original}[").removesuffix("]")


def _unrecorded(each: Unrecorded) -> str:
    match each:
        case UnparsableTest(path=path, test=test):
            return f"{path}::{test}: the test name does not parse"
        case UnknownTest(test=test):
            return f"{test}: the test is not in the symbol graph"
        case UnknownModule(path=path):
            return f"{path}: the module's import run is missing"
        case _:
            assert_never(each)


@final
class Recorder:
    def __init__(self, save: Save) -> None:
        self._save = save
        self._window: Window | None = None
        self._fixtures = FrozenOrderedDict[str, FrozenList[FixtureRun]]()
        self._runs = FrozenList[CaseRun]()
        self._collected = FrozenOrderedDict[Path, Window]()
        self._root = ROOT
        self._unrecorded = FrozenList[Unrecorded]()
        self._tool = _free_tool()
        addaudithook(lambda event, args: self._audit(event, args=args))

    def _codes(self) -> FrozenList[CodeType]:
        window = self._window
        return window.codes if window is not None else FrozenList()

    def _audit(self, event: str, *, args: Sequence[object]) -> None:
        window = self._window
        if window is None or event != OPEN:
            return
        match args:
            case [target, *_] if (text := _text(target)) is not None:
                self._window = Window(
                    codes=window.codes,
                    opened=FrozenOrderedSet((
                        *window.opened,
                        Path(text).absolute(),
                    )),
                )
            case _:
                return

    def pytest_configure(self, config: pytest.Config) -> None:
        self._root = str(config.rootpath)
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
        window = self._window
        filename = code.co_filename
        if (
            window is not None
            and filename.startswith(self._root)
            and not filename.startswith(prefix)
        ):
            self._window = Window(
                codes=window.codes + FrozenList((code,)), opened=window.opened
            )
        return monitoring.DISABLE

    def _open(self) -> None:
        self._window = EMPTY
        monitoring.restart_events()

    def _close(self) -> Window:
        found = self._window
        self._window = None
        return found if found is not None else EMPTY

    @pytest.hookimpl(wrapper=True)
    def pytest_make_collect_report(
        self, collector: pytest.Collector
    ) -> Generator[None, pytest.CollectReport, pytest.CollectReport]:
        match collector:
            case pytest.Module(path=path):
                self._open()
                found = yield
                self._collected |= FrozenOrderedDict(((path, self._close()),))
                return found
            case _:
                return (yield)

    @pytest.hookimpl(wrapper=True)
    def pytest_fixture_setup(
        self, fixturedef: pytest.FixtureDef[object]
    ) -> Generator[None, object, object]:
        before = len(self._codes())
        found = yield
        name = fixturedef.argname
        run = FixtureRun(baseid=fixturedef.baseid, codes=self._codes()[before:])
        self._fixtures |= FrozenOrderedDict((
            (name, FrozenList((*self._fixtures.get(name, ()), run))),
        ))
        return found

    def _fixture_runs(self, item: pytest.Function) -> FrozenList[FixtureRun]:
        return FrozenList(
            fixture
            for name in item.fixturenames
            for fixture in self._fixtures.get(name, ())
            if item.nodeid.startswith(fixture.baseid)
        )

    def _fixture_codes(self, item: pytest.Function) -> FrozenList[CodeType]:
        return FrozenList(
            code
            for fixture in self._fixture_runs(item)
            for code in fixture.codes
        )

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(
        self, item: pytest.Item
    ) -> Generator[None, object, object]:
        self._open()
        found = yield
        window = self._close()
        if isinstance(item, pytest.Function):
            run = CaseRun(
                path=item.path,
                test=_qualname(item),
                case=_case(item),
                codes=window.codes + self._fixture_codes(item),
                opened=window.opened,
            )
            self._runs += FrozenList((run,))
        return found

    def _modules(self) -> FrozenList[ModuleRun]:
        ran = FrozenOrderedSet(run.path for run in self._runs)
        return FrozenList(
            ModuleRun(path=path, codes=window.codes, opened=window.opened)
            for path, window in self._collected.items()
            if path in ran
        )

    def pytest_sessionfinish(self) -> None:
        self._window = None
        self._stop()
        self._unrecorded = self._save(
            SessionRuns(modules=self._modules(), cases=self._runs)
        )

    def pytest_terminal_summary(
        self, terminalreporter: pytest.TerminalReporter
    ) -> None:
        for each in self._unrecorded:
            terminalreporter.write_line(
                f"{NAME}: not recorded: {_unrecorded(each)}"
            )


@final
@record
class StoreRuns:
    librarian: Librarian
    run: str

    def __call__(self, runs: SessionRuns) -> FrozenList[Unrecorded]:
        found = recorded(self.librarian, runs=runs)
        self.librarian.graph.record(self.run, recordings=found.recordings)
        return found.unrecorded


@final
@record
class StoreAndShareRuns:
    store: StoreRuns

    def __call__(self, runs: SessionRuns) -> FrozenList[Unrecorded]:
        unrecorded = self.store(runs)
        share_run(self.store.librarian, run=self.store.run)
        return unrecorded


def _save(librarian: Librarian) -> Save:
    match environ.get(WORKER_ENV), environ.get(RUN_ENV):
        case str(), str() as run:
            return StoreRuns(librarian=librarian, run=run)
        case _:
            run = uuid4().hex
            environ.update(((RUN_ENV, run),))
            return StoreAndShareRuns(
                store=StoreRuns(librarian=librarian, run=run)
            )


def pytest_configure(config: pytest.Config) -> None:
    match Librarian.at(config.rootpath, environment=environ):
        case None:
            return
        case librarian:
            recorder = Recorder(_save(librarian))
            _ = config.pluginmanager.register(recorder, NAME)
