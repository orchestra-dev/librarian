from asyncio import AbstractEventLoop, CancelledError, get_running_loop

import pytest
from std import blocking
from std.collections import FrozenList
from std.result import Ok, catching, raised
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


@catching(RuntimeError)
def _loop() -> AbstractEventLoop:
    return get_running_loop()


def _on_loop() -> bool:
    match _loop():
        case Ok(_):
            return True
        case _:
            return False


def test_a_step_reports_progress_on_the_thread_that_asked() -> None:
    log = CallLog()

    def send(message: str) -> None:
        log.add("send", message, _on_loop())

    def step() -> bool:
        report("Indexing")
        return _on_loop()

    with observing(IndexProgress(send=send, check=_nothing)):
        on_loop = raised(followed(blocking.call(step)) > run)
    assert not on_loop
    assert log.calls == FrozenList(call("send", "Indexing", True))


def test_a_step_stops_when_the_asking_thread_was_cancelled() -> None:
    def check() -> None:
        if _on_loop():
            raise CancelledError

    with (
        observing(IndexProgress(send=print, check=check)),
        pytest.raises(CancelledError),
    ):
        raised(followed(blocking.call(check_request)) > run)
