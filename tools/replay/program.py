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
from sys import stdout
from tempfile import mkdtemp
from time import monotonic
from typing import Final, assert_never, final

import std.record
from pydantic import TypeAdapter, ValidationError
from pygit2 import Oid, Repository, init_repository
from pygit2.enums import ResetMode, SortMode
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.effect import effect, threaded
from std.files import read_bytes
from std.result import Ok, catching, value

from librarian.core.holds import Commit
from librarian.core.keys import Invocation, Key, Version
from librarian.core.observations import Refused
from librarian.core.outcomes import NonDeterministic, Noted, Observed, Passed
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
from librarian.shell import pytest_audit
from librarian.shell.application import (
    DB_ENV,
    CaseRun,
    Librarian,
    ModuleRun,
    SessionRuns,
    recorded,
    sync_notes,
)
from librarian.shell.interfaces.library import Keys
from librarian.shell.runtime import run
from librarian.shell.wire import Listed
from tools._files import glob_paths
from tools.measure_verification.keying import MeasuredApplication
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
    compare,
    cost_line,
    file_seconds,
    node_id,
    options,
    passed_cases,
    row,
    suite_files,
    summary,
)
from tools.replay_results import (
    RESULT_ENV,
    RESULTS,
    CaseResult,
    Outcome,
    Suite,
)
lazy from librarian.core.reaches import UnitKey

USAGE: Final = (
    "usage: uv run python -m tools.replay [--correctness]\n"
    "   or: uv run python -m tools.replay"
    " [--commits N] [--budget SECONDS] [--commit-limit SECONDS]"
    " [--runs N]\n"
)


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
RESULT_PLUGIN: Final = ("-p", "replay_results", "-p", "xdist", "-n", "0")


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


DROPPED_ENV: Final = FrozenOrderedSet((
    "VIRTUAL_ENV",
    "PYTHONPATH",
    DB_ENV,
    "PYTEST_ADDOPTS",
    "PYTEST_PLUGINS",
))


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
@std.record.record
class ReplayEnvironment:
    project: Path
    variables: FrozenOrderedDict[str, str]


@final
class Context:
    def __init__(
        self,
        *,
        scratch: Scratch,
        repository: Repository,
        librarian: Librarian,
        limits: TimeLimits,
        environment: ReplayEnvironment,
    ) -> None:
        self.project = environment.project
        self.scratch = scratch
        self.repository = repository
        self.measured = MeasuredApplication(application=librarian)
        self.environment = environment.variables
        self.limits = limits
        self.keys: Keys | None = None
        self.passes = FrozenOrderedDict[Key, FrozenList[CaseResult]]()


@final
@std.record.record
class Launch:
    command: FrozenList[str]
    cwd: Path
    environment: FrozenOrderedDict[str, str]
    log: Path


@final
@std.record.record
class PytestRun:
    process: Finished
    suite: Suite


@final
@std.record.record
class Fresh:
    first: PytestRun
    second: PytestRun


@final
@std.record.record
class Selection:
    selected: FrozenList[str]
    reused: FrozenList[CaseResult]
    uncertain: FrozenOrderedDict[str, str]


@final
class Picked:
    def __init__(
        self,
        *,
        keys: Keys,
        keyed: OrderedMapping[str, UnitKey | None],
        selection: Selection,
        timings: Timings,
    ) -> None:
        self.keys = keys
        self.keyed = keyed
        self.selection = selection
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


def replay_environment() -> OrderedMapping[str, str]:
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


def _refreshed(librarian: MeasuredApplication, *, keys: Keys | None) -> Keys:
    match keys.refreshed() if keys is not None else Keys.opened(librarian):
        case Keys() as found:
            return found
        case failed:
            raise SystemExit(str(failed))


def _file_units(
    file: File, *, keys: Keys, check: Check
) -> Iterator[tuple[str, Unit | None]]:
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
                        check=check,
                        subject=TestCase(test=test, case=None),
                    ),
                )
                for name in names
                if (test := graph.by_id.get(name.test)) is not None
            )


