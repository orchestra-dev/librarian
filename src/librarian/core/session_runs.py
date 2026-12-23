from typing import final
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedSet
from std.record import record


@final
@record
class Code:
    co_filename: str
    co_name: str
    co_firstlineno: int


@final
@record
class CaseRun:
    path: Path
    test: str
    case: str | None
    codes: FrozenList[Code]
    opened: FrozenOrderedSet[Path]


@final
@record
class ModuleRun:
    path: Path
    codes: FrozenList[Code]
    opened: FrozenOrderedSet[Path]


@final
@record
class SessionRuns:
    modules: FrozenList[ModuleRun]
    cases: FrozenList[CaseRun]
