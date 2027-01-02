from asyncio import CancelledError
from threading import get_ident

import pytest
from std import blocking
from std.collections import FrozenList
from std.result import raised
from std.runtime import run

from librarian.shell.index_progress import (
    IndexProgress,
    check_request,
    followed,
    observing,
    report,
)
from tests.calls import CallLog, call


def _nothing() -> None:
    return


def test_a_step_reports_progress_on_the_thread_that_asked() -> None:
    log = CallLog()

    def send(message: str) -> None:
        log.add("send", message, get_ident())

    def step() -> int:
        report("Indexing")
        return get_ident()

    with observing(IndexProgress(send=send, check=_nothing)):
        worker = raised(followed(blocking.call(step)) > run)
    assert worker != get_ident()
    assert log.calls == FrozenList(call("send", "Indexing", get_ident()))


def test_a_step_stops_when_the_asking_thread_was_cancelled() -> None:
    home = get_ident()

    def check() -> None:
        if get_ident() == home:
            raise CancelledError

    with (
        observing(IndexProgress(send=print, check=check)),
        pytest.raises(CancelledError),
    ):
        raised(followed(blocking.call(check_request)) > run)
