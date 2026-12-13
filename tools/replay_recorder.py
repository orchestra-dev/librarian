from json import dumps
from os import environ, getpid
from pathlib import Path
from typing import Final, final
lazy from collections.abc import Iterable, Sequence

import pytest
from std.collections import FrozenList, FrozenOrderedDict
from std.record import record

from librarian.shell.interfaces.recorder import Recorder
lazy from librarian.core.recordings import Unrecorded
lazy from librarian.shell.application import Code, SessionRuns

DUMP_ENV: Final = "LIBRARIAN_REPLAY_DUMP"
NAME: Final = "librarian-replay-recorder"


def _code(code: Code) -> FrozenOrderedDict[str, str | int]:
    return FrozenOrderedDict((
        ("co_filename", code.co_filename),
        ("co_name", code.co_name),
        ("co_firstlineno", code.co_firstlineno),
    ))


def _ran(
    path: Path, *, codes: Sequence[Code], opened: Iterable[Path]
) -> FrozenOrderedDict[str, object]:
    return FrozenOrderedDict((
        ("path", str(path)),
        ("codes", FrozenList(_code(code) for code in codes)),
        ("opened", FrozenList(str(each) for each in opened)),
    ))


@final
@record
class Dump:
    into: Path

    def __call__(self, ran: SessionRuns) -> FrozenList[Unrecorded]:
        session = FrozenOrderedDict((
            (
                "modules",
                FrozenList(
                    _ran(each.path, codes=each.codes, opened=each.opened)
                    for each in ran.modules
                ),
            ),
            (
                "cases",
                FrozenList(
                    FrozenOrderedDict((
                        *_ran(
                            each.path, codes=each.codes, opened=each.opened
                        ).items(),
                        ("test", each.test),
                        ("case", each.case),
                    ))
                    for each in ran.cases
                ),
            ),
        ))
        _ = (self.into / f"{getpid()}.json").write_text(
            dumps(session, default=dict), encoding="utf-8"
        )
        return FrozenList()


def _setting(name: str) -> Path:
    match environ.get(name):
        case str(value):
            return Path(value)
        case _:
            raise KeyError(name)


def pytest_configure(config: pytest.Config) -> None:
    plugin = Recorder(Dump(into=_setting(DUMP_ENV)))
    _ = config.pluginmanager.register(plugin, NAME)
