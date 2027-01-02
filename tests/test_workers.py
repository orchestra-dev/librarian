from contextlib import ExitStack
from functools import partial
from io import StringIO
from os import getpid, kill
from signal import SIGTERM
from typing import Final
lazy from pathlib import Path

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.shell.execution import Output, Staging, Workers
lazy from librarian.shell.execution import Task

STAGES: Final = FrozenList("fast", "slow")


def _say(stage: str, output: Output, *, name: str, status: int = 0) -> int:
    _ = output.write(f"{stage} {name} start\n")
    _ = output.tell(f"{stage} {name} error\n")
    _ = output.write(f"{stage} {name} end\n")
    return status


def _crash(stage: str, output: Output) -> int:
    _ = output.write(f"{stage} crash\n")
    message = "worker stopped"
    raise ValueError(message)


def _killed(stage: str, output: Output) -> int:
    _ = output.write(f"{stage} stopped\n")
    kill(getpid(), SIGTERM)
    return 0


def _collected(buffer: StringIO) -> Output:
    return Output(write=buffer.write, tell=buffer.write)


def test_an_error_finishes_the_stage_before_stopping_later_work(
    tmp_path: Path,
) -> None:
    lines = StringIO()
    tasks = FrozenOrderedDict[str, Task[str]](
        ("root", partial(_say, name="root")),
        ("one", partial(_say, name="one", status=3)),
        ("two", partial(_say, name="two")),
    )
    statuses = Workers(folder=tmp_path, size=2).run(
        tasks,
        stages=STAGES,
        output=_collected(lines),
        last=FrozenOrderedSet("root"),
    )
    assert FrozenList.of(statuses.items()) == (
        ("root", 0),
        ("one", 3),
        ("two", 0),
    )
    assert lines.getvalue().splitlines() == [
        "fast one start",
        "fast one end",
        "fast one error",
        "fast two start",
        "fast two end",
        "fast two error",
        "fast root start",
        "fast root error",
        "fast root end",
    ]


def test_a_single_job_runs_here_once_per_stage(tmp_path: Path) -> None:
    lines = StringIO()

    def identify(stage: str, output: Output) -> int:
        _ = output.write(f"{stage} {getpid()}\n")
        return 0

    tasks = FrozenOrderedDict.of({"a": identify})
    statuses = Workers(folder=tmp_path).run(
        tasks, stages=STAGES, output=_collected(lines)
    )
    assert FrozenList.of(statuses.items()) == (("a", 0),)
    assert lines.getvalue() == f"fast {getpid()}\nslow {getpid()}\n"


def test_a_child_exception_signal_or_invalid_exit_cannot_pass(
    tmp_path: Path,
) -> None:
    lines = StringIO()
    tasks = FrozenOrderedDict[str, Task[str]](
        ("err", _crash),
        ("signal", _killed),
        ("range", partial(_say, name="range", status=256)),
    )
    statuses = Workers(folder=tmp_path, size=2).run(
        tasks, stages=STAGES, output=_collected(lines)
    )
    assert FrozenList.of(statuses.values()) == (2, 2, 2)
    assert "ValueError: worker stopped" in lines.getvalue()
    assert "fast stopped" in lines.getvalue()
    assert f"signal {SIGTERM.value}" in lines.getvalue()
    assert "slow" not in lines.getvalue()


def _unexpected(_: float) -> None:
    pytest.fail("a parallel operation waited while holding a worker")


def test_nested_jobs_never_wait_for_a_sibling_to_release_a_slot(
    tmp_path: Path,
) -> None:
    pool = Workers(folder=tmp_path, size=2, pause=_unexpected)
    lines = StringIO()

    def run_child(stage: str, output: Output) -> int:
        with pool.expand() as count:
            _ = output.write(f"{stage} {count}")
        return 0

    with pool.expand() as count:
        assert count == 2
        tasks = FrozenOrderedDict.of({"only": run_child})
        statuses = pool.run(
            tasks, stages=FrozenList("first"), output=_collected(lines)
        )
    assert not any(statuses.values())
    assert lines.getvalue() == "first 1"


def test_a_waiter_can_take_the_first_slot_after_another_run_finishes(
    tmp_path: Path,
) -> None:
    lines = StringIO()
    with ExitStack() as first:

        def release(_: float) -> None:
            _ = lines.write("wait\n")
            first.close()

        pool = Workers(folder=tmp_path, size=1, pause=release)
        active = Workers(folder=tmp_path, size=2, pause=_unexpected)
        assert first.enter_context(active.expand()) == 2
        tasks = FrozenOrderedDict[str, Task[str]]((
            "after",
            partial(_say, name="after"),
        ))
        statuses = pool.run(
            tasks, stages=FrozenList("go"), output=_collected(lines)
        )
        assert not any(statuses.values())
    assert lines.getvalue().startswith("wait\ngo after start")


