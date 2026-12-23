from enum import Enum, auto
from locale import getpreferredencoding
from os import environ
from subprocess import CalledProcessError
from typing import Final, final
lazy from collections.abc import Callable
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.command import CAPTURE, DISCARD, INHERIT, PARENT_STDERR, executed
from std.effect import effect
from std.record import record
from std.result import Ok, raised, value

from librarian.shell.runtime import run
lazy from librarian.shell.process_environment import ProcessEnvironment

TOOLCHAIN_VARIABLES: Final = FrozenOrderedSet((
    "PATH",
    "HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "UV_CACHE_DIR",
    "UV_PYTHON_INSTALL_DIR",
    "UV_PYTHON_DOWNLOADS",
    "UV_OFFLINE",
))


@final
class Inherit(Enum):
    CALLER = auto()
    TOOLCHAIN = auto()
    NONE = auto()


@final
class ProcessOutput(Enum):
    CAPTURE = auto()
    DIAGNOSTIC = auto()
    SILENT = auto()


@final
@record
class Process:
    arguments: FrozenList[str]
    cwd: Path
    environment: FrozenOrderedDict[str, str]
    output: ProcessOutput
    inherit: Inherit = Inherit.CALLER

    def variables(
        self,
        caller: ProcessEnvironment,
    ) -> FrozenOrderedDict[str, str]:
        if self.inherit is Inherit.NONE:
            return self.environment
        return (
            FrozenOrderedDict(
                (name, value)
                for name, value in caller.items()
                if self.inherit is Inherit.CALLER or name in TOOLCHAIN_VARIABLES
            )
            | self.environment
        )

    @property
    def stdout(self) -> DISCARD | CAPTURE | PARENT_STDERR:
        if self.output is ProcessOutput.SILENT:
            return DISCARD
        return (
            CAPTURE if self.output is ProcessOutput.CAPTURE else PARENT_STDERR
        )


type Start = Callable[[Process], str]


@effect
async def _start(process: Process, *, inherited: ProcessEnvironment) -> Ok[str]:
    exact = process.inherit is Inherit.NONE
    launch = executed(
        process.arguments,
        cwd=process.cwd,
        stdout=process.stdout,
        stderr=DISCARD if process.output is ProcessOutput.SILENT else INHERIT,
        stdin=None if exact else INHERIT,
        env=process.variables(inherited),
    )
    child = raised(await launch)
    stdout = child.stdout
    output = (
        stdout
        .decode("utf-8" if exact else getpreferredencoding(do_setlocale=False))
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        if process.output is ProcessOutput.CAPTURE
        else None
    )
    if status := child.status:
        raise CalledProcessError(status, process.arguments, output=output)
    return Ok(output or "")


def start_process(
    process: Process,
    *,
    inherited: ProcessEnvironment = environ,
) -> str:
    return value(_start(process, inherited=inherited) > run)
