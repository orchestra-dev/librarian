from contextlib import ExitStack
lazy from pathlib import Path

import pytest

from librarian.shell.infrastructure.workers import Slots, started
lazy from librarian.shell.infrastructure.workers import Write


def test_a_failed_fork_releases_its_slot_before_stack_cleanup(
    tmp_path: Path,
) -> None:
    slots = Slots(folder=tmp_path, size=2)

    def unavailable() -> int:
        with slots.expand() as count:
            assert count == 1
        message = "cannot fork"
        raise BlockingIOError(message)

    def unexpected(_write: Write, _tell: Write) -> int:
        pytest.fail("no child started")

    with ExitStack() as stack, slots.worker():
        with pytest.raises(BlockingIOError, match="cannot fork"):
            _ = started(
                unexpected, slots=slots, stack=stack, fork_process=unavailable
            )
        with slots.expand() as count:
            assert count == 2
