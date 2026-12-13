from hashlib import sha256
from os import environ, getpid
from time import time_ns
from typing import Final, final

import pytest
from std.collections import FrozenList
from std.record import record

from librarian.shell.interfaces import recording
from librarian.shell.interfaces.recording import NAME, RECORDER, Recorder, Save
lazy from librarian.core.recordings import Unrecorded
lazy from librarian.shell.application import (
    Librarian,
    SessionRuns,
    recorded,
    share_run,
)

WORKER_ENV: Final = "PYTEST_XDIST_WORKER"
RUN_ENV: Final = "LIBRARIAN_RECORDED_RUN"
ROOT_ENV: Final = "LIBRARIAN_RECORDED_ROOT"


@final
@record
class StoreRuns:
    librarian: Librarian
    run: str

    def __call__(self, runs: SessionRuns) -> FrozenList[Unrecorded]:
        found = recorded(self.librarian, runs=runs)
        self.librarian.graph.record(self.run, recordings=found.recordings)
        return found.unrecorded


@final
@record
class StoreAndShareRuns:
    store: StoreRuns

    def __call__(self, runs: SessionRuns) -> FrozenList[Unrecorded]:
        unrecorded = self.store(runs)
        share_run(self.store.librarian, run=self.store.run)
        return unrecorded


def _session_run(librarian: Librarian) -> str:
    session = f"{librarian.checkout.root}:{getpid()}:{time_ns()}"
    return sha256(session.encode()).hexdigest()


def _save(librarian: Librarian) -> Save:
    root = str(librarian.checkout.root)
    match environ.get(WORKER_ENV), environ.get(RUN_ENV), environ.get(ROOT_ENV):
        case str(), str() as run, str() as session if session == root:
            return StoreRuns(librarian=librarian, run=run)
        case _:
            run = _session_run(librarian)
            environ.update(((RUN_ENV, run), (ROOT_ENV, root)))
            return StoreAndShareRuns(
                store=StoreRuns(librarian=librarian, run=run)
            )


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
