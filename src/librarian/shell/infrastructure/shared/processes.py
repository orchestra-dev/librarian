from os import environ
from subprocess import PIPE, run
from typing import Final, final
lazy from collections.abc import Callable
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict
from std.record import record

DIAGNOSTIC_FD: Final = 2


@final
@record
class Process:
    arguments: FrozenList[str]
    cwd: Path
    environment: FrozenOrderedDict[str, str]
    captured: bool

    @property
    def stdout(self) -> int:
        return PIPE if self.captured else DIAGNOSTIC_FD


type Start = Callable[[Process], str]


def start_process(process: Process) -> str:
    finished = run(
        process.arguments,
        cwd=process.cwd,
        check=True,
        stdout=process.stdout,
        text=True,
        env=FrozenOrderedDict.of(environ) | process.environment,
    )
    return finished.stdout or ""
