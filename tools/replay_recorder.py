from json import dumps
from os import environ, getpid
from pathlib import Path
from typing import Final, final
lazy from collections.abc import Sequence

import pytest
from std.collections import FrozenList, FrozenOrderedDict
from std.record import record

from librarian.shell.interfaces.recorder import Recorder
lazy from librarian.shell.application import CaseRun, Code

DUMP_ENV: Final = "LIBRARIAN_REPLAY_DUMP"
NAME: Final = "librarian-replay-recorder"


def _code(code: Code) -> FrozenOrderedDict[str, str | int]:
    return FrozenOrderedDict((
        ("co_filename", code.co_filename),
        ("co_name", code.co_name),
        ("co_firstlineno", code.co_firstlineno),
    ))


@final
@record
class Dump:
    into: Path

    def __call__(self, ran: Sequence[CaseRun]) -> None:
        cases = FrozenList(
            FrozenOrderedDict((
                ("path", str(each.path)),
                ("test", each.test),
                ("case", each.case),
                ("codes", FrozenList(_code(code) for code in each.codes)),
                ("opened", FrozenList(str(path) for path in each.opened)),
            ))
            for each in ran
        )
        _ = (self.into / f"{getpid()}.json").write_text(
            dumps(cases, default=dict), encoding="utf-8"
        )


def _setting(name: str) -> Path:
    match environ.get(name):
        case str(value):
            return Path(value)
        case _:
            raise KeyError(name)


def pytest_configure(config: pytest.Config) -> None:
    plugin = Recorder(Dump(into=_setting(DUMP_ENV)))
    _ = config.pluginmanager.register(plugin, NAME)
