from functools import partial
from hashlib import sha256
from os import environ, getpid
from time import time_ns
from typing import Final

import pytest
from std.collections import FrozenList

from librarian.shell.interfaces import recording
from librarian.shell.interfaces.recording import NAME, RECORDER, Recorder, Save
lazy from librarian.core.recordings import Unrecorded
lazy from librarian.core.session_runs import SessionRuns
lazy from librarian.shell.application import Librarian, record_run, recorded

WORKER_ENV: Final = "PYTEST_XDIST_WORKER"
RUN_ENV: Final = "LIBRARIAN_RECORDED_RUN"
ROOT_ENV: Final = "LIBRARIAN_RECORDED_ROOT"


def _store_runs(
    runs: SessionRuns,
    *,
    librarian: Librarian,
    run: str,
) -> FrozenList[Unrecorded]:
    found = recorded(librarian, runs=runs)
    librarian.graph.record(run, recordings=found.recordings)
    return found.unrecorded


def _store_and_share_runs(
    runs: SessionRuns,
    *,
    librarian: Librarian,
    run: str,
) -> FrozenList[Unrecorded]:
    found = recorded(librarian, runs=runs)
    record_run(librarian, run=run, recordings=found.recordings)
    return found.unrecorded


def _session_run(librarian: Librarian) -> str:
    session = f"{librarian.checkout.root}:{getpid()}:{time_ns()}"
    return sha256(session.encode()).hexdigest()


def _save(librarian: Librarian) -> Save:
    root = str(librarian.checkout.root)
    match environ.get(WORKER_ENV), environ.get(RUN_ENV), environ.get(ROOT_ENV):
        case str(), str() as run, str() as session if session == root:
            return partial(_store_runs, librarian=librarian, run=run)
        case _:
            run = _session_run(librarian)
            environ.update(((RUN_ENV, run), (ROOT_ENV, root)))
            return partial(_store_and_share_runs, librarian=librarian, run=run)


def start_recording(config: pytest.Config, *, save: Save) -> None:
    recorder = Recorder(save)
    recorder.start(config.rootpath)
    _ = config.stash.setdefault(RECORDER, recorder)
    _ = config.pluginmanager.register(recording, NAME)


def pytest_configure(config: pytest.Config) -> None:
    match Librarian.at(config.rootpath, environment=environ):
        case None:
            return
        case librarian:
            start_recording(config, save=_save(librarian))
