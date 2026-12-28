from pathlib import Path
from sys import implementation, modules, version
from typing import Final
lazy from collections.abc import Iterator

from std.collections import FrozenList, FrozenOrderedDict
lazy from std.collections import OrderedMapping

from librarian.core.digests import Digest, chunks_digest, source_chunks
from librarian.shell.file_reads import read_paths

MODULES: Final = FrozenList[str]((
    "librarian.core.columns",
    "librarian.core.digests",
    "librarian.core.grouping",
    "librarian.core.implicit",
    "librarian.core.incremental",
    "librarian.core.languages",
    "librarian.core.names",
    "librarian.core.python_index",
    "librarian.core.scip",
    "librarian.core.symbols",
    "librarian.core.sync",
    "librarian.core.tree",
    "librarian.shell.index_wire",
    "librarian.shell.wire",
    "std.codec",
    "std.collections",
    "std.record",
    "std.result",
    "std.schema",
    "tree_sitter",
    "tree_sitter._binding",
    "tree_sitter_python",
    "tree_sitter_python._binding",
    "tree_sitter_rust",
    "tree_sitter_rust._binding",
    "tree_sitter_typescript",
    "tree_sitter_typescript._binding",
))


def _inputs(data: OrderedMapping[str, bytes]) -> Iterator[bytes]:
    interpreter = repr((implementation, version)).encode()
    yield from source_chunks("interpreter", data=interpreter)
    for name, source in data.items():
        yield from source_chunks(name, data=source)


def parser_digest() -> Digest | None:
    files = FrozenOrderedDict(
        (name, Path(module.__file__))
        for name in MODULES
        if (module := modules.get(name)) is not None and module.__file__
    )
    data = read_paths(files)
    if len(data) != len(MODULES):
        return None
    return chunks_digest(_inputs(data))
