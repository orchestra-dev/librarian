from os import PathLike, environ, fspath, getpid
from pathlib import Path
from sys import addaudithook, monitoring
from typing import Final, final
lazy from collections.abc import Callable, Generator, Sequence
lazy from types import CodeType

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

lazy from librarian.shell.application import CaseRun, Librarian, record_run

TOOL: Final = "librarian"
RUN_ENV: Final = "PYTEST_XDIST_TESTRUNUID"
TOOL_IDS: Final = range(6)
NAME: Final = "librarian-recorder"

OPEN: Final = "open"

type Save = Callable[[Sequence[CaseRun]], None]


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


@final
class Recorder:
    def __init__(self, save: Save) -> None:
        self._save = save
        self._window: Window | None = None
        self._collected = FrozenOrderedDict[Path, Window]()
        self._fixtures = FrozenOrderedDict[str, FrozenList[FixtureRun]]()
        self._runs = FrozenList[CaseRun]()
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

    def pytest_configure(self) -> None:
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
        if window is not None:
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
        if not isinstance(collector, pytest.Module):
            return (yield)
        self._open()
        found = yield
        self._collected |= FrozenOrderedDict(((collector.path, self._close()),))
        return found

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

    def _fixture_codes(self, item: pytest.Function) -> FrozenList[CodeType]:
        return FrozenList(
            code
            for name in item.fixturenames
            for fixture in self._fixtures.get(name, ())
            if item.nodeid.startswith(fixture.baseid)
            for code in fixture.codes
        )

    def _ran(self, item: pytest.Function, *, window: Window) -> CaseRun:
        collected = self._collected.get(item.path, EMPTY)
        return CaseRun(
            path=item.path,
            test=_qualname(item),
            case=_case(item),
            codes=FrozenList((
                *collected.codes,
                *window.codes,
                *self._fixture_codes(item),
            )),
            opened=FrozenOrderedSet((*collected.opened, *window.opened)),
        )

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(
        self, item: pytest.Item
    ) -> Generator[None, object, object]:
        self._open()
        found = yield
        window = self._close()
        if isinstance(item, pytest.Function):
            self._runs += FrozenList((self._ran(item, window=window),))
        return found

    def pytest_sessionfinish(self) -> None:
        self._window = None
        self._stop()
        self._save(self._runs)


def pytest_configure(config: pytest.Config) -> None:
    match Librarian.at(config.rootpath, environment=environ):
        case None:
            return
        case librarian:
            run = environ.get(RUN_ENV) or str(getpid())
            recorder = Recorder(
                lambda ran: record_run(librarian, run=run, ran=ran)
            )
            _ = config.pluginmanager.register(recorder, NAME)
