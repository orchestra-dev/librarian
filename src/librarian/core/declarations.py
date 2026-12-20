from enum import StrEnum, auto
from typing import Final, NewType, final, override

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.core.symbols import SymbolId
from librarian.core.tree import RepoPath
lazy from librarian.core.hermetic import ExecutionLimitation
lazy from librarian.core.settings import Setting

type Target = RepoPath | SymbolId
type Literals = FrozenOrderedDict[SymbolId, FrozenOrderedSet[str]]
ActionName = NewType("ActionName", str)


@final
@record
class BuildAction:
    name: ActionName
    command: FrozenList[str]


@final
@record
class Product:
    producer: BuildAction
    inputs: FrozenList[RepoPath]
    artifact: RepoPath
    consumers: FrozenList[Target]
    verifies: FrozenList[Setting]


class Limit(StrEnum):
    SOURCE_COVERAGE = auto()
    ANALYZER_COMMAND = auto()
    TEST_DISCOVERY = auto()
    LANGUAGE_RESOLUTION = auto()
    CARGO_CONFIGURATION = auto()
    RUST_TOOLCHAIN_VERSION = auto()
    SCRIPT_CONFIGURATION = auto()
    CHECK_INVOCATION = auto()
    RUNNER_INPUTS = auto()


@final
@record
class Declarations:
    data: FrozenOrderedSet[RepoPath]
    reads: FrozenOrderedDict[SymbolId, FrozenOrderedSet[Target]]
    always: FrozenOrderedSet[SymbolId]
    products: FrozenList[Product] | Misdeclared = FrozenList()


NO_LIMITS: Final[FrozenOrderedSet[Limit]] = FrozenOrderedSet()
NO_DECLARATIONS: Final = Declarations(
    data=FrozenOrderedSet(),
    reads=FrozenOrderedDict(),
    always=FrozenOrderedSet(),
)
NO_LITERALS: Final = FrozenOrderedDict[SymbolId, FrozenOrderedSet[str]]()


@final
@record
class AlwaysRuns:
    test: SymbolId | RepoPath | None = None
    execution: ExecutionLimitation | None = None
    limits: FrozenOrderedSet[Limit] = NO_LIMITS

    @override
    def __str__(self) -> str:
        if self.limits:
            return f"verification requires execution ({', '.join(self.limits)})"
        return (
            str(self.execution)
            if self.execution is not None
            else f"{self.test} is declared to always run"
        )


@final
@record
class Misdeclared:
    entry: str
    reason: str
    section: str = "tool.librarian"

    @override
    def __str__(self) -> str:
        return f"[{self.section}] {self.entry}: {self.reason}"
