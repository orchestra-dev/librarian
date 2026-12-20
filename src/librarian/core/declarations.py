from typing import Final, NewType, final, override
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.core.symbols import SymbolId
from librarian.core.tree import Directory, RepoPath
lazy from librarian.core.settings import Setting
lazy from librarian.core.tree import FileTree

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


def product_inputs(
    path: RepoPath, *, tree: FileTree, files: Iterable[RepoPath]
) -> Iterator[RepoPath]:
    yield path
    if isinstance(tree.nodes.get(path), Directory):
        yield from (
            file
            for file in files
            if file.parts[: len(path.parts)] == path.parts
        )


@final
@record
class Declarations:
    data: FrozenOrderedSet[RepoPath]
    reads: FrozenOrderedDict[SymbolId, FrozenOrderedSet[Target]]
    always: FrozenOrderedSet[SymbolId]
    products: FrozenList[Product] | Misdeclared = FrozenList()


NO_DECLARATIONS: Final = Declarations(
    data=FrozenOrderedSet(),
    reads=FrozenOrderedDict(),
    always=FrozenOrderedSet(),
)
NO_LITERALS: Final = FrozenOrderedDict[SymbolId, FrozenOrderedSet[str]]()


@final
@record
class AlwaysRuns:
    test: SymbolId | RepoPath

    @override
    def __str__(self) -> str:
        return f"{self.test} is declared to always run"


@final
@record
class Misdeclared:
    entry: str
    reason: str
    section: str = "tool.librarian"

    @override
    def __str__(self) -> str:
        return f"[{self.section}] {self.entry}: {self.reason}"
