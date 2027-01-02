from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager
from functools import partial
from itertools import islice
from os import environ
from pathlib import Path
from shutil import which
from sys import stdout
from time import monotonic
from typing import Final, assert_never, final

import std.files
import std.record
from pygit2 import Oid, Repository, init_repository
from pygit2.enums import ResetMode, SortMode
from std import blocking
from std.codec import decode
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.command import INHERIT, MERGED, Argv, Stops, ToFile, executed
from std.effect import TimedOut, effect
from std.files import read, text
from std.record import amend, to
from std.result import Err, Ok, raised, value

from librarian.core.holds import Commit
from librarian.core.keys import Invocation, Key, Version
from librarian.core.outcomes import NonDeterministic, Noted, Observed, Passed
from librarian.core.recordings import file_cases
from librarian.core.tree import File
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
from librarian.shell.application import DB_ENV, Librarian
from librarian.shell.infrastructure.shared.files import (
    common_git_dir,
    ensure_parents,
    scratch_directory,
)
from librarian.shell.interfaces.library import Keys
from librarian.shell.runtime import run
from tools.measure_verification.keying import MeasuredApplication
from tools.replay_report import (
    Options,
    Replay,
    Replayed,
    RunPair,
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
    progress,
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
    "\n   or: uv run python -m tools.replay --runs N [--budget SECONDS]\n"
)


SYNCED: Final[FrozenOrderedSet[int]] = FrozenOrderedSet(0)


NO_EXTRA: Final = FrozenOrderedDict[str, str]()


SUITE: Final = FrozenList(
    "uv", "run", "--frozen", "-q", "pytest", "-q", "-p", "no:cacheprovider"
)


PYTEST: Final = FrozenList(*SUITE, "-rfE", "--durations=0", "--durations-min=0")


RESULT_PLUGIN: Final = ("-p", "replay_results", "-p", "xdist", "-n", "0")


RECORDER: Final = FrozenList("-p", "librarian.shell.interfaces.recorder")


ALTERNATES: Final = Path("objects/info/alternates")


SYNC: Final = FrozenList("uv", "sync", "--frozen", "-q")


DROPPED_ENV: Final = FrozenOrderedSet(
    "VIRTUAL_ENV", "PYTHONPATH", DB_ENV, "PYTEST_ADDOPTS", "PYTEST_PLUGINS"
)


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
    tree: Path
    database: Path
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
    launch: Launch,
    *,
    deadline: float,
) -> Ok[Finished | OutOfTime]:
    started = monotonic()
    program, *arguments = launch.command
    command = FrozenList(_executable(program), *arguments)
    execution = Argv(*command) >> executed(
        cwd=launch.cwd,
        env=launch.environment,
        stdin=INHERIT,
        stdout=ToFile(path=launch.log),
        stderr=MERGED,
        stops=Stops.GROUP,
    )
    match await execution.limited(seconds=max(deadline - started, 0)):
        case Err(error=TimedOut()):
            return Ok(OutOfTime())
        case result:
            finished = raised(result)
    output = raised(await (launch.log >> read >> text))
    return Ok(
        Finished(
            status=finished.status, output=output, seconds=monotonic() - started
        )
    )


def replay_environment() -> OrderedMapping[str, str]:
    return FrozenOrderedDict.of_pairs(
        (name, value)
        for name, value in environ.items()
        if name not in DROPPED_ENV
    )


def _run(launch: Launch, *, deadline: float) -> Finished | OutOfTime:
    return value(_run_process(launch, deadline=deadline) > run)