def _units(keys: Keys, *, check: Check) -> OrderedMapping[str, Unit | None]:
    return FrozenOrderedDict(
        pair
        for file in suite_files(keys.tree, collection=keys.session.collection)
        for pair in _file_units(file, keys=keys, check=check)
    )


def _keys(
    keys: Keys, *, units: OrderedMapping[str, Unit | None]
) -> OrderedMapping[str, UnitKey | None]:
    found = keys.analysis.static_unit_keys(
        unit for unit in units.values() if unit is not None
    )
    return FrozenOrderedDict(
        (node, found.get(unit) if unit is not None else None)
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


def _without_report(result: Finished) -> Suite:
    return Suite(
        cases=FrozenList(),
        problem=f"no case report (pytest exited {result.status})",
    )


def _pytest(
    context: Context,
    command: OrderedSequence[str],
    *,
    label: str,
    nodes: OrderedSequence[str] | None = None,
) -> PytestRun | OutOfTime:
    if nodes is not None and not nodes:
        return PytestRun(
            process=Finished(status=0, output="", seconds=0.0),
            suite=Suite(cases=FrozenList()),
        )
    target = context.scratch.logs / f"{label}.json"
    recording = context.scratch.dumps / label
    if nodes is not None:
        value(run(threaded(partial(recording.mkdir, parents=True))))
    match result := _in_tree(
        (
            *command,
            *RESULT_PLUGIN,
            *(RECORDING if nodes is not None else ()),
            *(nodes or ()),
        ),
        context=context,
        log=f"{label}.log",
        extra=FrozenOrderedDict((
            ("PYTHONPATH", str(context.project / "tools")),
            (RESULT_ENV, str(target)),
            (DUMP_ENV, str(recording)),
            ("PYTHONDONTWRITEBYTECODE", "1"),
        )),
    ):
        case OutOfTime():
            return result
        case Finished():
            match run(read_bytes(target)) >> catching(ValidationError)(
                RESULTS.validate_json
            ):
                case Ok(suite):
                    return PytestRun(process=result, suite=suite)
                case _:
                    return PytestRun(
                        process=result,
                        suite=_without_report(result),
                    )
        case _:
            assert_never(result)


def _fresh(
    context: Context, command: OrderedSequence[str], *, label: str
) -> Fresh | OutOfTime:
    match _pytest(context, command, label=f"{label}-full"):
        case OutOfTime() as timed:
            return timed
        case first:
            match _pytest(context, command, label=f"{label}-repeat"):
                case OutOfTime() as timed:
                    return timed
                case second:
                    return Fresh(first=first, second=second)


def _replayed(
    picked: Picked,
    *,
    fresh: Fresh,
    keyed: PytestRun,
    commit: str,
) -> Replayed:
    full = fresh.first
    return Replayed(
        commit=commit,
        keyed_status=keyed.process.status,
        full_status=full.process.status,
        tests=len(picked.keyed),
        ran=FrozenOrderedSet(picked.selection.selected),
        keyed_seconds=keyed.process.seconds,
        full_seconds=full.process.seconds,
        timings=picked.timings,
        failed=FrozenOrderedSet(
            case.node
            for case in full.suite.cases
            if case.outcome in {Outcome.FAILED, Outcome.ERROR}
        ),
        comparison=compare(
            full.suite,
            repeated=fresh.second.suite,
            ran=keyed.suite,
            reused=picked.selection.reused,
        ),
        fresh=full.suite,
        executed=keyed.suite,
        reused=picked.selection.reused,
        uncertain=picked.selection.uncertain,
        keyed_files=FrozenOrderedDict.of(file_seconds(keyed.process.output)),
        full_files=FrozenOrderedDict.of(file_seconds(full.process.output)),
    )


def _uncertainty(
    node: str, key: UnitKey | None, *, noted: OrderedMapping[Key, Noted | None]
) -> str | None:
    match key:
        case str():
            return (
                "conflicting observations"
                if isinstance(noted.get(key), NonDeterministic)
                else None
            )
        case None:
            return f"no function key for {node}"
        case _:
            return str(key)


def _passed_observation(noted: Noted | None) -> bool:
    return isinstance(noted, Observed) and isinstance(noted.outcome, Passed)


def _picked(context: Context, *, check: Check) -> Picked:
    refreshing = monotonic()
    keys = _refreshed(context.measured, keys=context.keys)
    keying = monotonic()
    units = _units(keys, check=check)
    keyed = _keys(keys, units=units)
    noted = keys.outcomes(key for key in keyed.values() if isinstance(key, str))
    ready = FrozenOrderedDict(
        (key, cases)
        for key, outcome in noted.items()
        if _passed_observation(outcome) and (cases := context.passes.get(key))
    )
    reused = FrozenOrderedDict(
        (node, cases)
        for node, key in keyed.items()
        if isinstance(key, str) and (cases := ready.get(key))
    )
    selected = FrozenList(node for node in units if node not in reused)
    uncertain = FrozenOrderedDict(
        (node, reason)
        for node, key in keyed.items()
        if node not in reused
        and (reason := _uncertainty(node, key, noted=noted))
    )
    elapsed = monotonic() - keying
    return Picked(
        keys=keys,
        keyed=keyed,
        selection=Selection(
            selected=selected,
            reused=FrozenList(
                case for cases in reused.values() for case in cases
            ),
            uncertain=uncertain,
        ),
        timings=Timings(
            rebuild=context.measured.index_seconds,
            refresh=keying - refreshing - context.measured.index_seconds,
            keying=elapsed,
        ),
    )


def _record_run(librarian: Librarian, *, dumps: Path, label: str) -> None:
    found = recorded(librarian, runs=value(run(_ran(dumps / label))))
    librarian.graph.record(label, recordings=found.recordings)


def _passes(
    picked: Picked, *, executed: Suite
) -> OrderedMapping[Key, FrozenList[CaseResult]]:
    cases = passed_cases(executed)
    return FrozenOrderedDict(
        (key, seen)
        for node in picked.selection.selected
        if isinstance(key := picked.keyed.get(node), str)
        and (seen := cases.get(node))
    )


def _remember(
    context: Context,
    picked: Picked,
    *,
    keyed: PytestRun,
    label: str,
    commit: str,
) -> None:
    selected = picked.selection.selected
    if not selected or keyed.suite.problem:
        return
    _record_run(
        context.measured.application, dumps=context.scratch.dumps, label=label
    )
    passed = _passes(picked, executed=keyed.suite)
    picked.keys.observe_all(
        FrozenOrderedDict(
            (key, Observed(outcome=Passed(), commit=Commit(commit)))
            for key in passed
        )
    )
    context.passes |= passed


def _pytest_version(
    context: Context, command: OrderedSequence[str], *, label: str
) -> Version | Stopped:
    result = _in_tree(
        (*command, "--version"),
        context=context,
        log=f"{label}-version.log",
        extra=NO_EXTRA,
    )
    if isinstance(result, OutOfTime):
        return Stopped(
            reason=f"{label}: out of budget checking the pytest version"
        )
    if result.status != 0:
        return Stopped(
            reason=f"{label}: pytest --version exited {result.status}"
        )
    _, _, version = result.output.strip().rpartition("pytest ")
    return Version(version)


def _check(command: OrderedSequence[str], *, version: Version) -> Check:
    return replace(
        PYTEST_CHECK,
        tool=replace(PYTEST_CHECK.tool, version=version),
        invocation=Invocation(arguments=FrozenList((*command, *RESULT_PLUGIN))),
    )


NO_BASELINE: Final = "the audit requires a baseline snapshot"
AUDIT_TIMEOUT: Final = "out of budget auditing the baseline"


def audit_baseline(
    context: Context, *, command: OrderedSequence[str], step: Replayed
) -> pytest_audit.AuditResult:
    keys = context.keys
    if keys is None:
        raise SystemExit(NO_BASELINE)
    check = _check(command, version=Version(step.fresh.version))
    request = keys.pytest.prepare_audit(
        (
            unit
            for unit in _units(keys, check=check).values()
            if unit is not None
        ),
        root=context.scratch.tree,
        directory=context.scratch.logs,
    )
    finished = _in_tree(
        (
            *command,
            *RESULT_PLUGIN,
            "-p",
            "librarian.shell.interfaces.pytest_reads",
        ),
        context=context,
        log="audit.log",
        extra=FrozenOrderedDict((
            ("PYTHONPATH", str(context.project / "tools")),
            *request.environment.items(),
            ("PYTHONDONTWRITEBYTECODE", "1"),
        )),
    )
    if isinstance(finished, OutOfTime):
        raise SystemExit(AUDIT_TIMEOUT)
    return keys.pytest.audit(
        pytest_audit.PytestRun(request=request, status=finished.status),
        commit=Commit(step.commit),
    )


def replay_revision(
    context: Context,
    command: OrderedSequence[str],
    *,
    commit: str,
    label: str,
) -> Replayed | Stopped:
    match _pytest_version(context, command, label=label):
        case Stopped() as stopped:
            return stopped
        case version:
            pass
    check = _check(command, version=version)
    picked = _picked(context, check=check)
    match _pytest(
        context,
        command,
        label=f"{label}-keyed",
        nodes=picked.selection.selected,
    ):
        case OutOfTime():
            return Stopped(reason=f"{label}: out of budget in the keyed run")
        case keyed:
            pass
    match _fresh(context, command, label=label):
        case OutOfTime():
            return Stopped(reason=f"{label}: out of budget in fresh runs")
        case fresh:
            pass
    context.keys = picked.keys
    step = _replayed(picked, fresh=fresh, keyed=keyed, commit=commit)
    if not step.comparison.agrees:
        return step
    recording = monotonic()
    _remember(
        context, picked, keyed=keyed, label=f"{label}-keyed", commit=commit
    )
    timings = replace(
        picked.timings, keying=picked.timings.keying + monotonic() - recording
    )
    return replace(step, timings=timings)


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
    match _in_tree(
        SYNC, context=context, log=f"{commit}-sync.log", extra=NO_EXTRA
    ):
        case OutOfTime():
            return replace(
                replay, stopped=Stopped(reason="out of budget in uv sync")
            )
        case Finished(status=status) if status not in SYNCED:
            return _then(
                replay,
                step=Skipped(commit=commit, reason=f"uv sync exited {status}"),
            )
        case _:
            match replay_revision(context, PYTEST, commit=commit, label=commit):
                case Stopped() as stopped:
                    return replace(replay, stopped=stopped)
                case step:
                    return _then(replay, step=step)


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


def replay_librarian(scratch: Scratch) -> Librarian:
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
            scratch=scratch,
            repository=repository,
            librarian=replay_librarian(scratch),
            environment=ReplayEnvironment(
                project=project,
                variables=FrozenOrderedDict.of(replay_environment()),
            ),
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
        _ = stdout.write(
            "Experimental reuse of static keys. Every plan is compared with fresh runs.\n"
        )
        _ = stdout.write(" | ".join(HEADER) + " | wall\n")
        _ = stdout.flush()
        return Measured(
            cost=cost,
            replay=_replay(Replay(), context=context, commits=commits),
        )
    finally:
        value(run(threaded(partial(rmtree, scratch.root))))


def history_main(arguments: Iterable[str]) -> int:
    match options(arguments):
        case None:
            raise SystemExit(USAGE)
        case found:
            measured = replay_history(Path.cwd(), chosen_options=found)
            _ = stdout.write(summary(measured.replay))
            return int(found.commits > 0 and not measured.replay.verified)
