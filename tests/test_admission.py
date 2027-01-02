from asyncio import CancelledError
from fcntl import LOCK_EX, LOCK_NB, LOCK_UN, flock
from pathlib import Path
from typing import Final

import pytest
from std import blocking
from std.collections import FrozenList
from std.effect import settled
from std.result import Err, Ok, catching

from librarian.shell.infrastructure.shared.files import Waiting, in_turn
from librarian.shell.runtime import run


def _cancel() -> None:
    raise CancelledError


def _continue() -> None:
    return


BARGING: Final = Waiting(blocked=_cancel, check=_continue)


def _taken(lock: Path) -> bool:
    with lock.open("ab") as other:
        return catching(BlockingIOError)(flock)(
            other, LOCK_EX | LOCK_NB
        ) != Ok(None)


def test_a_later_request_cannot_take_the_slot_from_a_waiter(
    tmp_path: Path,
) -> None:
    lock = tmp_path / "analyzer.lock"
    holding = blocking.step(_taken)(lock)
    with lock.open("ab") as holder:
        flock(holder, LOCK_EX)

        def arrive() -> None:
            flock(holder, LOCK_UN)
            with pytest.raises(CancelledError):
                _ = in_turn(lock, holding, notices=BARGING) > run

        waiting = Waiting(blocked=arrive, check=_continue)
        assert (in_turn(lock, holding, notices=waiting) > run) == Ok(True)
    assert (in_turn(lock, holding, notices=BARGING) > run) == Ok(True)


def _names(folder: Path) -> FrozenList[str]:
    return FrozenList.of(path.name for path in folder.iterdir())


def test_a_dead_waiter_cannot_block_the_next_claim(tmp_path: Path) -> None:
    lock = tmp_path / "analyzer.lock"
    queue = tmp_path / "analyzer.lock.queue"
    queue.mkdir()
    (queue / "1").touch()
    (queue / "12").touch()
    waiters = blocking.step(_names)(queue)
    assert (in_turn(lock, waiters, notices=BARGING) > run) == Ok(FrozenList())


def test_a_cancelled_request_leaves_no_ticket(tmp_path: Path) -> None:
    lock = tmp_path / "analyzer.lock"
    with lock.open("ab") as holder:
        flock(holder, LOCK_EX)
        cancelled = Waiting(blocked=_continue, check=_cancel)
        with pytest.raises(CancelledError):
            _ = in_turn(lock, settled(Ok(None)), notices=cancelled) > run
        assert not any((tmp_path / "analyzer.lock.queue").iterdir())


def test_a_redirected_queue_cannot_remove_another_queues_tickets(
    tmp_path: Path,
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    (other / "1").touch()
    (tmp_path / "analyzer.lock.queue").symlink_to(other)
    entering = in_turn(
        tmp_path / "analyzer.lock", settled(Ok(None)), notices=BARGING
    )
    match entering > run:
        case Err(NotADirectoryError()):
            pass
        case _:
            pytest.fail("The queue followed a symbolic link")
    assert (other / "1").exists()
