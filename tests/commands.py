from typing import Protocol, final
lazy from enum import Enum
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict
from std.record import record


class Command(Protocol):
    @property
    def arguments(self) -> FrozenList[str]: ...

    @property
    def cwd(self) -> Path: ...

    @property
    def environment(self) -> FrozenOrderedDict[str, str]: ...

    @property
    def output(self) -> Enum: ...

    @property
    def inherit(self) -> Enum: ...


@final
@record
class Invocation:
    arguments: FrozenList[str]
    cwd: Path
    environment: FrozenOrderedDict[str, str]
    output: str
    inherit: str

    @classmethod
    def capture(cls, process: Command) -> Invocation:
        return cls(
            arguments=process.arguments,
            cwd=process.cwd,
            environment=process.environment,
            output=process.output.name,
            inherit=process.inherit.name,
        )
