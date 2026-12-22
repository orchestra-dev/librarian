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
lazy from librarian.core.recordings import Unrecorded, unrecorded_reason
lazy from librarian.shell.application import CaseRun, ModuleRun, SessionRuns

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
    codes: FrozenList[CodeType]


@final
@stateful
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


def collected_symbol(item: pytest.Item, *, root: Path) -> SymbolId | None:
    if not isinstance(item, pytest.Function) or not item.path.is_relative_to(
        root
    ):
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
        addaudithook(self._on_audit)

    def _on_audit(self, event: str, args: Iterable[object]) -> None:
        if event == OPEN and self._window is not None:
            self._audit(args)

    def _codes(self) -> FrozenList[CodeType]:
        window = self._window
        return window.codes if window is not None else FrozenList()

    def _audit(self, args: Iterable[object]) -> None:
        window = self._window
        if window is None:
            return
        match FrozenList(args):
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
        before = len(self._codes())
        found = yield
        name = fixturedef.argname
        run = FixtureRun(baseid=fixturedef.baseid, codes=self._codes()[before:])
        self._fixtures |= FrozenOrderedDict((
            (name, FrozenList((*self._fixtures.get(name, ()), run))),
        ))
        return found

    def _fixture_runs(self, item: pytest.Function) -> Iterator[FixtureRun]:
        return (
            fixture
            for name in item.fixturenames
            for fixture in self._fixtures.get(name, ())
            if item.nodeid.startswith(fixture.baseid)
        )

    def _fixture_codes(self, item: pytest.Function) -> Iterator[CodeType]:
        return (
            code
            for fixture in self._fixture_runs(item)
            for code in fixture.codes
        )

    def run(self, item: pytest.Item) -> Generator[None, object, object]:
        self._open()
        found = yield
        window = self._close()
        if isinstance(item, pytest.Function):
            run = CaseRun(
                path=item.path,
                test=_qualname(item),
                case=_case(item),
                codes=FrozenList((*window.codes, *self._fixture_codes(item))),
                opened=window.opened,
            )
            self._runs += FrozenList((run,))
        return found

    def _modules(self) -> Iterator[ModuleRun]:
        ran = FrozenOrderedSet(run.path for run in self._runs)
        return (
            ModuleRun(path=path, codes=window.codes, opened=window.opened)
            for path, window in self._collected.items()
            if path in ran
        )

    def finish(self) -> None:
        self._window = None
        self._stop()
        self._unrecorded = self._save(
            SessionRuns(modules=FrozenList(self._modules()), cases=self._runs)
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
            return (yield from recorder.collect(collector))


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(
    fixturedef: pytest.FixtureDef[object],
    request: pytest.FixtureRequest,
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


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter,
    config: pytest.Config,
) -> None:
    match config.stash.get(RECORDER, None):
        case None:
            pass
        case recorder:
            recorder.summarize(terminalreporter)
