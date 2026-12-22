from typing import final, override
lazy from ast import Module
lazy from pathlib import Path

from std.result import Err

from librarian.core.symbol_kinds import SymbolKinds
from librarian.shell.infrastructure import python_sources
lazy from librarian.core.symbol_kinds import ReadModule


@final
class MissingTypeStubsError(RuntimeError):
    @override
    def __str__(self) -> str:
        return "Cannot locate Python's bundled type stubs"


def source_reader(root: Path) -> ReadModule:
    match python_sources.source_reader(root.absolute()):
        case Err(error):
            raise MissingTypeStubsError from error
        case found:
            return found.value


def symbol_kinds(
    tree: Module,
    *,
    file: Path,
    root: Path,
    read: ReadModule | None = None,
) -> SymbolKinds:
    absolute = root.absolute()
    return SymbolKinds(
        python_sources.source_at(tree, file=absolute / file, root=absolute),
        read=read if read is not None else source_reader(absolute),
    )
