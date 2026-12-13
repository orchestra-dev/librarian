from os import environ, getpid
from typing import Final

import pytest

from librarian.shell.interfaces import recording
from librarian.shell.interfaces.recording import RECORDER, Recorder, Save
lazy from librarian.shell.application import Librarian, record_run

RUN_ENV: Final = "PYTEST_XDIST_TESTRUNUID"
NAME: Final = "librarian-recorder"


def start_recording(config: pytest.Config, *, save: Save) -> None:
    recorder = Recorder(save)
    recorder.start()
    _ = config.stash.setdefault(RECORDER, recorder)
    _ = config.pluginmanager.register(recording, NAME)


def pytest_configure(config: pytest.Config) -> None:
    match Librarian.at(config.rootpath, environment=environ):
        case None:
            return
        case librarian:
            run = environ.get(RUN_ENV) or str(getpid())
            start_recording(
                config,
                save=lambda executed, opened: record_run(
                    librarian, run=run, executed=executed, opened=opened
                ),
            )
