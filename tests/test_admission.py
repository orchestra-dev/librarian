from asyncio import CancelledError, Event
from fcntl import LOCK_EX, LOCK_NB, LOCK_UN, flock
from functools import partial
from pathlib import Path
from typing import Final

import pytest
from std import blocking, effect
from std.collections import FrozenList
from std.effect import settled
from std.result import Err, Ok, Result, catching
from std.runtime import run
lazy from std.effect import Effect

from librarian.shell.infrastructure.shared.files import Waiting, in_turn
from tests.calls import CallLog, call


def _cancel() -> None:
    raise CancelledError


def _continue() -> None:
    return


NOTHING: Final = settled(Ok(None))
BARGING: Final = Waiting(blocked=_cancel, check=_continue)


def _taken(lock: Path) -> bool:
    with lock.open("ab") as other:
        return catching(BlockingIOError)(flock)(
            other, LOCK_EX | LOCK_NB
        ) != Ok(None)


@effect.effect
async def _after[T, E](event: Event, work: Effect[T, E]) -> Result[T, E]:
    _ = await event.wait()
    return await work


def test_a_later_request_cannot_take_the_slot_from_a_waiter(
    tmp_path: Path,
) -> None:
    lock = tmp_path / "analyzer.lock"
    log = CallLog()
    queued = Event()

    @blocking.step
    def enter(name: str) -> bool:
        log.add(name)
        return _taken(lock)

    with lock.open("ab") as holder:
        flock(holder, LOCK_EX)

        waiting = Waiting(blocked=queued.set, check=_continue)
        release = partial(flock, holder, LOCK_UN)
        later = Waiting(blocked=release, check=_continue)
        entered = effect.collected((
            in_turn(lock, enter("first"), notices=waiting),
            _after(queued, in_turn(lock, enter("second"), notices=later)),
        ))
        assert (entered > run) == Ok(FrozenList(True, True))
    assert log.calls == FrozenList(call("first"), call("second"))


def _deserted(folder: Path) -> bool:
    return not any(folder.iterdir())


def test_a_dead_waiter_cannot_block_the_next_claim(tmp_path: Path) -> None:
    lock = tmp_path / "analyzer.lock"
    queue = tmp_path / "analyzer.lock.queue"
    queue.mkdir()
    (queue / "1").touch()
    (queue / "12").touch()
    deserted = blocking.step(_deserted)(queue)
    assert (in_turn(lock, deserted, notices=BARGING) > run) == Ok(True)


def test_a_cancelled_request_leaves_no_ticket(tmp_path: Path) -> None:
    lock = tmp_path / "analyzer.lock"
    with lock.open("ab") as holder:
        flock(holder, LOCK_EX)
        cancelled = Waiting(blocked=_continue, check=_cancel)
        with pytest.raises(CancelledError):
            _ = in_turn(lock, NOTHING, notices=cancelled) > run
        assert not any((tmp_path / "analyzer.lock.queue").iterdir())


def test_a_redirected_queue_cannot_remove_another_queues_tickets(
    tmp_path: Path,
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    (other / "1").touch()
    (tmp_path / "analyzer.lock.queue").symlink_to(other)
    entering = in_turn(
        tmp_path / "analyzer.lock", NOTHING, notices=BARGING
    )
    match entering > run:
        case Err(NotADirectoryError()):
            pass
        case _:
            pytest.fail("The queue followed a symbolic link")
    assert (other / "1").exists()
