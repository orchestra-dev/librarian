from asyncio import TaskGroup, create_subprocess_exec, to_thread, wait
from asyncio.subprocess import STDOUT
from collections.abc import Iterable, Iterator
from dataclasses import replace
from enum import Enum
from functools import partial
from itertools import islice
from os import environ, killpg
from pathlib import Path
from shutil import rmtree, which
from signal import SIGKILL
from sys import argv, stdout
from tempfile import mkdtemp
from time import monotonic
from typing import Final, assert_never, final

import std.record
from pydantic import TypeAdapter
from pygit2 import Oid, Repository, init_repository
from pygit2.enums import ResetMode, SortMode
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
    OrderedSet,
)
from std.effect import effect, threaded
from std.result import Ok, value

from librarian.core.holds import Commit
from librarian.core.keys import Key, Version
from librarian.core.observations import Refused
from librarian.core.outcomes import Observed
from librarian.core.recordings import file_cases
from librarian.core.tree import File, RepoPath, parse_path
from librarian.core.units import (
    Check,
    Recorded,
    RuleId,
    RuleTool,
    TestCase,
    Tool,
    ToolName,
    Unit,
)
from librarian.shell.application import (
    DB_ENV,
    CaseRun,
    Librarian,
    ModuleRun,
    SessionRuns,
    index_stale,
    recorded,
    share_run,
    sync_notes,
)
from librarian.shell.interfaces.library import Keys
from librarian.shell.runtime import run
from librarian.shell.wire import Listed
from tools._files import glob_paths
from tools.recording_cost import (
    RECORDER_MODULE,
    judged,
    known,
    noted_line,
    recording_keys,
)
from tools.replay_recorder import DUMP_ENV
from tools.replay_report import (
    HEADER,
    Cost,
    Options,
    Replay,
    Replayed,
    Skipped,
    Step,
    Stopped,
    Timings,
    chosen,
    cost_line,
    failed_tests,
    file_seconds,
    missed,
    node_id,
    options,
    passing,
    row,
    suite_files,
    summary,
)
lazy from librarian.core.reaches import UnitKey

USAGE: Final = (
    "usage: uv run python -m tools.replay"
    " [--commits N] [--budget SECONDS] [--commit-limit SECONDS]"
    " [--runs N]\n"
)


RAN_TO_END: Final[FrozenOrderedSet[int]] = FrozenOrderedSet((0, 1))


KEYED_TO_END: Final[FrozenOrderedSet[int]] = FrozenOrderedSet((0, 1, 5))


SYNCED: Final[FrozenOrderedSet[int]] = FrozenOrderedSet((0,))


NO_EXTRA: Final = FrozenOrderedDict[str, str]()


PYTEST: Final = FrozenList((
    "uv",
    "run",
    "--frozen",
    "-q",
    "pytest",
    "-q",
    "-rfE",
    "-p",
    "no:cacheprovider",
    "--durations=0",
    "--durations-min=0",
))


RECORDING: Final = FrozenList(("-p", "replay_recorder"))


SUITE: Final = FrozenList((
    "uv",
    "run",
    "--frozen",
    "-q",
    "pytest",
    "-q",
    "-p",
    "no:cacheprovider",
))


RECORDER: Final = FrozenList(("-p", "librarian.shell.interfaces.recorder"))


NOTES: Final = "refs/notes/librarian-"


REMOTE: Final = "origin"


UNKEYED: Final = "replay: the recording code could not be keyed"


COMMONDIR: Final = "commondir"


ALTERNATES: Final = Path("objects/info/alternates")


SYNC: Final = FrozenList(("uv", "sync", "--frozen", "-q"))


DROPPED_ENV: Final = FrozenOrderedSet(("VIRTUAL_ENV", "PYTHONPATH", DB_ENV))


PYTEST_CHECK: Final = Check(
    tool=Tool(name=ToolName("pytest"), version=Version("9")),
    rule=RuleTool(id=RuleId("pytest")),
    config=FrozenList(),
    reach=Recorded(),
)


