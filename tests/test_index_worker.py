from asyncio import CancelledError
from typing import Final
lazy from collections.abc import Callable

import pytest
from std.collections import FrozenList
from std.command import CommandFailed
from std.result import Err, raised, value
from std.runtime import run
from std.stream import streamed

from librarian.core.hermetic import EnvironmentFailed
from librarian.core.index_view import IndexFailure, IndexStage, PreparedGraph
from librarian.core.indexers import RUST_ANALYZER
from librarian.shell.index_worker import (
    INCOMPLETE,
    MESSAGES,
    read_preparation,
)
from tests.calls import CallLog, call
lazy from librarian.shell.index_worker import Preparation

TERMINAL: Final = raised(MESSAGES.render(PreparedGraph(stamp="generated")))


def _read(
    *lines: str,
    progress: Callable[[str | None], None] | None = None,
) -> Preparation:
    return value(
        read_preparation(streamed(lines), progress=progress) > run(core_limit=1)
    )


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
    lines = streamed((TERMINAL,)) + Err(failed)
    job = read_preparation(lines, progress=None)
    assert value(job > run(core_limit=1)) == IndexFailure(
        stage=IndexStage.WORKER, status=7
    )


def test_the_worker_forwards_stages_and_cancellation_checks() -> None:
    log = CallLog()

    def progress(message: str | None) -> None:
        if message is None:
            raise CancelledError
        log.add(message)

    with pytest.raises(CancelledError):
        _ = _read('"waiting"', "null", TERMINAL, progress=progress)
    assert log.calls == FrozenList((call("waiting"),))
