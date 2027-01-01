from asyncio import CancelledError, Event, Queue, TaskGroup
from fcntl import LOCK_EX, flock
from functools import partial
from pathlib import Path
from typing import Final, Never
lazy from asyncio import Task

import pytest
from std import blocking
from std.collections import FrozenList
from std.command import CommandFailed
from std.effect import effect
from std.result import Err, Ok, raised, value
from std.runtime import run
lazy from std.result import Result

from librarian.core.hermetic import EnvironmentFailed
from librarian.core.index_request import Analysis
from librarian.core.index_view import (
    IndexFailure,
    IndexPending,
    IndexStage,
    PreparedGraph,
)
from librarian.core.indexers import RUST_ANALYZER
from librarian.shell.index_worker import (
    INCOMPLETE,
    MESSAGES,
    WAITING,
    ClaimWorker,
    GraphPreparation,
    PreparationReader,
)
from tests.calls import CallLog, call
lazy from librarian.shell.index_worker import Preparation

REQUEST: Final = Analysis(root=Path("worktree"))
READER: Final = PreparationReader()


def _unexpected(request: Analysis, reader: PreparationReader) -> Never:
    raise AssertionError((request, reader))


TERMINAL: Final = raised(MESSAGES.render(PreparedGraph(stamp="generated")))


def _read(
    *lines: str,
    reader: PreparationReader = READER,
    failure: CommandFailed | None = None,
) -> Preparation:
    entries = Queue[Result[str, CommandFailed] | None]()
    for line in lines:
        entries.put_nowait(Ok(line))
    entries.put_nowait(Err(failure) if failure else None)

    @effect
    async def received() -> Ok[Preparation]:
        return Ok(await reader.read(entries.get))

    return value(received() > run(core_limit=1))


def test_one_final_result_is_required_even_after_valid_progress() -> None:
    assert _read() == INCOMPLETE
    assert _read('"waiting"', "null") == INCOMPLETE
    assert _read("{}", TERMINAL) == INCOMPLETE
    assert _read(TERMINAL, "null") == INCOMPLETE
    assert _read(TERMINAL, TERMINAL) == INCOMPLETE
    failure = IndexFailure(
        stage=IndexStage.COMMAND, status=-9, indexer=RUST_ANALYZER
    )
    failed = raised(MESSAGES.render(failure))
    assert _read(failed) == failure
    invalid = EnvironmentFailed(command=FrozenList(("sync",)))
    refused = raised(MESSAGES.render(invalid))
    assert _read(refused) == invalid


def test_a_failed_exit_invalidates_the_reported_generation() -> None:
    failed = CommandFailed(argv=FrozenList(("worker",)), status=7, stderr="")
    assert _read(TERMINAL, failure=failed) == IndexFailure(
        stage=IndexStage.WORKER, status=7
    )


def test_queue_status_can_answer_before_the_worker_finishes() -> None:
    received = CallLog()
    notice = IndexPending(activity="Waiting for compiler admission")

    def queued(message: IndexPending) -> None:
        received.add("queued", message.activity)

    encoded = raised(MESSAGES.render(notice))
    reader = PreparationReader(pending=queued)
    assert _read(encoded, "null", TERMINAL, reader=reader) == PreparedGraph(
        stamp="generated"
    )
    assert received.calls == FrozenList((call("queued", notice.activity),))
    assert _read(encoded) == INCOMPLETE


def test_only_a_preparation_handoff_can_advance_the_next_checkout() -> None:
    log = CallLog()
    notice = IndexPending(activity="Waiting for rust-analyzer")
    handoff = '{"reason":"analyzer-admitted"}'
    lines = (
        raised(MESSAGES.render(notice)),
        '"Running rust-analyzer"',
        handoff,
        '"Publishing"',
        TERMINAL,
    )
    reader = PreparationReader(
        progress=partial(log.add, "stage"),
        release=partial(log.add, "released"),
    )
    assert _read(*lines, reader=reader) == PreparedGraph(stamp="generated")
    assert log.calls == FrozenList((
        call("stage", "Running rust-analyzer"),
        call("released"),
        call("stage", "Publishing"),
    ))
    assert _read(handoff) == INCOMPLETE
    assert _read('{"reason":"starting"}', TERMINAL) == INCOMPLETE


async def _repeat(
    worker: ClaimWorker,
    notice: IndexPending,
    log: CallLog,
    *,
    lock: Path | None = None,
) -> None:
    claim = partial(worker, REQUEST, compiler_lock=lock)
    earlier = value(await blocking.call(claim))
    assert earlier == notice
    repeated = value(await blocking.call(claim))
    assert isinstance(repeated, IndexPending)
    assert log.calls == FrozenList((call("start"),))