def _in_tree(
    command: Iterable[str],
    *,
    context: Context,
    log: str,
    extra: OrderedMapping[str, str],
) -> Finished | OutOfTime:
    launch = Launch(
        command=FrozenList.of(command),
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
    file: File,
    *,
    keys: Keys,
    check: Check,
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
    return FrozenOrderedDict.of_pairs(
        pair
        for file in suite_files(keys.tree, collection=keys.session.collection)
        for pair in _file_units(file, keys=keys, check=check)
    )


def _keys(
    keys: Keys,
    *,
    units: OrderedMapping[str, Unit | None],
) -> OrderedMapping[str, UnitKey | None]:
    found = keys.analysis.static_unit_keys(
        unit for unit in units.values() if unit is not None
    )
    return FrozenOrderedDict.of_pairs(
        (node, found.get(unit) if unit is not None else None)
        for node, unit in units.items()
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
    match result := _in_tree(
        (
            *command,
            *RESULT_PLUGIN,
            *(nodes or ()),
        ),
        context=context,
        log=f"{label}.log",
        extra=FrozenOrderedDict(
            ("PYTHONPATH", str(context.project / "tools")),
            (RESULT_ENV, str(target)),
            ("PYTHONDONTWRITEBYTECODE", "1"),
        ),
    ):
        case OutOfTime():
            return result
        case Finished():
            match target >> read >> decode(RESULTS) > run:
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
    context: Context,
    command: OrderedSequence[str],
    *,
    label: str,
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
        ran=FrozenOrderedSet.of(picked.selection.selected),
        keyed_seconds=keyed.process.seconds,
        full_seconds=full.process.seconds,
        timings=picked.timings,
        failed=FrozenOrderedSet.of(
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
    node: str,
    key: UnitKey | None,
    *,
    noted: OrderedMapping[Key, Noted | None],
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
    ready = FrozenOrderedDict.of_pairs(
        (key, cases)
        for key, outcome in noted.items()
        if _passed_observation(outcome) and (cases := context.passes.get(key))
    )
    reused = FrozenOrderedDict.of_pairs(
        (node, cases)
        for node, key in keyed.items()
        if isinstance(key, str) and (cases := ready.get(key))
    )
    selected = FrozenList.of(node for node in units if node not in reused)
    uncertain = FrozenOrderedDict.of_pairs(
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
            reused=FrozenList.of(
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


def _passes(
    picked: Picked,
    *,
    executed: Suite,
) -> OrderedMapping[Key, FrozenList[CaseResult]]:
    cases = passed_cases(executed)
    return FrozenOrderedDict.of_pairs(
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
    commit: str,
) -> None:
    selected = picked.selection.selected
    if not selected or keyed.suite.problem:
        return
    passed = _passes(picked, executed=keyed.suite)
    picked.keys.observe_all(
        FrozenOrderedDict.of_pairs(
            (key, Observed(outcome=Passed(), commit=Commit(commit)))
            for key in passed
        )
    )
    context.passes |= passed


def _pytest_version(
    context: Context,
    command: OrderedSequence[str],
    *,
    label: str,
) -> Version | Stopped:
    result = _in_tree(
        (*command, "--version"),
        context=context,
        log=f"{label}-version.log",
        extra=NO_EXTRA,
    )
    match result:
        case OutOfTime():
            return Stopped(
                reason=f"{label}: out of budget checking the pytest version"
            )
        case _:
            pass
    if result.status != 0:
        return Stopped(
            reason=f"{label}: pytest --version exited {result.status}"
        )
    _, _, version = result.output.strip().rpartition("pytest ")
    return Version(version)


def _check(command: OrderedSequence[str], *, version: Version) -> Check:
    return amend(
        PYTEST_CHECK,
        to(
            Check,
            tool=amend(PYTEST_CHECK.tool, to(Tool, version=version)),
            invocation=Invocation(
                arguments=FrozenList(*command, *RESULT_PLUGIN)
            ),
        ),
    )


NO_BASELINE: Final = "the audit requires a baseline snapshot"
AUDIT_TIMEOUT: Final = "out of budget auditing the baseline"


def audit_baseline(
    context: Context,
    *,
    command: OrderedSequence[str],
    step: Replayed,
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
        extra=FrozenOrderedDict(
            ("PYTHONPATH", str(context.project / "tools")),
            *request.environment.items(),
            ("PYTHONDONTWRITEBYTECODE", "1"),
        ),
    )
    match finished:
        case OutOfTime():
            raise SystemExit(AUDIT_TIMEOUT)
        case _:
            pass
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
    saving = monotonic()
    _remember(context, picked, keyed=keyed, commit=commit)
    timings = amend(
        picked.timings,
        to(Timings, keying=picked.timings.keying + monotonic() - saving),
    )
    return amend(step, to(Replayed, timings=timings))


def _checkout(repository: Repository, *, commit: str) -> None:
    repository.reset(Oid(hex=commit), ResetMode.HARD)


def _objects(project: Repository) -> Path:
    git = Path(project.path)
    return common_git_dir(git) / "objects"


def _clone(project: Repository, *, into: Path, at: str) -> Repository:
    clone = init_repository(into)
    alternates = Path(clone.path) / ALTERNATES
    ensure_parents(alternates.parent)
    _ = raised(f"{_objects(project)}\n" >> std.files.File(alternates) > run)
    repository = Repository(into)
    _checkout(repository, commit=at)
    return repository


def _step(replay: Replay, *, context: Context, commit: str) -> Replay:
    _checkout(context.repository, commit=commit)
    match _in_tree(
        SYNC, context=context, log=f"{commit}-sync.log", extra=NO_EXTRA
    ):
        case OutOfTime():
            return amend(
                replay,
                to(Replay, stopped=Stopped(reason="out of budget in uv sync")),
            )
        case Finished(status=status) if status not in SYNCED:
            return _then(
                replay,
                step=Skipped(commit=commit, reason=f"uv sync exited {status}"),
            )
        case _:
            match replay_revision(context, PYTEST, commit=commit, label=commit):
                case Stopped() as stopped:
                    return amend(replay, to(Replay, stopped=stopped))
                case step:
                    return _then(replay, step=step)


def _then(replay: Replay, *, step: Step) -> Replay:
    return amend(replay, to(Replay, steps=FrozenList(*replay.steps, step)))


@effect
async def scratch_at(root: Path) -> Ok[Scratch]:
    scratch = Scratch(
        tree=root / "tree",
        database=root / "state" / "graph.db",
        logs=root / "logs",
    )
    for directory in (scratch.database.parent, scratch.logs):
        _ = await blocking.call(partial(directory.mkdir, parents=True))
    return Ok(scratch)


def temporary_replay(project: Path) -> AbstractContextManager[Path]:
    scratch = project / ".librarian" / "scratch"
    ensure_parents(scratch)
    return scratch_directory(prefix="replay-", inside=scratch)


def _timed(replay: Replay, *, context: Context, commit: str) -> Replay:
    started = monotonic()
    if started + replay.longest > context.limits.deadline:
        return amend(
            replay,
            to(
                Replay,
                stopped=Stopped(reason=f"out of budget before {commit[:7]}"),
            ),
        )
    stepped = _step(replay, context=context, commit=commit)
    seconds = monotonic() - started
    if stepped.stopped is not None:
        return stepped
    *_, last = stepped.steps
    _ = stdout.write(f"{progress(last)} in {seconds:.0f}s\n")
    _ = stdout.flush()
    timed = amend(stepped, to(Replay, longest=max(replay.longest, seconds)))
    if seconds > context.limits.per_commit:
        return amend(
            timed,
            to(
                Replay,
                stopped=Stopped(reason=f"{commit[:7]} took {seconds:.0f}s"),
            ),
        )
    return timed


def _replay(
    replay: Replay,
    *,
    context: Context,
    commits: Iterable[str],
) -> Replay:
    match FrozenList.of(commits):
        case [commit, *rest] if replay.stopped is None:
            return _replay(
                _timed(replay, context=context, commit=commit),
                context=context,
                commits=rest,
            )
        case _:
            return replay


def replay_librarian(scratch: Scratch) -> Librarian:
    database = FrozenOrderedDict[str, str]((DB_ENV, str(scratch.database)))
    match Librarian.at(scratch.tree, environment=database):
        case None:
            raise SystemExit(USAGE)
        case librarian:
            return librarian


def _commits(repository: Repository, *, count: int) -> Iterator[str]:
    walker = repository.walk(repository.head.target, SortMode.TOPOLOGICAL)
    walker.simplify_first_parent()
    newest = FrozenList.of(str(commit.id) for commit in islice(walker, count))
    return reversed(newest)


def _pairs(context: Context, *, runs: int) -> Iterator[RunPair]:
    match _in_tree(SYNC, context=context, log="cost-sync.log", extra=NO_EXTRA):
        case Finished(status=0):
            pass
        case _:
            return
    for index in range(runs):
        match _in_tree(
            SUITE,
            context=context,
            log=f"cost-{index}-plain.log",
            extra=NO_EXTRA,
        ):
            case Finished(status=0, seconds=plain):
                pass
            case _:
                return
        match _in_tree(
            (*SUITE, *RECORDER),
            context=context,
            log=f"cost-{index}-recorded.log",
            extra=NO_EXTRA,
        ):
            case Finished(status=0, seconds=recorded):
                yield RunPair(plain=plain, recorded=recorded)
            case _:
                return


def _measure(context: Context, *, chosen: Options) -> int:
    if chosen.runs:
        pairs = FrozenList.of(_pairs(context, runs=chosen.runs))
        _ = stdout.write(cost_line(pairs))
        return int(len(pairs) != chosen.runs)
    _ = stdout.write(
        "Experimental reuse of static keys. Every plan is compared with fresh runs.\n"
    )
    _ = stdout.flush()
    commits = _commits(context.repository, count=chosen.commits)
    replay = _replay(Replay(), context=context, commits=commits)
    _ = stdout.write(summary(replay))
    return int(not replay.verified)


def _experiment(project: Path, *, chosen: Options) -> int:
    started = monotonic()
    with temporary_replay(project) as directory:
        scratch = value(scratch_at(directory) > run)
        project_repository = Repository(project)
        repository = _clone(
            project_repository,
            into=scratch.tree,
            at=str(project_repository.head.target),
        )
        variables = FrozenOrderedDict.of(replay_environment())
        context = Context(
            scratch=scratch,
            repository=repository,
            librarian=replay_librarian(scratch),
            environment=ReplayEnvironment(
                project=project,
                variables=variables,
            ),
            limits=TimeLimits(
                deadline=started + chosen.budget,
                per_commit=chosen.commit_limit,
            ),
        )
        return _measure(context, chosen=chosen)


def history_main(arguments: Iterable[str]) -> int:
    match options(arguments):
        case None:
            raise SystemExit(USAGE)
        case found:
            return _experiment(Path.cwd(), chosen=found)
