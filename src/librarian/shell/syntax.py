from functools import cache, lru_cache
from pathlib import Path
from sys import implementation, modules, version
from typing import Final, Never, final
lazy from collections.abc import Callable, Iterator

from std.collections import FrozenList, FrozenOrderedDict
from std.effect import do, settled
from std.record import record
from std.result import Ok, catching
lazy from std.collections import OrderedMapping, OrderedSequence
lazy from std.effect import Effect, Steps

from librarian.core import languages
from librarian.core.digests import Digest, chunks_digest, source_chunks
from librarian.shell.file_reads import (
    FILE_STAT,
    file_stamp,
    observed,
    read_paths,
    stat_paths,
)

MODULES: Final = FrozenList[str](
    "librarian.core.collection",
    "librarian.core.columns",
    "librarian.core.declarations",
    "librarian.core.digests",
    "librarian.core.edges",
    "librarian.core.fixtures",
    "librarian.core.graph",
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
)


def _inputs(data: OrderedMapping[str, bytes]) -> Iterator[bytes]:
    interpreter = repr((implementation, version)).encode()
    yield from source_chunks("interpreter", data=interpreter)
    for name, source in data.items():
        yield from source_chunks(name, data=source)


type ParserFiles = FrozenOrderedDict[str, tuple[Path, str]]
type ReadParser = Callable[
    [OrderedMapping[str, Path]], OrderedMapping[str, bytes]
]


def _source(name: str) -> Path:
    if (module := modules.get(name)) is not None and module.__file__:
        return Path(module.__file__)
    package, _, source = name.partition(".")
    if (root := modules.get(package)) is None or not root.__file__:
        raise OSError
    relative = Path(*source.split(".")).with_suffix(".py")
    return Path(root.__file__).parent / relative


def _stamped(files: OrderedMapping[str, Path]) -> ParserFiles:
    stats = stat_paths(files)
    if stats.keys() != files.keys():
        raise OSError
    return FrozenOrderedDict.of_pairs(
        (name, (path, file_stamp(found)))
        for name, path in files.items()
        if (found := stats.get(name)) is not None
    )


@lru_cache(maxsize=2)
def _fingerprint(sources: ParserFiles, *, read: ReadParser) -> Digest:
    files = FrozenOrderedDict.of_pairs(
        (name, path) for name, (path, _) in sources.items()
    )
    data = read(files)
    if data.keys() != files.keys():
        raise OSError
    after = _stamped(files)
    if after != sources and (read(files) != data or _stamped(files) != after):
        raise OSError
    return chunks_digest(_inputs(data))


@final
@record
class ParserIdentity:
    paths: FrozenList[Path]
    digest: Digest

    @classmethod
    def read(
        cls,
        files: OrderedMapping[str, Path],
        *,
        reader: ReadParser = read_paths,
    ) -> ParserIdentity:
        sources = _stamped(files)
        paths = FrozenList.of(files.values())
        return cls(paths=paths, digest=_fingerprint(sources, read=reader))

    def current(self, files: OrderedMapping[str, Path]) -> Digest | None:
        return self.digest if self == ParserIdentity.read(files) else None


def _paths(names: OrderedSequence[str] = MODULES) -> OrderedMapping[str, Path]:
    return FrozenOrderedDict.of_pairs((name, _source(name)) for name in names)


@cache
def _loaded(names: OrderedSequence[str]) -> ParserIdentity:
    return ParserIdentity.read(_paths(names))


@catching(OSError, ValueError)
def _current(names: OrderedSequence[str]) -> Digest | None:
    selected = FrozenList.of(names)
    return _loaded(selected).current(_paths(selected))


def implementation_digest(names: OrderedSequence[str]) -> Digest | None:
    match _current(names):
        case Ok(digest):
            return digest
        case _:
            return None


def parser_digest() -> Digest | None:
    return implementation_digest(MODULES)


@final
@record
class _Remembered:
    sources: ParserFiles
    digest: Digest

    @property
    def files(self) -> OrderedMapping[str, Path]:
        return FrozenOrderedDict.of_pairs(
            (name, path) for name, (path, _) in self.sources.items()
        )


@cache
def _remembered(names: OrderedSequence[str]) -> _Remembered:
    sources = _stamped(_paths(names))
    return _Remembered(
        sources=sources,
        digest=_fingerprint(sources, read=read_paths),
    )


@do
def _unchanged_digest(known: _Remembered) -> Steps[Digest | None, Never]:
    files = known.files
    stats = yield from observed(files, read=FILE_STAT)
    now = FrozenOrderedDict.of_pairs(
        (name, (path, file_stamp(found)))
        for name, path in files.items()
        if (found := stats.get(name)) is not None
    )
    return (
        known.digest
        if now == known.sources
        else implementation_digest(FrozenList.of(known.files))
    )


def implementation_digested(
    names: OrderedSequence[str],
) -> Effect[Digest | None]:
    match catching(OSError, ValueError)(_remembered)(FrozenList.of(names)):
        case Ok(known):
            return _unchanged_digest(known)
        case _:
            return settled(Ok(None))


def parser_digested() -> Effect[Digest | None]:
    return implementation_digested(MODULES)
