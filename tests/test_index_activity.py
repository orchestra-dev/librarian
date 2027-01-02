from pathlib import Path

import pytest
from std import blocking
from std.collections import FrozenList
from std.result import Err, raised
from std.runtime import run
lazy from std.effect import Effect

from librarian.shell.infrastructure.index.activity import IndexMonitor
from tests.calls import CallLog, call


def _refused(log: CallLog) -> Effect[None, OSError]:
    def attempt() -> None:
        log.add("built")
        raise PermissionError

    return blocking.call(attempt, catching=OSError)


def test_a_build_that_cannot_write_runs_only_once(tmp_path: Path) -> None:
    log = CallLog()
    monitor = IndexMonitor(path=tmp_path / "claim.json")
    done = monitor.recorded(_refused(log)) > run
    assert isinstance(done, Err)
    assert log.calls == FrozenList(call("built"))


def test_a_build_runs_without_a_place_for_its_progress(tmp_path: Path) -> None:
    log = CallLog()
    monitor = IndexMonitor(path=tmp_path / "missing" / "claim.json")
    with pytest.raises(PermissionError):
        raised(monitor.recorded(_refused(log)) > run)
    assert log.calls == FrozenList(call("built"))


def test_a_second_build_keeps_the_first_ones_progress(tmp_path: Path) -> None:
    monitor = IndexMonitor(path=tmp_path / "claim.json")
    second = monitor.recorded(monitor.current())
    stage = raised(monitor.recorded(second) > run)
    assert stage is not None
    assert stage.stage == "Reading compiler inputs"
    assert raised(monitor.current() > run) is None
