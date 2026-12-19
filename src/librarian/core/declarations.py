from typing import Final, final, override

from std.collections import FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.core.symbols import SymbolId
from librarian.core.tree import RepoPath
lazy from librarian.core.hermetic import ExecutionLimitation

type Target = RepoPath | SymbolId
type Literals = FrozenOrderedDict[SymbolId, FrozenOrderedSet[str]]


@final
@record
class Declarations:
    data: FrozenOrderedSet[RepoPath]
    reads: FrozenOrderedDict[SymbolId, FrozenOrderedSet[Target]]
    always: FrozenOrderedSet[SymbolId]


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

    @override
    def __str__(self) -> str:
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

    @override
    def __str__(self) -> str:
        return f"[tool.librarian] {self.entry}: {self.reason}"
