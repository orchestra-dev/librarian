from collections.abc import Container, Mapping, Sequence
from dataclasses import replace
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
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSet,
)

from librarian.core.holds import CheckRun
from librarian.core.keys import CheckName, Key, Scope, Tool, Version
from librarian.core.packages import DuplicatePackage
from librarian.core.tree import ROOT, File, InvalidPath, RepoPath, Segment
from librarian.shell.application import (
    DB_ENV,
    CaseRun,
    Librarian,
    ModuleRun,
    SessionRuns,
    index_stale,
    record_run,
    recorded,
)
from librarian.shell.interfaces.library import Keys
from librarian.shell.wire import Listed
from tools.replay_recorder import DUMP_ENV
from tools.replay_report import (
    HEADER,
    Options,
    Replay,
    Replayed,
    Skipped,
    Step,
    Stopped,
    Timings,
    chosen,
    failed_files,
    file_seconds,
    options,
    passing,
    row,
    suite_files,
    summary,
)

USAGE: Final = (
    "usage: uv run python -m tools.replay"
    " [--commits N] [--budget SECONDS] [--commit-limit SECONDS]\n"
)


RAN_TO_END: Final = FrozenOrderedSet((0, 1))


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


SYNC: Final = FrozenList(("uv", "sync", "--frozen", "-q"))


DROPPED_ENV: Final = FrozenOrderedSet(("VIRTUAL_ENV", "PYTHONPATH"))


RUN: Final = CheckRun(
    check=CheckName("tests"),
    scope=Scope(path=ROOT.child(Segment("tests")), part=None),
    pins=FrozenOrderedDict(((Tool("pytest"), Version("9")),)),
)


@final
class MissingToolError(RuntimeError):
    def __init__(self, name: str) -> None:
        super().__init__(f"{name} is not on PATH")


@final
class CommandError(RuntimeError):
    def __init__(self, command: Sequence[str], result: object) -> None:
        super().__init__(f"{' '.join(command)} failed: {result}")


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
    files: FrozenList[File]
    selected: FrozenOrderedSet[RepoPath]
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


def _git(*arguments: str, scratch: Scratch, cwd: Path) -> str:
    launch = Launch(
        command=FrozenList(("git", "-C", str(cwd), *arguments)),
        cwd=cwd,
        environment=_environment(),
        log=scratch.logs / "git.log",
    )
    match _run(launch, deadline=float("inf")):
        case Finished(status=0, output=output):
            return output
        case failed:
            raise CommandError(launch.command, failed)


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
        environment=context.environment | FrozenOrderedDict(extra),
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
        case InvalidPath() | DuplicatePackage() as failed:
            raise SystemExit(str(failed))
        case keys:
            return keys


def _keys(
    keys: Keys, *, files: Sequence[File]
) -> FrozenOrderedDict[RepoPath, Key]:
    return FrozenOrderedDict(
        (file.path, keys.test_key(RUN, test=file)) for file in files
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
    context: Context, *, commit: str, paths: Sequence[RepoPath]
) -> Finished | OutOfTime:
    if not paths:
        return Finished(status=0, output="", seconds=0.0)
    dumps = context.scratch.dumps / commit
    dumps.mkdir(parents=True)
    return _in_tree(
        (*PYTEST, *RECORDING, *(str(path) for path in paths)),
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
    runs: Runs, *, commit: str, files: Sequence[File], ran: OrderedSet[str]
) -> Replayed:
    failed = failed_files(runs.full.output)
    return Replayed(
        commit=commit,
        tests=len(files),
        ran=FrozenOrderedSet(ran),
        keyed_seconds=runs.keyed.seconds,
        full_seconds=runs.full.seconds,
        timings=runs.timings,
        failed=failed,
        missed=FrozenOrderedSet(path for path in failed if path not in ran),
        keyed_files=file_seconds(runs.keyed.output),
        full_files=file_seconds(runs.full.output),
    )


def _picked(librarian: Librarian, *, replay: Replay) -> Picked:
    refreshing = monotonic()
    keys = _refreshed(librarian, keys=replay.keys)
    files = suite_files(keys.tree)
    keying = monotonic()
    selected = chosen(_keys(keys, files=files), passed=replay.passed)
    keyed = monotonic()
    return Picked(
        keys=keys,
        files=files,
        selected=selected,
        timings=Timings(
            rebuild=_rebuilt(librarian),
            refresh=keying - refreshing,
            keying=keyed - keying,
        ),
    )


def _record_run(librarian: Librarian, *, dumps: Path, commit: str) -> None:
    found = recorded(librarian, runs=_ran(dumps / commit))
    record_run(librarian, run=commit, recordings=found.recordings)


def _by_keys(
    replay: Replay, *, context: Context, commit: str, full: Finished
) -> Replay:
    picked = _picked(context.librarian, replay=replay)
    keys, files, selected = picked.keys, picked.files, picked.selected
    keyed = _outcome(
        _keyed(context, commit=commit, paths=FrozenList(selected)),
        commit=commit,
        stage="the keyed run",
        ran_to_end=RAN_TO_END,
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
        keys, files=FrozenList(file for file in files if file.path in selected)
    )
    ran = FrozenOrderedSet(str(path) for path in selected)
    timings = replace(
        picked.timings, keying=picked.timings.keying + monotonic() - recording
    )
    step = _replayed(
        Runs(keyed=keyed, full=full, timings=timings),
        commit=commit,
        files=files,
        ran=ran,
    )
    return replace(
        _then(replay, step=step),
        keys=keys,
        passed=passing(
            replay.passed, rekeyed=rekeyed, failed=failed_files(keyed.output)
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


def _step(replay: Replay, *, context: Context, commit: str) -> Replay:
    _ = _git(
        "checkout",
        "-q",
        "--detach",
        "--force",
        commit,
        scratch=context.scratch,
        cwd=context.scratch.tree,
    )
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


def replay_history(project: Path, *, chosen_options: Options) -> Replay:
    started = monotonic()
    scratch = _scratch(project)
    try:
        commits = _git(
            "rev-list",
            "--first-parent",
            "--reverse",
            f"--max-count={chosen_options.commits}",
            "HEAD",
            scratch=scratch,
            cwd=project,
        ).split()
        first, *_ = commits
        _ = _git(
            "worktree",
            "add",
            "-q",
            "--detach",
            str(scratch.tree),
            first,
            scratch=scratch,
            cwd=project,
        )
        context = Context(
            project=project,
            scratch=scratch,
            librarian=_librarian(scratch),
            environment=_environment(),
            deadline=started + chosen_options.budget,
            commit_limit=chosen_options.commit_limit,
        )
        return _replay(Replay(), context=context, commits=FrozenList(commits))
    finally:
        _ = _git(
            "worktree",
            "remove",
            "--force",
            str(scratch.tree),
            scratch=scratch,
            cwd=project,
        )
        rmtree(scratch.root)


def main(arguments: Sequence[str]) -> int:
    match options(arguments):
        case None:
            raise SystemExit(USAGE)
        case found:
            _ = stdout.write(" | ".join(HEADER) + " | wall\n")
            _ = stdout.flush()
            replay = replay_history(Path.cwd(), chosen_options=found)
            _ = stdout.write(summary(replay))
            return 0


if __name__ == "__main__":
    raise SystemExit(main(argv[1:]))
