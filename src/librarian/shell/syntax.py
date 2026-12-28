from functools import lru_cache
from pathlib import Path
from sys import implementation, modules, version
from typing import Final
lazy from collections.abc import Iterator

from std.collections import FrozenList, FrozenOrderedDict
from std.result import Ok, catching
lazy from std.collections import OrderedMapping

from librarian.core import languages
from librarian.core.digests import Digest, chunks_digest, source_chunks
from librarian.shell.file_reads import file_stamp, read_paths, stat_paths

MODULES: Final = FrozenList[str]((
    "librarian.core.collection",
    "librarian.core.columns",
    "librarian.core.declarations",
    "librarian.core.digests",
    "librarian.core.edges",
    "librarian.core.fixtures",
    "librarian.core.graph",
    "librarian.core.grouping",
    "librarian.core.implicit",
    "librarian.core.imports",
    "librarian.core.incremental",
    languages.__name__,
    "librarian.core.names",
    "librarian.core.packages",
    "librarian.core.python_bindings",
    "librarian.core.python_index",
    "librarian.core.resolution",
    "librarian.core.scip",
    "librarian.core.scip_schema",
    "librarian.core.selection",
    "librarian.core.symbols",
    "librarian.core.sync",
    "librarian.core.tree",
    "librarian.shell.graph_nodes",
    "librarian.shell.index_inputs",
    "librarian.shell.index_wire",
    "librarian.shell.resolution_nodes",
    "librarian.shell.wire",
    "std._decode",
    "std._formats._values",
    "std._formats.json",
    "std._formats.syntax",
    "std.codec",
    "std.codec._model",
    "std.codec.protobuf",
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


type ParserFiles = FrozenOrderedDict[str, tuple[Path, str]]


def _source(name: str) -> Path:
    if (module := modules.get(name)) is not None and module.__file__:
        return Path(module.__file__)
    package, _, source = name.partition(".")
    if (root := modules.get(package)) is None or not root.__file__:
        raise OSError
    relative = Path(*source.split(".")).with_suffix(".py")
    return Path(root.__file__).parent / relative


def _files() -> ParserFiles:
    files = FrozenOrderedDict((name, _source(name)) for name in MODULES)
    stats = stat_paths(files)
    return FrozenOrderedDict(
        (name, (path, file_stamp(found)))
        for name, path in files.items()
        if (found := stats.get(name)) is not None
    )


@lru_cache(maxsize=1)
def _loaded() -> tuple[ParserFiles, Digest]:
    sources = _files()
    files = FrozenOrderedDict(
        (name, path) for name, (path, _) in sources.items()
    )
    data = read_paths(files)
    if len(data) != len(MODULES) or _files() != sources:
        raise OSError
    return sources, chunks_digest(_inputs(data))


@catching(OSError, ValueError)
def _current() -> Digest | None:
    sources, digest = _loaded()
    return digest if sources == _files() else None


def parser_digest() -> Digest | None:
    match _current():
        case Ok(digest):
            return digest
        case _:
            return None
