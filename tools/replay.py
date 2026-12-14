from collections.abc import Container, Mapping, Sequence
from dataclasses import replace
from itertools import islice
from os import environ, killpg
from pathlib import Path
from shutil import rmtree, which
from signal import SIGKILL
from subprocess import STDOUT, Popen, TimeoutExpired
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
    OrderedSet,
)

from librarian.core.declarations import Misdeclared
from librarian.core.holds import Commit
from librarian.core.keys import IndexBehind, Key, Unlocked, Version
from librarian.core.observations import Refused
from librarian.core.outcomes import Observed
from librarian.core.packages import DuplicatePackage
from librarian.core.recordings import file_cases
from librarian.core.tree import File, InvalidPath, RepoPath, parse_path
from librarian.core.units import (
    Check,
    Recorded,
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
from librarian.shell.wire import Listed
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


RAN_TO_END: Final = FrozenOrderedSet((0, 1))


KEYED_TO_END: Final = FrozenOrderedSet((0, 1, 5))


SYNCED: Final = FrozenOrderedSet((0,))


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
    rule=RuleTool(id="pytest"),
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
    path: str
    test: str
    case: str | None
    codes: Listed[RanCode]
    opened: Listed[str]


@final
@std.record.record
class RanModule:
    path: str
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
class Context:
    project: Path
    scratch: Scratch
    repository: Repository
    librarian: Librarian
    environment: FrozenOrderedDict[str, str]
    deadline: float
    commit_limit: float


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
@std.record.record
class Picked:
    keys: Keys
    units: FrozenOrderedDict[str, Unit | None]
    selected: FrozenOrderedSet[str]
    timings: Timings


def _executable(name: str) -> str:
    match which(name):
        case None:
            raise MissingToolError(name)
        case found:
            return found


def _run(launch: Launch, *, deadline: float) -> Finished | OutOfTime:
    started = monotonic()
    program, *arguments = launch.command
    with launch.log.open("w", encoding="utf-8") as output:
        process = Popen(
            (_executable(program), *arguments),
            cwd=launch.cwd,
            env=launch.environment,
            stdout=output,
            stderr=STDOUT,
            start_new_session=True,
        )
        try:
            status = process.wait(max(deadline - started, 0))
        except TimeoutExpired:
            killpg(process.pid, SIGKILL)
            _ = process.wait()
            return OutOfTime()
    return Finished(
        status=status,
        output=launch.log.read_text(encoding="utf-8"),
        seconds=monotonic() - started,
    )


def _environment() -> FrozenOrderedDict[str, str]:
    return FrozenOrderedDict(
        (name, value)
        for name, value in environ.items()
        if name not in DROPPED_ENV
    )


def _in_tree(
    command: Sequence[str],
    *,
    context: Context,
    log: str,
    extra: Mapping[str, str],
) -> Finished | OutOfTime:
    launch = Launch(
        command=FrozenList(command),
        cwd=context.scratch.tree,
        environment=context.environment | FrozenOrderedDict.of(extra),
        log=context.scratch.logs / log,
    )
    return _run(launch, deadline=context.deadline)


def _rebuilt(librarian: Librarian) -> float:
    started = monotonic()
    if index_stale(librarian, staged=()):
        _ = librarian.build_index()
    return monotonic() - started


def _refreshed(librarian: Librarian, *, keys: Keys | None) -> Keys:
    match keys.refreshed() if keys is not None else Keys.opened(librarian):
        case (
            InvalidPath()
            | DuplicatePackage()
            | IndexBehind()
            | Unlocked()
            | Misdeclared() as failed
        ):
            raise SystemExit(str(failed))
        case keys:
            return keys


def _file_units(
    file: File, *, keys: Keys
) -> FrozenList[tuple[str, Unit | None]]:
    graph = keys.session.graph
    match file_cases(file.path, graph=graph):
        case None:
            return FrozenList(((str(file.path), None),))
        case names:
            return FrozenList(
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
    keys: Keys, *, files: Sequence[File]
) -> FrozenOrderedDict[str, Unit | None]:
    return FrozenOrderedDict(
        pair for file in files for pair in _file_units(file, keys=keys)
    )


def _key(found: UnitKey | None) -> Key | None:
    return found if isinstance(found, str) else None


def _keys(
    keys: Keys, *, units: Mapping[str, Unit | None]
) -> FrozenOrderedDict[str, Key | None]:
    found = keys.unit_keys(unit for unit in units.values() if unit is not None)
    return FrozenOrderedDict(
        (node, _key(found.get(unit)) if unit is not None else None)
        for node, unit in units.items()
    )


def _ran(dumps: Path) -> SessionRuns:
    found = FrozenList(
        DUMP.validate_json(dump.read_bytes())
        for dump in sorted(dumps.glob("*.json"))
    )
    return SessionRuns(
        modules=FrozenList(
            ModuleRun(
                path=Path(each.path),
                codes=FrozenList(each.codes),
                opened=FrozenOrderedSet(Path(path) for path in each.opened),
            )
            for session in found
            for each in session.modules
        ),
        cases=FrozenList(
            CaseRun(
                path=Path(each.path),
                test=each.test,
                case=each.case,
                codes=FrozenList(each.codes),
                opened=FrozenOrderedSet(Path(path) for path in each.opened),
            )
            for session in found
            for each in session.cases
        ),
    )


def _keyed(
    context: Context, *, commit: str, nodes: Sequence[str]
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
    ran_to_end: Container[int],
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
    failed = failed_tests(runs.full.output)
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
        missed=missed(failed, ran=ran),
        keyed_files=file_seconds(runs.keyed.output),
        full_files=file_seconds(runs.full.output),
    )


def _picked(librarian: Librarian, *, replay: Replay) -> Picked:
    refreshing = monotonic()
    keys = _refreshed(librarian, keys=replay.keys)
    keying = monotonic()
    units = _units(keys, files=suite_files(keys.tree))
    selected = chosen(_keys(keys, units=units), passed=replay.passed)
    keyed = monotonic()
    return Picked(
        keys=keys,
        units=units,
        selected=selected,
        timings=Timings(
            rebuild=_rebuilt(librarian),
            refresh=keying - refreshing,
            keying=keyed - keying,
        ),
    )


def _record_run(librarian: Librarian, *, dumps: Path, commit: str) -> None:
    found = recorded(librarian, runs=_ran(dumps / commit))
    librarian.graph.record(commit, recordings=found.recordings)
    share_run(librarian, run=commit)


def _by_keys(
    replay: Replay, *, context: Context, commit: str, full: Finished
) -> Replay:
    picked = _picked(context.librarian, replay=replay)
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
            return _then(replace(replay, keys=keys), step=keyed)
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
    return replace(
        _then(replay, step=step),
        keys=keys,
        passed=passing(
            replay.passed,
            rekeyed=FrozenOrderedDict(
                (node, key) for node, key in rekeyed.items() if key is not None
            ),
            failed=failed_tests(keyed.output),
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


def _scratch(project: Path) -> Scratch:
    parent = project / ".claude"
    parent.mkdir(exist_ok=True)
    root = Path(mkdtemp(dir=parent))
    scratch = Scratch(
        root=root,
        tree=root / "tree",
        database=root / "state" / "graph.db",
        dumps=root / "dumps",
        logs=root / "logs",
    )
    for directory in (scratch.database.parent, scratch.dumps, scratch.logs):
        directory.mkdir(parents=True)
    return scratch


def _timed(replay: Replay, *, context: Context, commit: str) -> Replay:
    started = monotonic()
    if started + replay.longest > context.deadline:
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
    if seconds > context.commit_limit:
        return replace(
            timed, stopped=Stopped(reason=f"{commit[:7]} took {seconds:.0f}s")
        )
    return timed


def _replay(
    replay: Replay, *, context: Context, commits: Sequence[str]
) -> Replay:
    match commits:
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


def _commits(repository: Repository, *, count: int) -> FrozenList[str]:
    walker = repository.walk(repository.head.target, SortMode.TOPOLOGICAL)
    walker.simplify_first_parent()
    newest = FrozenList(str(commit.id) for commit in islice(walker, count))
    return FrozenList(reversed(newest))


def _suite_run(
    context: Context, *, run: int, recorder: bool
) -> Finished | OutOfTime:
    name = "recorded" if recorder else "plain"
    return _in_tree(
        (*SUITE, *(RECORDER if recorder else ())),
        context=context,
        log=f"cost-{run}-{name}.log",
        extra=NO_EXTRA,
    )


def _timed_run(cost: Cost, *, context: Context, run: int) -> Cost | None:
    match _suite_run(context, run=run, recorder=run % 2 == 1):
        case Finished(status=0, seconds=seconds) if run % 2:
            return replace(cost, recorded=FrozenList((*cost.recorded, seconds)))
        case Finished(status=0, seconds=seconds):
            return replace(cost, plain=FrozenList((*cost.plain, seconds)))
        case _:
            return None


def _costs(cost: Cost, *, context: Context, runs: Sequence[int]) -> Cost:
    match runs:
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
    cost = _costs(Cost(), context=context, runs=range(runs * 2))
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
        case (
            InvalidPath()
            | DuplicatePackage()
            | IndexBehind()
            | Unlocked()
            | Misdeclared() as failed
        ):
            raise SystemExit(str(failed))
        case keys:
            return keys


def _observed(
    keys: Keys, *, wanted: Sequence[Key], cost: Cost, at: str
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
    scratch = _scratch(project)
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
            environment=_environment(),
            deadline=started + chosen_options.budget,
            commit_limit=chosen_options.commit_limit,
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
        rmtree(scratch.root)


def main(arguments: Sequence[str]) -> int:
    match options(arguments):
        case None:
            raise SystemExit(USAGE)
        case found:
            measured = replay_history(Path.cwd(), chosen_options=found)
            _ = stdout.write(summary(measured.replay))
            return 0


if __name__ == "__main__":
    raise SystemExit(main(argv[1:]))
