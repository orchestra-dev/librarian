from asyncio import CancelledError
from fcntl import LOCK_EX, LOCK_NB, LOCK_UN, flock
from pathlib import Path

import pytest

from librarian.shell.infrastructure.shared.files import interruptible


def _cancel() -> None:
    raise CancelledError


def _continue() -> None:
    return


def test_a_later_request_cannot_take_the_slot_from_a_waiter(
    tmp_path: Path,
) -> None:
    lock = tmp_path / "analyzer.lock"
    with lock.open("ab") as holder:
        flock(holder, LOCK_EX)

        def arrive() -> None:
            flock(holder, LOCK_UN)
            with (
                pytest.raises(CancelledError),
                interruptible(lock, blocked=_cancel, check=_continue),
            ):
                pytest.fail("A new request bypassed a waiting claim")

        with (
            interruptible(lock, blocked=arrive, check=_continue),
            pytest.raises(BlockingIOError),
        ):
            flock(holder, LOCK_EX | LOCK_NB)
        with interruptible(lock, blocked=_cancel, check=_continue):
            pass


def test_a_dead_waiter_cannot_block_the_next_claim(tmp_path: Path) -> None:
    lock = tmp_path / "analyzer.lock"
    queue = tmp_path / "analyzer.lock.queue"
    queue.mkdir()
    (queue / "1").touch()
    (queue / "12").touch()
    with interruptible(lock, blocked=_cancel, check=_continue):
        assert not any(queue.iterdir())


def test_a_cancelled_request_leaves_no_ticket(tmp_path: Path) -> None:
    lock = tmp_path / "analyzer.lock"
    with lock.open("ab") as holder:
        flock(holder, LOCK_EX)
        with (
            pytest.raises(CancelledError),
            interruptible(lock, blocked=_continue, check=_cancel),
        ):
            pytest.fail("The active analyzer still owns the slot")
        assert not any((tmp_path / "analyzer.lock.queue").iterdir())


def test_a_redirected_queue_cannot_remove_another_queues_tickets(
    tmp_path: Path,
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    (other / "1").touch()
    (tmp_path / "analyzer.lock.queue").symlink_to(other)
    with (
        pytest.raises(NotADirectoryError),
        interruptible(
            tmp_path / "analyzer.lock", blocked=_cancel, check=_continue
        ),
    ):
        pytest.fail("The queue followed a symbolic link")
    assert (other / "1").exists()
