import sys
from asyncio import to_thread
from os import environ
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from typing import Final
lazy from collections.abc import Iterable, Iterator

from pygit2 import Signature, init_repository
from std.collections import FrozenList
from std.effect import effect, threaded
from std.result import Ok, value

from librarian.core.indexers import TsconfigPresence, UvLockPresence, plan
from librarian.core.scip import fields
from librarian.shell.infrastructure.index import (
    ProcessIndexer,
    indexer_cache,
    unwrapped,
)
from librarian.shell.runtime import run
from tools.recordings import (
    INDEXES,
    RECORDING,
    REPOS,
    Recording,
    Tool,
    repo_digest,
    repo_files,
)

METADATA: Final = 1
TOOL_INFO: Final = 2
TOOL_NAME: Final = 1
TOOL_VERSION: Final = 2


def _texts(data: bytes, *numbers: int) -> Iterator[bytes]:
    return (
        field.value
        for field in unwrapped(fields(data))
        if field.number in numbers and isinstance(field.value, bytes)
    )


def _tool(info: bytes) -> Tool:
    name = _texts(info, TOOL_NAME)
    version = _texts(info, TOOL_VERSION)
    return Tool(
        name=b"".join(name).decode(), version=b"".join(version).decode()
    )


def _tools(index: bytes) -> Iterator[Tool]:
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
async def _copy(repo: Path, *, root: Path, files: Iterable[str]) -> Ok[None]:
    for name in files:
        await to_thread((root / name).parent.mkdir, parents=True, exist_ok=True)
        _ = await to_thread(copyfile, repo / name, root / name)
    return Ok(None)


def _record(repo: Path, *, scratch: Path) -> None:
    root = scratch / repo.name
    files = FrozenList(
        path.relative_to(repo).as_posix() for path in repo_files(repo)
    )
    value(run(_copy(repo, root=root, files=files)))
    _committed(root)
    chosen = plan(
        files,
        project=repo.name,
        has_tsconfig=(
            TsconfigPresence.PRESENT
            if (root / "tsconfig.json").exists()
            else TsconfigPresence.ABSENT
        ),
        has_uv_lock=(
            UvLockPresence.PRESENT
            if (root / "uv.lock").exists()
            else UvLockPresence.ABSENT
        ),
    )
    output = scratch / "index.scip"
    ProcessIndexer.beside(
        root / ".git" / "librarian" / "graph.db",
        installs=indexer_cache(environ),
        venv=scratch / "venv",
    ).index(root, plan=chosen, output=output)
    index = output.read_bytes()
    recording = Recording(
        repo=repo_digest(repo),
        commands=chosen.commands,
        indexers=FrozenList(_tools(index)),
    )
    INDEXES.mkdir(parents=True, exist_ok=True)
    _ = (INDEXES / f"{repo.name}.scip").write_bytes(index)
    _ = (INDEXES / f"{repo.name}.json").write_bytes(
        RECORDING.dump_json(recording, indent=2) + b"\n"
    )


def main(names: Iterable[str] | None = None) -> int:
    if names is None:
        return main(sys.argv[1:])
    requested = FrozenList(names)
    repos = (
        FrozenList(REPOS / name for name in requested)
        if requested
        else FrozenList(
            sorted(path for path in REPOS.iterdir() if path.is_dir())
        )
    )
    for repo in repos:
        with value(run(threaded(TemporaryDirectory))) as scratch:
            _record(repo, scratch=Path(scratch))
    return 0
