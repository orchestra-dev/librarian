import sys
from os import environ
from pathlib import Path
from typing import Final, final
lazy from collections.abc import Iterable, Iterator

from pygit2 import Signature, init_repository
from std.codec.protobuf import fields
from std.collections import FrozenList, OrderedMapping
from std.effect import effect
from std.files import File, ensured_directory
from std.result import Ok, raised, value

from librarian.core.scip import LENGTH_DELIMITED, IndexerPin
from librarian.shell.infrastructure.index.commands import (
    ProcessIndexer,
    indexer_cache,
)
from librarian.shell.infrastructure.index.store import unwrapped
from librarian.shell.infrastructure.shared.files import scratch_directory
from librarian.shell.runtime import run
from tools.recordings import (
    RECORDING,
    Recording,
    recording_files,
    recording_plan,
    recording_repos,
    repo_digest,
    sources_of,
)

METADATA: Final = 1
TOOL_INFO: Final = 2
TOOL_NAME: Final = 1
TOOL_VERSION: Final = 2


@final
class IncompleteRecordingError(RuntimeError):
    def __init__(self, repo: str) -> None:
        super().__init__(
            f"{repo} did not report one indexer per planned command"
        )


def _texts(data: bytes, number: int) -> Iterator[bytes]:
    return (
        data[field.payload : field.end]
        for field in unwrapped(fields(data))
        if field.number == number and field.wire == LENGTH_DELIMITED
    )


def _tool(info: bytes) -> IndexerPin:
    name = _texts(info, TOOL_NAME)
    version = _texts(info, TOOL_VERSION)
    return IndexerPin(
        name=b"".join(name).decode(), version=b"".join(version).decode()
    )


def _tools(index: bytes) -> Iterator[IndexerPin]:
    return (
        _tool(info)
        for metadata in _texts(index, METADATA)
        for info in _texts(metadata, TOOL_INFO)
    )


def _committed(root: Path) -> None:
    repository = init_repository(root)
    repository.index.add_all()
    repository.index.write()
    author = Signature("recorder", "recorder@example.com")
    _ = repository.create_commit(
        "HEAD", author, author, "record", repository.index.write_tree(), []
    )


@effect
async def _copy(root: Path, sources: OrderedMapping[str, bytes]) -> Ok[None]:
    for name, content in sources.items():
        path = root / name
        raised(await (path.parent >> ensured_directory))
        _ = raised(await (content >> File(path)))
    return Ok(None)


def _record(repo: Path, *, scratch: Path) -> None:
    root = scratch / repo.name
    sources = sources_of(repo)
    value(_copy(root, sources) > run)
    _committed(root)
    chosen = recording_plan(sources, project=repo.name)
    output = scratch / "index.scip"
    indexer = ProcessIndexer.beside(
        scratch / "graph.db",
        installs=indexer_cache(environ),
        venv=scratch / "venv",
    )
    prepared = raised(indexer.prepare(root, plan=chosen) > run)
    outputs = raised(
        indexer.index(root, plan=chosen, output=output, prepared=prepared) > run
    )
    index = b"".join(outputs)
    indexers = FrozenList.of(_tools(index))
    if not chosen.commands or len(chosen.commands) != len(indexers):
        raise IncompleteRecordingError(repo.name)
    recording = Recording(
        repo=repo_digest(sources),
        plan=chosen,
        indexers=indexers,
    )
    files = recording_files(repo)
    files.index.parent.mkdir(parents=True, exist_ok=True)
    _ = files.index.write_bytes(index)
    _ = files.metadata.write_bytes(
        raised(RECORDING.render(recording)).encode() + b"\n"
    )


def main(names: Iterable[str] | None = None) -> int:
    if names is None:
        return main(sys.argv[1:])
    requested = FrozenList.of(names)
    repos = (
        FrozenList.of(recording_repos() / name for name in requested)
        if requested
        else FrozenList.of(
            sorted(
                path for path in recording_repos().iterdir() if path.is_dir()
            )
        )
    )
    for repo in repos:
        with scratch_directory() as scratch:
            _record(repo, scratch=scratch)
    return 0
