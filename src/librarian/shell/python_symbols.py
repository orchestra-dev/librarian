lazy from ast import Module
lazy from pathlib import Path

from librarian.core.symbol_kinds import SymbolKinds
from librarian.shell.infrastructure.python_sources import (
    source_at,
    source_reader,
)


def symbol_kinds(tree: Module, *, file: Path, root: Path) -> SymbolKinds:
    absolute = root.absolute()
    return SymbolKinds(
        source_at(tree, file=absolute / file, root=absolute),
        read=source_reader(absolute),
    )