@final
class MissingToolError(RuntimeError):
    def __init__(self, name: str) -> None:
        super().__init__(f"{name} is not on PATH")


@final
@std.record.record
class RanCode:
    co_filename: str
    co_name: str
    co_firstlineno: int


@final
@std.record.record
class RanCase:
    path: Path
    test: str
    case: str | None
    codes: Listed[RanCode]
    opened: Listed[str]


@final
@std.record.record
class RanModule:
    path: Path
    codes: Listed[RanCode]
    opened: Listed[str]


@final
@std.record.record
class RanSession:
    modules: Listed[RanModule]
    cases: Listed[RanCase]


DUMP: Final = TypeAdapter(RanSession)


@final
@std.record.record
class Finished:
    status: int
    output: str
    seconds: float


@final
@std.record.record
class OutOfTime:
    pass


@final
@std.record.record
class Scratch:
    root: Path
    tree: Path
    database: Path
    dumps: Path
    logs: Path


@final
@std.record.record
class TimeLimits:
    deadline: float
    per_commit: float


@final
class Context:
    def __init__(
        self,
        *,
        project: Path,
        scratch: Scratch,
        repository: Repository,
        librarian: Librarian,
        limits: TimeLimits,
    ) -> None:
        self.project = project
        self.scratch = scratch
        self.repository = repository
        self.librarian = librarian
        self.environment = _environment()
        self.limits = limits
        self.keys: Keys | None = None


@final
@std.record.record
class Launch:
    command: FrozenList[str]
    cwd: Path
    environment: FrozenOrderedDict[str, str]
    log: Path


@final
@std.record.record
class Runs:
    keyed: Finished
    full: Finished
    timings: Timings


@final
class Picked:
    def __init__(
        self,
        *,
        keys: Keys,
        units: OrderedMapping[str, Unit | None],
        selected: OrderedSet[str],
        timings: Timings,
    ) -> None:
        self.keys = keys
        self.units = units
        self.selected = selected
        self.timings = timings


def _executable(name: str) -> str:
    match which(name):
        case None:
            raise MissingToolError(name)
        case found:
            return found


@effect
async def _run_process(
    launch: Launch, *, deadline: float
) -> Ok[Finished | OutOfTime]:
    started = monotonic()
    program, *arguments = launch.command
    with launch.log.open("w", encoding="utf-8") as output:
        process = await create_subprocess_exec(
            _executable(program),
            *arguments,
            cwd=launch.cwd,
            env=launch.environment,
            stdout=output,
            stderr=STDOUT,
            start_new_session=True,
        )
        async with TaskGroup() as group:
            finished = group.create_task(process.wait())
            _, pending = await wait(
                (finished,), timeout=max(deadline - started, 0)
            )
            if pending:
                killpg(process.pid, SIGKILL)
                return Ok(OutOfTime())
    return Ok(
        Finished(
            status=finished.result(),
            output=launch.log.read_text(encoding="utf-8"),
            seconds=monotonic() - started,
        )
    )


def _environment() -> OrderedMapping[str, str]:
    return FrozenOrderedDict(
        (name, value)
        for name, value in environ.items()
        if name not in DROPPED_ENV
    )


def _run(launch: Launch, *, deadline: float) -> Finished | OutOfTime:
    return value(run(_run_process(launch, deadline=deadline)))


def _in_tree(
    command: Iterable[str],
    *,
    context: Context,
    log: str,
    extra: OrderedMapping[str, str],
) -> Finished | OutOfTime:
    launch = Launch(
        command=FrozenList(command),
        cwd=context.scratch.tree,
        environment=FrozenOrderedDict.of(context.environment) | extra,
        log=context.scratch.logs / log,
    )
    return _run(launch, deadline=context.limits.deadline)


def _rebuilt(librarian: Librarian) -> float:
    started = monotonic()
    if index_stale(librarian, staged=()):
        _ = librarian.build_index()
    return monotonic() - started


