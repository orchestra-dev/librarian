from os import PathLike, fspath
from pathlib import Path
from sys import addaudithook, monitoring
from typing import Final, final
lazy from collections.abc import (
    Callable,
    Generator,
    Iterable,
    Mapping,
    Sequence,
)
lazy from types import CodeType

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

TOOL: Final = "librarian"
TOOL_IDS: Final = range(6)

OPEN: Final = "open"

type Save = Callable[
    [Mapping[Path, Sequence[CodeType]], Mapping[Path, Iterable[Path]]], None
]


@final
class NoFreeToolError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("every sys.monitoring tool id is in use")


@final
@record
class FixtureRun:
    baseid: str
    codes: FrozenList[CodeType]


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


@final
class Recorder:
    def __init__(self, save: Save) -> None:
        self._save = save
        self._ran = FrozenOrderedDict[Path, FrozenList[CodeType]]()
        self._fixtures = FrozenOrderedDict[str, FrozenList[FixtureRun]]()
        self._opened = FrozenOrderedDict[Path, FrozenOrderedSet[Path]]()
        self._path: Path | None = None
        self._tool = _free_tool()
        addaudithook(lambda event, args: self._audit(event, args=args))

    def _codes(self, path: Path | None) -> FrozenList[CodeType]:
        return (
            self._ran.get(path, FrozenList())
            if path is not None
            else FrozenList()
        )

    def _add_codes(
        self, path: Path | None, *, codes: Sequence[CodeType]
    ) -> None:
        if path is not None:
            self._ran |= FrozenOrderedDict((
                (path, self._codes(path) + FrozenList(codes)),
            ))

    def _add_opened(self, path: Path, *, files: Sequence[Path]) -> None:
        opened = self._opened.get(path, FrozenOrderedSet())
        self._opened |= FrozenOrderedDict((
            (path, FrozenOrderedSet((*opened, *files))),
        ))

    def _audit(self, event: str, *, args: Sequence[object]) -> None:
        path = self._path
        if path is None or event != OPEN:
            return
        match args:
            case [target, *_] if (text := _text(target)) is not None:
                self._add_opened(path, files=(Path(text).absolute(),))
            case _:
                return

    def start(self) -> None:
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
        self._add_codes(self._path, codes=(code,))
        return monitoring.DISABLE

    def _enter(self, path: Path) -> None:
        if path == self._path:
            return
        self._path = path
        self._add_codes(path, codes=())
        self._add_opened(path, files=())
        monitoring.restart_events()

    def collect(self, collector: pytest.Collector) -> None:
        if isinstance(collector, pytest.Module):
            self._enter(collector.path)

    def set_up(
        self, fixturedef: pytest.FixtureDef[object]
    ) -> Generator[None, object, object]:
        path = self._path
        before = len(self._codes(path))
        found = yield
        name = fixturedef.argname
        run = FixtureRun(
            baseid=fixturedef.baseid, codes=self._codes(path)[before:]
        )
        self._fixtures |= FrozenOrderedDict((
            (name, FrozenList((*self._fixtures.get(name, ()), run))),
        ))
        return found

    def _fixtures_of(self, item: pytest.Function) -> FrozenList[FixtureRun]:
        return FrozenList(
            fixture
            for name in item.fixturenames
            for fixture in self._fixtures.get(name, ())
            if item.nodeid.startswith(fixture.baseid)
        )

    def _fixture_codes(self, item: pytest.Function) -> FrozenList[CodeType]:
        return FrozenList(
            code
            for fixture in self._fixtures_of(item)
            for code in fixture.codes
        )

    def run(self, item: pytest.Item) -> Generator[None, object, object]:
        self._enter(item.path)
        found = yield
        if isinstance(item, pytest.Function):
            self._add_codes(item.path, codes=self._fixture_codes(item))
        return found

    def finish(self) -> None:
        self._path = None
        self._stop()
        self._save(self._ran, self._opened)


RECORDER: Final = pytest.StashKey[Recorder]()


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(
    collector: pytest.Collector,
) -> Generator[None, pytest.CollectReport, pytest.CollectReport]:
    match collector.config.stash.get(RECORDER, None):
        case None:
            pass
        case recorder:
            recorder.collect(collector)
    return (yield)


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(
    fixturedef: pytest.FixtureDef[object], request: pytest.FixtureRequest
) -> Generator[None, object, object]:
    match request.config.stash.get(RECORDER, None):
        case None:
            return (yield)
        case recorder:
            return (yield from recorder.set_up(fixturedef))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(
    item: pytest.Item,
) -> Generator[None, object, object]:
    match item.config.stash.get(RECORDER, None):
        case None:
            return (yield)
        case recorder:
            return (yield from recorder.run(item))


def pytest_sessionfinish(session: pytest.Session) -> None:
    match session.config.stash.get(RECORDER, None):
        case None:
            pass
        case recorder:
            recorder.finish()
