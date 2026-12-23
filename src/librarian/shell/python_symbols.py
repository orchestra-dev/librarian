from functools import partial
from typing import final, override
lazy from ast import Module
lazy from collections.abc import Iterable
lazy from pathlib import Path

from std import blocking
from std.effect import Steps, do
from std.result import Err

from librarian.core.python_bindings import ModuleImports, module_imports
from librarian.core.symbol_kinds import SymbolKinds
from librarian.shell.file_reads import glob_paths
from librarian.shell.infrastructure import python_sources
lazy from librarian.core.symbol_kinds import ReadModule


@final
class MissingTypeStubsError(RuntimeError):
    @override
    def __str__(self) -> str:
        return "Cannot locate Python's bundled type stubs"


def source_reader(
    root: Path,
    *,
    controlled_roots: Iterable[Path] = (),
) -> ReadModule:
    match python_sources.source_reader(
        root.absolute(), controlled_roots=controlled_roots
    ):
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


@do
def package_imports(
    source: Path,
    *,
    package: str,
) -> Steps[ModuleImports, OSError | SyntaxError | ValueError]:
    files = yield from glob_paths(source / package, "**/*.py")
    sources = yield from blocking.call(
        partial(python_sources.package_sources, files, root=source)
    )
    return module_imports(sources)
