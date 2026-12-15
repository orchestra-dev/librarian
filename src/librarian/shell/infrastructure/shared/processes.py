from asyncio import create_subprocess_exec
from enum import Enum, auto
from locale import getpreferredencoding
from os import environ
from subprocess import PIPE, CalledProcessError
from typing import Final, final
lazy from collections.abc import Callable
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict
from std.effect import effect
from std.record import record
from std.result import Ok, value

from librarian.shell.runtime import run

DIAGNOSTIC_FD: Final = 2


@final
class ProcessOutput(Enum):
    CAPTURE = auto()
    DIAGNOSTIC = auto()


@final
@record
class Process:
    arguments: FrozenList[str]
    cwd: Path
    environment: FrozenOrderedDict[str, str]
    output: ProcessOutput

    @property
    def stdout(self) -> int:
        return PIPE if self.output is ProcessOutput.CAPTURE else DIAGNOSTIC_FD


type Start = Callable[[Process], str]


@effect
async def _start(process: Process) -> Ok[str]:
    child = await create_subprocess_exec(
        *process.arguments,
        cwd=process.cwd,
        stdout=process.stdout,
        env=FrozenOrderedDict.of(environ) | process.environment,
    )
    try:
        stdout, _ = await child.communicate()
    finally:
        if child.returncode is None:
            child.kill()
            _ = await child.wait()
    output = (
        stdout
        .decode(getpreferredencoding(do_setlocale=False))
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        if process.output is ProcessOutput.CAPTURE
        else None
    )
    if status := child.returncode:
        raise CalledProcessError(status, process.arguments, output=output)
    return Ok(output or "")


def start_process(process: Process) -> str:
    return value(run(_start(process)))