def _refreshed(librarian: Librarian, *, keys: Keys | None) -> Keys:
    match keys.refreshed() if keys is not None else Keys.opened(librarian):
        case Keys() as found:
            return found
        case failed:
            raise SystemExit(str(failed))


def _file_units(file: File, *, keys: Keys) -> Iterator[tuple[str, Unit | None]]:
    session = keys.session
    graph = session.graph
    match file_cases(
        file.path,
        graph=graph,
        collection=session.collection.for_path(file.path),
    ):
        case None:
            yield str(file.path), None
        case names:
            yield from (
                (
                    node_id(name.test),
                    Unit(
                        check=PYTEST_CHECK,
                        subject=TestCase(test=test, case=None),
                    ),
                )
                for name in names
                if (test := graph.by_id.get(name.test)) is not None
            )


def _units(
    keys: Keys, *, files: OrderedSequence[File]
) -> OrderedMapping[str, Unit | None]:
    return FrozenOrderedDict(
        pair for file in files for pair in _file_units(file, keys=keys)
    )


def _key(found: UnitKey | None) -> Key | None:
    return found if isinstance(found, str) else None


def _keys(
    keys: Keys, *, units: OrderedMapping[str, Unit | None]
) -> OrderedMapping[str, Key | None]:
    found = keys.static_unit_keys(
        unit for unit in units.values() if unit is not None
    )
    return FrozenOrderedDict(
        (node, _key(found.get(unit)) if unit is not None else None)
        for node, unit in units.items()
    )


@effect
async def _ran(dumps: Path) -> Ok[SessionRuns]:
    paths = value(await glob_paths(dumps, "*.json"))
    found = FrozenList([
        DUMP.validate_json(await to_thread(dump.read_bytes))
        for dump in sorted(paths)
    ])
    return Ok(
        SessionRuns(
            modules=FrozenList(
                ModuleRun(
                    path=each.path,
                    codes=FrozenList(each.codes),
                    opened=FrozenOrderedSet(Path(path) for path in each.opened),
                )
                for session in found
                for each in session.modules
            ),
            cases=FrozenList(
                CaseRun(
                    path=each.path,
                    test=each.test,
                    case=each.case,
                    codes=FrozenList(each.codes),
                    opened=FrozenOrderedSet(Path(path) for path in each.opened),
                )
                for session in found
                for each in session.cases
            ),
        )
    )


def _keyed(
    context: Context, *, commit: str, nodes: OrderedSequence[str]
) -> Finished | OutOfTime:
    if not nodes:
        return Finished(status=0, output="", seconds=0.0)
    dumps = context.scratch.dumps / commit
    dumps.mkdir(parents=True)
    return _in_tree(
        (*PYTEST, *RECORDING, *nodes),
        context=context,
        log=f"{commit}-keyed.log",
        extra=FrozenOrderedDict((
            ("PYTHONPATH", str(context.project / "tools")),
            (DUMP_ENV, str(dumps)),
        )),
    )


def _outcome(
    result: Finished | OutOfTime,
    *,
    commit: str,
    stage: str,
    ran_to_end: OrderedSet[int],
) -> Finished | Skipped | Stopped:
    match result:
        case OutOfTime():
            return Stopped(reason=f"out of budget in {stage}")
        case Finished(status=status) if status not in ran_to_end:
            return Skipped(commit=commit, reason=f"{stage} exited {status}")
        case Finished():
            return result
        case _:
            assert_never(result)


def _suite(context: Context, *, commit: str) -> Finished | Skipped | Stopped:
    match synced := _outcome(
        _in_tree(
            SYNC, context=context, log=f"{commit}-sync.log", extra=NO_EXTRA
        ),
        commit=commit,
        stage="uv sync",
        ran_to_end=SYNCED,
    ):
        case Finished():
            return _outcome(
                _in_tree(
                    PYTEST,
                    context=context,
                    log=f"{commit}-full.log",
                    extra=NO_EXTRA,
                ),
                commit=commit,
                stage="the suite",
                ran_to_end=RAN_TO_END,
            )
        case _:
            return synced


