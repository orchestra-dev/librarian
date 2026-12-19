from asyncio import to_thread
from collections.abc import Callable, Generator, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from functools import cache, partial
from inspect import currentframe
from os import getpid, sep
from pathlib import Path
from shlex import quote, split
from sys import argv, monitoring, stdout
from tempfile import TemporaryDirectory
from time import monotonic
from types import CodeType, FrameType
from typing import Final, final

import pytest
from coverage import Coverage, CoverageData
from pydantic import TypeAdapter
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedCollection,
    OrderedMapping,
    OrderedSequence,
    OrderedSet,
)
from std.effect import effect, threaded
from std.record import record
from std.result import Ok, value

from librarian.core.edges import ALL_KINDS
from librarian.core.grouping import group
from librarian.core.keys import Snapshot
from librarian.core.selection import Closure, One, Uses, all_symbols, select
from librarian.core.symbols import (
    ID_SEPARATOR,
    QUALIFIER,
    Function,
    Position,
    Symbol,
    SymbolId,
    parse_symbol_id,
)
from librarian.core.tree import InvalidPath, RepoPath, parse_path
from librarian.shell.application import DB_ENV, Librarian
from librarian.shell.runtime import run
from librarian.shell.wire import Listed
from tools._files import glob_paths

OPTION: Final = "--measure-into"
PLUGIN: Final = "tools.measure"
LINES: Final = "lines"
CALLS: Final = "calls-"
SOURCES: Final = FrozenList(("src", "tests"))
PARAMETERS: Final = "["
WIDTH: Final = 10
TOOL: Final = monitoring.PROFILER_ID
NO_IDS: Final = FrozenOrderedSet[SymbolId]()
NO_CALLERS: Final = FrozenOrderedDict[SymbolId, FrozenOrderedSet[str]]()
CONTEXT: Final = ContextVar[str]("measure_context", default="")
USAGE: Final = (
    "usage: uv run python -m tools.measure run [report.json]\n"
    "       uv run python -m tools.measure compare <a.json> <b.json>\n"
)
DEFAULT_REPORT: Final = Path(".librarian/measure.json")
HEADER: Final = FrozenList((
    "level",
    "rows",
    "reached",
    "executed",
    "never run",
    "misses",
))


@final
@record
class Call:
    context: str
    callee: str
    callee_line: int
    caller: str
    caller_line: int


CALL: Final = TypeAdapter(Call)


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
        if context and _ours(code.co_filename, roots=self.roots):
            match _caller(_parent(_parent(currentframe())), roots=self.roots):
                case None:
                    pass
                case frame:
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


@final
@record
class Miss:
    function: str
    called_from: Listed[str]


@final
@record
class Row:
    name: str
    reached: int
    executed: int
    never_run: int
    misses: Listed[Miss]


@final
@record
class Report:
    tests: Listed[Row]
    files: Listed[Row]


REPORT: Final = TypeAdapter(Report)

type Callers = OrderedMapping[SymbolId, FrozenOrderedSet[str]]


@final
@record
class Run:
    test: SymbolId
    reached: FrozenOrderedSet[SymbolId]
    executed: FrozenOrderedSet[SymbolId]
    callers: FrozenOrderedDict[SymbolId, FrozenOrderedSet[str]]


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(OPTION, default=None)


def _ours(filename: str, *, roots: Iterable[str]) -> bool:
    return any(filename.startswith(root) for root in roots)


