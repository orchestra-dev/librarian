from asyncio import create_subprocess_exec
from enum import Enum, auto
from locale import getpreferredencoding
from os import environ
from subprocess import DEVNULL, PIPE, CalledProcessError
from typing import Final, final
lazy from collections.abc import Callable
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict
from std.effect import effect
from std.record import record
from std.result import Ok, value

from librarian.shell.runtime import run
lazy from librarian.shell.process_environment import ProcessEnvironment

DIAGNOSTIC_FD: Final = 2


@final
class ProcessOutput(Enum):
    CAPTURE = auto()
    DIAGNOSTIC = auto()
    SILENT = auto()


@final
class EnvironmentMode(Enum):
    INHERITED = auto()
    EXACT = auto()


@final
@record
class Process:
    arguments: FrozenList[str]
    cwd: Path
    environment: FrozenOrderedDict[str, str]
    output: ProcessOutput
    environment_mode: EnvironmentMode = EnvironmentMode.INHERITED

    @property
    def stdout(self) -> int:
        if self.output is ProcessOutput.SILENT:
            return DEVNULL
        return PIPE if self.output is ProcessOutput.CAPTURE else DIAGNOSTIC_FD


type Start = Callable[[Process], str]


@effect
async def _start(process: Process, *, inherited: ProcessEnvironment) -> Ok[str]:
    exact = process.environment_mode is EnvironmentMode.EXACT
    child = await create_subprocess_exec(
        *process.arguments,
        cwd=process.cwd,
        stdout=process.stdout,
        stderr=DEVNULL if process.output is ProcessOutput.SILENT else None,
        stdin=DEVNULL if exact else None,
        env=process.environment
        if exact
        else FrozenOrderedDict(inherited.items()) | process.environment,
    )
    try:
        stdout, _ = await child.communicate()
    finally:
        if child.returncode is None:
            child.kill()
            _ = await child.wait()
    output = (
        stdout
        .decode("utf-8" if exact else getpreferredencoding(do_setlocale=False))
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        if process.output is ProcessOutput.CAPTURE
        else None
    )
    if status := child.returncode:
        raise CalledProcessError(status, process.arguments, output=output)
    return Ok(output or "")


def start_process(
    process: Process, *, inherited: ProcessEnvironment = environ
) -> str:
    return value(run(_start(process, inherited=inherited)))