def _replayed(
    runs: Runs, *, commit: str, tests: int, ran: OrderedSet[str]
) -> Replayed:
    failed = FrozenOrderedSet(failed_tests(runs.full.output))
    return Replayed(
        commit=commit,
        keyed_status=runs.keyed.status,
        full_status=runs.full.status,
        tests=tests,
        ran=FrozenOrderedSet(ran),
        keyed_seconds=runs.keyed.seconds,
        full_seconds=runs.full.seconds,
        timings=runs.timings,
        failed=failed,
        missed=FrozenOrderedSet(missed(failed, ran=ran)),
        keyed_files=FrozenOrderedDict.of(file_seconds(runs.keyed.output)),
        full_files=FrozenOrderedDict.of(file_seconds(runs.full.output)),
    )


def _picked(context: Context, *, replay: Replay) -> Picked:
    refreshing = monotonic()
    keys = _refreshed(context.librarian, keys=context.keys)
    keying = monotonic()
    units = _units(keys, files=suite_files(keys.tree))
    selected = chosen(_keys(keys, units=units), passed=replay.passed)
    keyed = monotonic()
    return Picked(
        keys=keys,
        units=units,
        selected=selected,
        timings=Timings(
            rebuild=_rebuilt(context.librarian),
            refresh=keying - refreshing,
            keying=keyed - keying,
        ),
    )


def _record_run(librarian: Librarian, *, dumps: Path, commit: str) -> None:
    found = recorded(librarian, runs=value(run(_ran(dumps / commit))))
    librarian.graph.record(commit, recordings=found.recordings)
    share_run(librarian, run=commit)


def _by_keys(
    replay: Replay, *, context: Context, commit: str, full: Finished
) -> Replay:
    picked = _picked(context, replay=replay)
    keys, units, selected = picked.keys, picked.units, picked.selected
    keyed = _outcome(
        _keyed(context, commit=commit, nodes=FrozenList(selected)),
        commit=commit,
        stage="the keyed run",
        ran_to_end=KEYED_TO_END,
    )
    match keyed:
        case Stopped():
            return replace(replay, stopped=keyed)
        case Skipped():
            context.keys = keys
            return _then(replay, step=keyed)
        case Finished():
            pass
        case _:
            assert_never(keyed)
    recording = monotonic()
    if selected:
        _record_run(
            context.librarian, dumps=context.scratch.dumps, commit=commit
        )
    rekeyed = _keys(
        keys,
        units=FrozenOrderedDict(
            (node, unit) for node, unit in units.items() if node in selected
        ),
    )
    timings = replace(
        picked.timings, keying=picked.timings.keying + monotonic() - recording
    )
    step = _replayed(
        Runs(keyed=keyed, full=full, timings=timings),
        commit=commit,
        tests=len(units),
        ran=selected,
    )
    context.keys = keys
    return replace(
        _then(replay, step=step),
        passed=FrozenOrderedDict.of(
            passing(
                replay.passed,
                rekeyed=FrozenOrderedDict(
                    (node, key)
                    for node, key in rekeyed.items()
                    if key is not None
                ),
                failed=failed_tests(keyed.output),
            )
        ),
    )


def _after_suite(
    suite: Finished | Skipped | Stopped,
    *,
    context: Context,
    commit: str,
    replay: Replay,
) -> Replay:
    match suite:
        case Stopped():
            return replace(replay, stopped=suite)
        case Skipped():
            return _then(replay, step=suite)
        case Finished():
            return _by_keys(replay, context=context, commit=commit, full=suite)
        case _:
            assert_never(suite)


def _checkout(repository: Repository, *, commit: str) -> None:
    repository.reset(Oid(hex=commit), ResetMode.HARD)


def _objects(project: Repository) -> Path:
    git = Path(project.path)
    common = git / COMMONDIR
    shared = (git / common.read_text().strip()) if common.exists() else git
    return (shared / "objects").resolve()