def _caller(
    frame: FrameType | None, *, roots: OrderedSequence[str]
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
    with (into / f"{CALLS}{getpid()}.jsonl").open("ab") as calls:
        _ = calls.write(CALL.dump_json(call) + b"\n")


def _record(root: Path, *, into: Path) -> Recorder:
    roots = FrozenList(f"{root / source}{sep}" for source in SOURCES)
    coverage = Coverage(
        data_file=str(into / LINES),
        data_suffix=True,
        source=FrozenList(roots),
        config_file=False,
    )
    coverage.set_option("run:core", "ctrace")
    recorder = Recorder(
        coverage=coverage, roots=roots, record=cache(partial(_write, into=into))
    )
    monitoring.use_tool_id(TOOL, PLUGIN)
    _ = monitoring.register_callback(TOOL, monitoring.events.PY_START, recorder)
    monitoring.set_events(TOOL, monitoring.events.PY_START)
    coverage.start()
    return recorder


def pytest_configure(config: pytest.Config) -> None:
    match config.getoption(OPTION):
        case str() as into:
            _ = config.stash.setdefault(
                RECORDER, _record(config.rootpath, into=Path(into))
            )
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


def node_symbol(nodeid: str) -> SymbolId | None:
    path, _, rest = nodeid.partition(ID_SEPARATOR)
    name, _, _ = rest.partition(PARAMETERS)
    match parse_symbol_id(
        f"{path}{ID_SEPARATOR}{name.replace(ID_SEPARATOR, QUALIFIER)}"
    ):
        case SymbolId() as found:
            return found
        case _:
            return None


def _start(function: Function) -> Position:
    return function.span.start


def body_of(functions: Iterable[Function], *, line: int) -> Function | None:
    inside = (
        function
        for function in functions
        if function.name_at.line < line <= function.span.end.line
    )
    return max(inside, key=_start, default=None)


def defined_at(functions: Iterable[Function], *, line: int) -> Function | None:
    return next(
        (
            function
            for function in functions
            if function.span.start.line <= line <= function.name_at.line
        ),
        None,
    )


def row(
    name: str,
    *,
    reached: OrderedSet[SymbolId],
    executed: OrderedSet[SymbolId],
    callers: Callers,
) -> Row:
    return Row(
        name=name,
        reached=len(reached),
        executed=len(executed),
        never_run=len(reached - executed),
        misses=FrozenList(
            Miss(
                function=str(missed),
                called_from=FrozenList(callers.get(missed, ())),
            )
            for missed in executed - reached
        ),
    )


def _union[T](sets: Iterable[OrderedSet[T]]) -> OrderedSet[T]:
    return FrozenOrderedSet(item for found in sets for item in found)


def _pairs(callers: Callers) -> Iterator[tuple[SymbolId, str]]:
    return (
        (callee, caller)
        for callee, found in callers.items()
        for caller in found
    )


def _merged(
    callers: Iterable[Callers],
) -> Callers:
    return group(
        FrozenList(pair for found in callers for pair in _pairs(found))
    )


def file_row(path: RepoPath, *, runs: OrderedCollection[Run]) -> Row:
    seeds = FrozenOrderedSet(run.test for run in runs)
    return row(
        str(path),
        reached=_union(run.reached for run in runs) - seeds,
        executed=_union(run.executed for run in runs) - seeds,
        callers=_merged(run.callers for run in runs),
    )


def _total(level: str, *, rows: OrderedSequence[Row]) -> FrozenList[str]:
    return FrozenList((
        level,
        str(len(rows)),
        str(sum(found.reached for found in rows)),
        str(sum(found.executed for found in rows)),
        str(sum(found.never_run for found in rows)),
        str(sum(len(found.misses) for found in rows)),
    ))


def _levels(report: Report) -> Iterator[tuple[str, Row]]:
    return (
        (level, found)
        for level, rows in (("test", report.tests), ("file", report.files))
        for found in rows
    )


@final
@record
class Missed:
    level: str
    name: str
    miss: Miss

    @property
    def where(self) -> str:
        return f"{self.level} {self.name}: {self.miss.function}"

    @property
    def line(self) -> str:
        return f"{self.where} <- {', '.join(self.miss.called_from) or '?'}"


def _misses(report: Report) -> Iterator[Missed]:
    return (
        Missed(level=level, name=found.name, miss=miss)
        for level, found in _levels(report)
        for miss in found.misses
    )


def table(report: Report) -> str:
    lines = FrozenList((
        HEADER,
        _total("test", rows=report.tests),
        _total("test file", rows=report.files),
    ))
    summary = (" | ".join(cell.rjust(WIDTH) for cell in line) for line in lines)
    misses = (missed.line for missed in _misses(report))
    return "\n".join((*summary, "", *misses))


def new_misses(before: Report, *, after: Report) -> OrderedSequence[str]:
    known = FrozenOrderedSet(missed.where for missed in _misses(before))
    return FrozenList(
        missed.line for missed in _misses(after) if missed.where not in known
    )


def _repo_path(file: str, *, root: Path) -> RepoPath | None:
    match parse_path(Path(file).relative_to(root).as_posix()):
        case InvalidPath():
            return None
        case found:
            return found


def _pytest(into: Path) -> int:
    return pytest.main(
        split(f"-q -p no:cacheprovider -p {PLUGIN} {OPTION} {quote(str(into))}")
    )


def _index(root: Path, *, into: Path) -> Librarian:
    database = FrozenOrderedDict[str, str](((DB_ENV, str(into / "graph.db")),))
    match Librarian.at(root, environment=database):
        case None:
            raise SystemExit(USAGE)
        case found:
            _ = found.build_index()
            _ = found.refresh()
            return found


def _functions(
    symbols: Iterable[Symbol],
) -> OrderedMapping[RepoPath, FrozenOrderedSet[Function]]:
    return group(
        FrozenList(
            (symbol.id.path, symbol)
            for symbol in symbols
            if isinstance(symbol, Function)
        )
    )


def _data(data_file: Path) -> CoverageData:
    data = CoverageData(str(data_file))
    data.read()
    return data


def _file_runs(
    data: CoverageData, *, measured: str, functions: Iterable[Function]
) -> Iterator[tuple[str, SymbolId]]:
    return (
        (context, function.id)
        for line, contexts in data.contexts_by_lineno(measured).items()
        if (function := body_of(functions, line=line)) is not None
        for context in contexts
    )


def _data_runs(
    data: CoverageData,
    *,
    root: Path,
    functions: OrderedMapping[RepoPath, FrozenOrderedSet[Function]],
) -> Iterator[tuple[str, SymbolId]]:
    return (
        pair
        for measured in data.measured_files()
        if (path := _repo_path(measured, root=root)) is not None
        for pair in _file_runs(
            data, measured=measured, functions=functions.get(path, ())
        )
    )


def _executed(
    paths: Iterable[Path],
    *,
    root: Path,
    functions: OrderedMapping[RepoPath, FrozenOrderedSet[Function]],
) -> OrderedMapping[str, FrozenOrderedSet[SymbolId]]:
    return group(
        FrozenList(
            FrozenOrderedSet(
                pair
                for data in map(_data, paths)
                for pair in _data_runs(data, root=root, functions=functions)
            )
        )
    )


def _resolved(
    call: Call,
    *,
    root: Path,
    functions: OrderedMapping[RepoPath, FrozenOrderedSet[Function]],
) -> tuple[str, tuple[SymbolId, str]] | None:
    match (
        _repo_path(call.callee, root=root),
        _repo_path(call.caller, root=root),
    ):
        case (RepoPath() as path, RepoPath() as caller):
            match defined_at(functions.get(path, ()), line=call.callee_line):
                case None:
                    return None
                case function:
                    return call.context, (
                        function.id,
                        f"{caller}:{call.caller_line}",
                    )
        case _:
            return None


@effect
async def _calls(into: Path) -> Ok[OrderedSequence[Call]]:
    paths = value(await glob_paths(into, f"{CALLS}*.jsonl"))
    return Ok(
        FrozenList([
            CALL.validate_json(line)
            for found in paths
            for line in (await to_thread(found.read_bytes)).splitlines()
        ])
    )


def _callers(
    into: Path,
    *,
    root: Path,
    functions: OrderedMapping[RepoPath, FrozenOrderedSet[Function]],
) -> OrderedMapping[str, Callers]:
    resolved = FrozenList(
        found
        for call in value(run(_calls(into)))
        if (found := _resolved(call, root=root, functions=functions))
        is not None
    )
    return FrozenOrderedDict(
        (context, group(FrozenList(pairs)))
        for context, pairs in group(resolved).items()
    )


def _reached(seed: Symbol, *, snapshot: Snapshot) -> OrderedSet[SymbolId]:
    walk = Closure(
        step=Uses(
            kinds=ALL_KINDS,
            of=One(symbol=seed),
            within=all_symbols(snapshot.tree),
        )
    )
    return FrozenOrderedSet(
        found.id
        for found in select(walk, tree=snapshot.tree, graph=snapshot.graph)
        if isinstance(found, Function) and found.id != seed.id
    )


def _run(
    seed: Symbol,
    *,
    snapshot: Snapshot,
    contexts: Iterable[str],
    executed: OrderedMapping[str, FrozenOrderedSet[SymbolId]],
    callers: OrderedMapping[str, Callers],
) -> Run:
    ran = FrozenList(contexts)
    return Run(
        test=seed.id,
        reached=FrozenOrderedSet(_reached(seed, snapshot=snapshot)),
        executed=_union(executed.get(context, NO_IDS) for context in ran)
        - FrozenOrderedSet((seed.id,)),
        callers=FrozenOrderedDict.of(
            _merged(callers.get(context, NO_CALLERS) for context in ran)
        ),
    )


def _runs(
    snapshot: Snapshot,
    *,
    executed: OrderedMapping[str, FrozenOrderedSet[SymbolId]],
    callers: OrderedMapping[str, Callers],
) -> OrderedSequence[Run]:
    tests = group(
        FrozenList(
            (test, context)
            for context in executed
            if (test := node_symbol(context)) is not None
        )
    )
    return FrozenList(
        _run(
            seed,
            snapshot=snapshot,
            contexts=contexts,
            executed=executed,
            callers=callers,
        )
        for test, contexts in tests.items()
        if (seed := snapshot.graph.by_id.get(test)) is not None
    )


def _snapshot(librarian: Librarian) -> Snapshot:
    match librarian.keys():
        case Snapshot() as snapshot:
            return snapshot
        case failed:
            raise SystemExit(str(failed))


def measure(root: Path) -> Report:
    scratch_root = root / DEFAULT_REPORT.parent
    scratch_root.mkdir(exist_ok=True)
    with value(
        run(threaded(partial(TemporaryDirectory, dir=scratch_root)))
    ) as scratch:
        into = Path(scratch)
        with ThreadPoolExecutor() as pool:
            indexed = pool.submit(_index, root, into=into)
            status = _pytest(into)
            librarian = indexed.result()
        if status not in {0, 1}:
            raise SystemExit(status)
        functions = _functions(librarian.graph.stored_symbols())
        runs = _runs(
            _snapshot(librarian),
            executed=_executed(
                value(run(glob_paths(into, f"{LINES}.*"))),
                root=root,
                functions=functions,
            ),
            callers=_callers(into, root=root, functions=functions),
        )
    by_file = group(FrozenList((run.test.path, run) for run in runs))
    return Report(
        tests=FrozenList(
            row(
                str(run.test),
                reached=run.reached,
                executed=run.executed,
                callers=run.callers,
            )
            for run in runs
        ),
        files=FrozenList(
            file_row(path, runs=found) for path, found in by_file.items()
        ),
    )


@effect
async def _read(path: str) -> Ok[Report]:
    return Ok(REPORT.validate_json(await to_thread(Path(path).read_bytes)))


@effect
async def _write_report(target: Path, *, report: Report) -> Ok[None]:
    await to_thread(target.parent.mkdir, parents=True, exist_ok=True)
    _ = await to_thread(target.write_bytes, REPORT.dump_json(report, indent=2))
    return Ok(None)


def main(arguments: Iterable[str] | None = None) -> int:
    if arguments is None:
        return main(argv[1:])
    match FrozenList(arguments):
        case ["run", *rest] if len(rest) <= 1:
            started = monotonic()
            target = Path(next(iter(rest), DEFAULT_REPORT))
            report = measure(Path.cwd())
            value(run(_write_report(target, report=report)))
            elapsed = monotonic() - started
            _ = stdout.write(
                f"{table(report)}\n\nwrote {target} in {elapsed:.0f}s\n"
            )
            return 0
        case ["compare", before, after]:
            found = new_misses(
                value(run(_read(before))), after=value(run(_read(after)))
            )
            _ = stdout.write("\n".join(found or ("no new misses",)) + "\n")
            return 1 if found else 0
        case _:
            raise SystemExit(USAGE)


if __name__ == "__main__":
    raise SystemExit(main())
