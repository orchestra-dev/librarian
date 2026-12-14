from functools import partial
lazy from ast import Module
lazy from pathlib import Path

from librarian.core.symbol_kinds import SymbolKinds
from librarian.shell.infrastructure.python_sources import (
    project_source,
    read_module,
    search_paths,
)


def symbol_kinds(tree: Module, *, file: Path, root: Path) -> SymbolKinds:
    root = root.absolute()
    return SymbolKinds(
        project_source(tree, file=root / file, root=root),
        read=partial(read_module, paths=search_paths(root)),
    )