def _clone(project: Repository, *, into: Path, at: str) -> Repository:
    clone = init_repository(into)
    alternates = Path(clone.path) / ALTERNATES
    alternates.parent.mkdir(parents=True, exist_ok=True)
    _ = alternates.write_text(f"{_objects(project)}\n", encoding="utf-8")
    repository = Repository(into)
    _checkout(repository, commit=at)
    return repository


def _step(replay: Replay, *, context: Context, commit: str) -> Replay:
    _checkout(context.repository, commit=commit)
    return _after_suite(
        _suite(context, commit=commit),
        context=context,
        commit=commit,
        replay=replay,
    )


def _then(replay: Replay, *, step: Step) -> Replay:
    return replace(replay, steps=FrozenList((*replay.steps, step)))


@effect
async def _scratch(project: Path) -> Ok[Scratch]:
    parent = project / ".claude"
    await to_thread(parent.mkdir, exist_ok=True)
    root = Path(await to_thread(mkdtemp, dir=parent))
    scratch = Scratch(
        root=root,
        tree=root / "tree",
        database=root / "state" / "graph.db",
        dumps=root / "dumps",
        logs=root / "logs",
    )
    for directory in (scratch.database.parent, scratch.dumps, scratch.logs):
        await to_thread(directory.mkdir, parents=True)
    return Ok(scratch)


def _timed(replay: Replay, *, context: Context, commit: str) -> Replay:
    started = monotonic()
    if started + replay.longest > context.limits.deadline:
        return replace(
            replay, stopped=Stopped(reason=f"out of budget before {commit[:7]}")
        )
    stepped = _step(replay, context=context, commit=commit)
    seconds = monotonic() - started
    if stepped.stopped is not None:
        return stepped
    *_, last = stepped.steps
    _ = stdout.write(f"{row(last)} | {seconds:.0f}s\n")
    _ = stdout.flush()
    timed = replace(stepped, longest=max(replay.longest, seconds))
    if seconds > context.limits.per_commit:
        return replace(
            timed, stopped=Stopped(reason=f"{commit[:7]} took {seconds:.0f}s")
        )
    return timed


def _replay(
    replay: Replay, *, context: Context, commits: Iterable[str]
) -> Replay:
    match FrozenList(commits):
        case [commit, *rest] if replay.stopped is None:
            return _replay(
                _timed(replay, context=context, commit=commit),
                context=context,
                commits=rest,
            )
        case _:
            return replay


def _librarian(scratch: Scratch) -> Librarian:
    database = FrozenOrderedDict[str, str](((DB_ENV, str(scratch.database)),))
    match Librarian.at(scratch.tree, environment=database):
        case None:
            raise SystemExit(USAGE)
        case librarian:
            return librarian


def _commits(repository: Repository, *, count: int) -> Iterator[str]:
    walker = repository.walk(repository.head.target, SortMode.TOPOLOGICAL)
    walker.simplify_first_parent()
    newest = FrozenList(str(commit.id) for commit in islice(walker, count))
    return reversed(newest)


class RunMode(Enum):
    PLAIN = "plain"
    RECORDED = "recorded"


def _suite_run(
    context: Context, *, run: int, mode: RunMode
) -> Finished | OutOfTime:
    name = mode.value
    return _in_tree(
        (*SUITE, *(RECORDER if mode is RunMode.RECORDED else ())),
        context=context,
        log=f"cost-{run}-{name}.log",
        extra=NO_EXTRA,
    )


def _timed_run(cost: Cost, *, context: Context, run: int) -> Cost | None:
    mode = RunMode.RECORDED if run % 2 else RunMode.PLAIN
    match _suite_run(context, run=run, mode=mode):
        case Finished(status=0, seconds=seconds) if mode is RunMode.RECORDED:
            return replace(cost, recorded=FrozenList((*cost.recorded, seconds)))
        case Finished(status=0, seconds=seconds):
            return replace(cost, plain=FrozenList((*cost.plain, seconds)))
        case _:
            return None