@effect
async def _queued_request() -> Ok[None]:
    notice = IndexPending(activity="Waiting for compiler admission")
    release = Event()
    log = CallLog()

    async def prepare(job: GraphPreparation) -> None:
        log.add("start")
        job.reply.finish(notice)
        _ = await release.wait()
        log.add("finish")
        job.reply.finish(PreparedGraph(stamp="published"))

    async with TaskGroup() as group:

        def schedule(job: GraphPreparation) -> Task[None]:
            return group.create_task(prepare(job))

        worker = ClaimWorker(launch=_unexpected, schedule=schedule)
        try:
            await _repeat(worker, notice, log)
        finally:
            release.set()
    assert log.calls == FrozenList((call("start"), call("finish")))
    return Ok(None)


def test_a_repeat_claim_shares_the_queued_job_and_returns_before_admission() -> (
    None
):
    value(_queued_request() > run(core_limit=1))


@effect
async def _before_preparation(lock: Path) -> Ok[None]:
    release = Event()
    launched = CallLog()

    async def prepare(job: GraphPreparation) -> None:
        job.reply.finish(IndexPending(activity="Waiting after worker startup"))
        _ = await release.wait()
        job.reply.finish(PreparedGraph(stamp="published"))

    async with TaskGroup() as group:

        def schedule(job: GraphPreparation) -> Task[None]:
            launched.add("start")
            return group.create_task(prepare(job))

        worker = ClaimWorker(
            launch=_unexpected,
            schedule=schedule,
        )
        try:
            notice = IndexPending(
                activity="Starting index preparation while rust-analyzer is busy"
            )
            await _repeat(worker, notice, launched, lock=lock)
            assert worker.activity is not None
            assert worker.activity.stage == notice.activity
        finally:
            release.set()
    assert worker.activity is None
    return Ok(None)


def test_a_busy_analyzer_answers_before_the_worker_reports_progress(
    tmp_path: Path,
) -> None:
    lock = tmp_path / "analyzer.lock"
    with lock.open("ab") as holder:
        flock(holder, LOCK_EX)
        value(_before_preparation(lock) > run(core_limit=1))
    assert not lock.with_name("analyzer.lock.queue").exists()


@effect
async def _deferred(lock: Path) -> Ok[None]:
    async with TaskGroup() as group:
        work = GraphPreparation(
            request=Analysis(root=lock.parent),
            launch=_unexpected,
            compiler_lock=lock,
            stage=CallLog().add,
        )
        task = group.create_task(work.execute())
        notice = value(await blocking.call(work.reply.receive))
        assert notice == IndexPending(activity=WAITING)
        assert not task.done()
        _ = task.cancel()
    return Ok(None)


def test_cancelling_a_deferred_checkout_drops_its_preparation_ticket(
    tmp_path: Path,
) -> None:
    lock = tmp_path / "analyzer.lock"
    with (tmp_path / "analyzer.lock.prepare").open("ab") as holder:
        flock(holder, LOCK_EX)
        value(_deferred(lock) > run(core_limit=1))
        assert not any((tmp_path / "analyzer.lock.prepare.queue").iterdir())
    assert not lock.exists()


def _cancel_claim(worker: ClaimWorker) -> None:
    def stop(stage: str | None) -> None:
        if stage is not None:
            raise CancelledError

    with pytest.raises(CancelledError):
        _ = worker(REQUEST, compiler_lock=None, progress=stop)


@effect
async def _abandoned_request() -> Ok[None]:
    release = Event()
    log = CallLog()

    async def prepare(job: GraphPreparation) -> None:
        job.reply.progress("Running compiler")
        _ = await release.wait()
        log.add("published")
        job.reply.progress(None)
        log.add("continued")

    async with TaskGroup() as group:

        def schedule(job: GraphPreparation) -> Task[None]:
            return group.create_task(prepare(job))

        worker = ClaimWorker(launch=_unexpected, schedule=schedule)
        cancel = partial(_cancel_claim, worker)
        try:
            value(await blocking.call(cancel))
        finally:
            release.set()
    assert log.calls == FrozenList((call("published"),))
    return Ok(None)


def test_cancellation_waits_for_the_next_compiler_checkpoint() -> None:
    value(_abandoned_request() > run(core_limit=1))


def test_the_worker_forwards_stages_and_cancellation_checks() -> None:
    log = CallLog()

    def progress(message: str | None) -> None:
        if message is None:
            raise CancelledError
        log.add(message)

    with pytest.raises(CancelledError):
        _ = _read(
            '"waiting"',
            "null",
            TERMINAL,
            reader=PreparationReader(progress=progress),
        )
    assert log.calls == FrozenList((call("waiting"),))