def test_a_failed_open_returns_every_slot_it_already_took(
    tmp_path: Path,
) -> None:
    (tmp_path / "1").mkdir()
    pool = Workers(folder=tmp_path, size=3, pause=_unexpected)
    with pytest.raises(IsADirectoryError), pool.expand():
        pass
    with Workers(folder=tmp_path, size=2, pause=_unexpected).expand() as count:
        assert count == 2


def test_a_failed_output_sink_still_reaps_every_child(tmp_path: Path) -> None:
    pool = Workers(folder=tmp_path, size=2, pause=_unexpected)

    def broken(_: str) -> int:
        message = "closed sink"
        raise OSError(message)

    tasks: FrozenOrderedDict[str, Task[str]] = FrozenOrderedDict.of_pairs(
        (name, partial(_say, name=name)) for name in ("a", "b")
    )
    with pytest.raises(OSError, match="closed sink"):
        _ = pool.run(
            tasks, stages=STAGES, output=Output(write=broken, tell=broken)
        )
    with Workers(folder=tmp_path, size=3, pause=_unexpected).expand() as count:
        assert count == 3


def test_forked_parts_retain_their_slot_while_another_run_owns_the_rest(
    tmp_path: Path,
) -> None:
    output = StringIO()
    stages = FrozenList("only")
    pool = Workers(folder=tmp_path, size=2)

    def child(stage: str, sink: Output) -> int:
        with pool.expand() as jobs:
            _ = sink.write(f"{stage} {jobs}\n")
        return 0

    tasks = FrozenOrderedDict.of({"one": child, "two": child})
    with pool.expand() as occupied:
        assert occupied == 2
        statuses = pool.run(tasks, stages=stages, output=_collected(output))
    assert not any(statuses.values())
    assert output.getvalue() == "only 1\nonly 1\n"


def test_one_failed_task_keeps_its_cause_and_the_last_group(
    tmp_path: Path,
) -> None:
    output = StringIO()
    tasks = FrozenOrderedDict[str, Task[str]](
        ("first", _crash), ("root", partial(_say, name="last"))
    )
    statuses = Workers(folder=tmp_path, size=1).run(
        tasks,
        stages=STAGES,
        output=_collected(output),
        last=FrozenOrderedSet("root"),
    )
    assert FrozenList.of(statuses.items()) == (("first", 2), ("root", 0))
    assert "ValueError: worker stopped" in output.getvalue()
    assert "fast last end" in output.getvalue()
    assert "slow" not in output.getvalue()


def test_a_task_cannot_exit_the_coordinator_with_success(
    tmp_path: Path,
) -> None:
    def abort(stage: str, output: Output) -> int:
        _ = output.tell(f"{stage} leaving\n")
        raise SystemExit(0)

    lines = StringIO()
    tasks = FrozenOrderedDict[str, Task[str]](
        ("early", abort), ("last", partial(_say, name="last"))
    )
    statuses = Workers(folder=tmp_path, size=1).run(
        tasks,
        stages=STAGES,
        output=_collected(lines),
        last=FrozenOrderedSet("last"),
    )
    assert FrozenList.of(statuses.values()) == (2, 0)
    assert "SystemExit: 0" in lines.getvalue()
    assert "fast last end" in lines.getvalue()
    assert "slow" not in lines.getvalue()


def test_stages_together_run_every_stage_and_keep_the_worst_status(
    tmp_path: Path,
) -> None:
    lines = StringIO()
    tasks = FrozenOrderedDict[str, Task[str]](
        ("root", partial(_say, name="root")),
        ("one", partial(_say, name="one", status=3)),
        ("two", partial(_say, name="two")),
    )
    statuses = Workers(folder=tmp_path, size=2).run(
        tasks,
        stages=STAGES,
        output=_collected(lines),
        last=FrozenOrderedSet("root"),
        staging=Staging.TOGETHER,
    )
    assert FrozenList.of(statuses.items()) == (
        ("root", 0),
        ("one", 3),
        ("two", 0),
    )
    told = lines.getvalue().splitlines()
    starts = FrozenList.of(line for line in told if line.endswith(" start"))
    assert starts == (
        "fast one start",
        "fast two start",
        "slow one start",
        "slow two start",
        "fast root start",
        "slow root start",
    )
