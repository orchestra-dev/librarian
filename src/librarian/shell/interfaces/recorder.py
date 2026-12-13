from os import environ
from typing import Final, final
from uuid import uuid4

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


def _save(librarian: Librarian) -> Save:
    match environ.get(WORKER_ENV), environ.get(RUN_ENV):
        case str(), str() as run:
            return StoreRuns(librarian=librarian, run=run)
        case _:
            run = uuid4().hex
            environ.update(((RUN_ENV, run),))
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
