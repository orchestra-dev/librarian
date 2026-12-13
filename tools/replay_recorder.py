from json import dumps
from os import environ, getpid
from pathlib import Path
from typing import Final, final
lazy from collections.abc import Iterable, Mapping, Sequence
lazy from types import CodeType

import pytest
from std.collections import FrozenList, FrozenOrderedDict
from std.record import record

from librarian.shell.interfaces.recorder import start_recording

DUMP_ENV: Final = "LIBRARIAN_REPLAY_DUMP"


def _code(code: CodeType) -> FrozenOrderedDict[str, str | int]:
    return FrozenOrderedDict((
        ("co_filename", code.co_filename),
        ("co_name", code.co_name),
        ("co_firstlineno", code.co_firstlineno),
    ))


@final
@record
class Dump:
    into: Path

    def __call__(
        self,
        ran: Mapping[Path, Sequence[CodeType]],
        opened: Mapping[Path, Iterable[Path]],
    ) -> None:
        files = FrozenList(
            FrozenOrderedDict((
                ("test", str(test)),
                ("codes", FrozenList(_code(code) for code in codes)),
                (
                    "opened",
                    FrozenList(str(path) for path in opened.get(test, ())),
                ),
            ))
            for test, codes in ran.items()
        )
        _ = (self.into / f"{getpid()}.json").write_text(
            dumps(files, default=dict), encoding="utf-8"
        )


def _setting(name: str) -> Path:
    match environ.get(name):
        case str(value):
            return Path(value)
        case _:
            raise KeyError(name)


def pytest_configure(config: pytest.Config) -> None:
    start_recording(config, save=Dump(into=_setting(DUMP_ENV)))
