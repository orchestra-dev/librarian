from enum import Enum, auto
from locale import getpreferredencoding
from os import environ
from subprocess import CalledProcessError, SubprocessError
from typing import Final, final
lazy from collections.abc import Callable
lazy from pathlib import Path

from std import effect
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.command import CAPTURE, DISCARD, INHERIT, PARENT_STDERR, Argv, executed
from std.record import record
from std.result import catching, raised
lazy from std.command import Exited
lazy from std.effect import Effect

lazy from librarian.shell.process_environment import ProcessEnvironment

TOOLCHAIN_VARIABLES: Final = FrozenOrderedSet(
    "PATH",
    "HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "UV_CACHE_DIR",
    "UV_PYTHON_INSTALL_DIR",
    "UV_PYTHON_DOWNLOADS",
    "UV_OFFLINE",
)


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
            FrozenOrderedDict.of_pairs(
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

    @catching(CalledProcessError, UnicodeError)
    def checked_output(self, child: Exited) -> str:
        captured = self.output is ProcessOutput.CAPTURE
        if status := child.status:
            output = child.stdout if captured else None
            raise CalledProcessError(status, self.arguments, output=output)
        if not captured:
            return ""
        encoding = (
            "utf-8"
            if self.inherit is Inherit.NONE
            else getpreferredencoding(do_setlocale=False)
        )
        text = child.stdout.decode(encoding)
        return text.replace("\r\n", "\n").replace("\r", "\n")


type Stopped = OSError | SubprocessError | UnicodeError
type Start = Callable[[Process], Effect[str, Stopped]]


@effect.catching(OSError, SubprocessError, UnicodeError)
async def start_process(
    process: Process,
    *,
    inherited: ProcessEnvironment = environ,
) -> str:
    exact = process.inherit is Inherit.NONE
    launch = Argv(*process.arguments) >> executed(
        cwd=process.cwd,
        stdout=process.stdout,
        stderr=DISCARD if process.output is ProcessOutput.SILENT else INHERIT,
        stdin=None if exact else INHERIT,
        env=process.variables(inherited),
    )
    exited = raised(await launch)
    return raised(process.checked_output(exited))