def _costs(cost: Cost, *, context: Context, runs: Iterable[int]) -> Cost:
    match FrozenList(runs):
        case [run, *rest]:
            match _timed_run(cost, context=context, run=run):
                case None:
                    return cost
                case found:
                    return _costs(found, context=context, runs=rest)
        case _:
            return cost


def _cost(context: Context, *, runs: int) -> Cost:
    if not runs:
        return Cost()
    match _in_tree(SYNC, context=context, log="cost-sync.log", extra=NO_EXTRA):
        case Finished(status=0):
            pass
        case _:
            return Cost()
    cost = _costs(Cost(), context=context, runs=FrozenList(range(runs * 2)))
    for name in FrozenList(context.repository.references):
        if name.startswith(NOTES):
            context.repository.references.delete(name)
    return cost


def _synced(project: Path) -> None:
    match sync_notes(project, remote=REMOTE, environment=environ):
        case None:
            raise SystemExit(USAGE)
        case Refused(kind=kind, reason=reason):
            _ = stdout.write(f"{kind.name} notes did not sync: {reason}\n")
        case _:
            pass


def _project_keys(project: Path) -> Keys:
    match Keys.at(project):
        case None:
            raise SystemExit(USAGE)
        case Keys() as keys:
            return keys
        case failed:
            raise SystemExit(str(failed))


def _observed(
    keys: Keys, *, wanted: Iterable[Key], cost: Cost, at: str
) -> None:
    match parse_path(RECORDER_MODULE):
        case RepoPath() as path:
            outcome = judged(cost, path=path)
        case failed:
            raise SystemExit(str(failed))
    match outcome:
        case None:
            return
        case _:
            observed = Observed(outcome=outcome, commit=Commit(at))
            for key in wanted:
                keys.observe(key, observed=observed)


def _keyed_cost(context: Context, *, runs: int, at: str) -> Cost:
    if not runs:
        return Cost()
    _synced(context.project)
    keys = _project_keys(context.project)
    match recording_keys(keys):
        case None:
            raise SystemExit(UNKEYED)
        case wanted:
            pass
    match known(keys, wanted=wanted):
        case None:
            pass
        case noted:
            _ = stdout.write(noted_line(noted))
            return Cost()
    cost = _cost(context, runs=runs)
    _ = stdout.write(cost_line(cost))
    _observed(keys, wanted=wanted, cost=cost, at=at)
    _synced(context.project)
    return cost


@final
@std.record.record
class Measured:
    cost: Cost
    replay: Replay


def replay_history(project: Path, *, chosen_options: Options) -> Measured:
    started = monotonic()
    scratch = value(run(_scratch(project)))
    try:
        project_repository = Repository(project)
        commits = _commits(project_repository, count=chosen_options.commits)
        repository = _clone(
            project_repository,
            into=scratch.tree,
            at=str(project_repository.head.target),
        )
        context = Context(
            project=project,
            scratch=scratch,
            repository=repository,
            librarian=_librarian(scratch),
            limits=TimeLimits(
                deadline=started + chosen_options.budget,
                per_commit=chosen_options.commit_limit,
            ),
        )
        cost = _keyed_cost(
            context,
            runs=chosen_options.runs,
            at=str(project_repository.head.target),
        )
        _ = stdout.write(" | ".join(HEADER) + " | wall\n")
        _ = stdout.flush()
        return Measured(
            cost=cost,
            replay=_replay(Replay(), context=context, commits=commits),
        )
    finally:
        value(run(threaded(partial(rmtree, scratch.root))))


def main(arguments: Iterable[str] | None = None) -> int:
    if arguments is None:
        return main(argv[1:])
    match options(arguments):
        case None:
            raise SystemExit(USAGE)
        case found:
            measured = replay_history(Path.cwd(), chosen_options=found)
            _ = stdout.write(summary(measured.replay))
            return 0
