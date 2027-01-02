from asyncio import AbstractEventLoop, CancelledError, get_running_loop
from typing import Literal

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


def _thread() -> Literal["asking", "worker"]:
    match _loop():
        case Ok(_):
            return "asking"
        case _:
            return "worker"


def test_a_step_reports_progress_on_the_thread_that_asked() -> None:
    log = CallLog()

    def send(message: str) -> None:
        log.add("send", message, _thread())

    def step() -> str:
        report("Indexing")
        return _thread()

    with observing(IndexProgress(send=send, check=_nothing)):
        ran_on = raised(followed(blocking.call(step)) > run)
    assert ran_on == "worker"
    assert log.calls == FrozenList(call("send", "Indexing", "asking"))


def test_a_step_stops_when_the_asking_thread_was_cancelled() -> None:
    def check() -> None:
        if _thread() == "asking":
            raise CancelledError

    with (
        observing(IndexProgress(send=print, check=check)),
        pytest.raises(CancelledError),
    ):
        raised(followed(blocking.call(check_request)) > run)
