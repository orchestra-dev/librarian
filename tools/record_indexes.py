import sys
from os import environ
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from typing import Final
lazy from collections.abc import Sequence

from pygit2 import Signature, init_repository
from std.collections import FrozenList

from librarian.core.indexers import plan
from librarian.core.scip import fields
from librarian.shell.infrastructure.index import (
    ProcessIndexer,
    available,
    indexer_cache,
    unwrapped,
)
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


def _texts(data: bytes, *numbers: int) -> FrozenList[bytes]:
    return FrozenList(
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


def _tools(index: bytes) -> FrozenList[Tool]:
    return FrozenList(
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


def _record(repo: Path, *, scratch: Path) -> None:
    root = scratch / repo.name
    files = FrozenList(
        path.relative_to(repo).as_posix() for path in repo_files(repo)
    )
    for name in files:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        _ = copyfile(repo / name, root / name)
    _committed(root)
    chosen = plan(
        files,
        project=repo.name,
        installed=available(),
        has_tsconfig=(root / "tsconfig.json").exists(),
        has_uv_lock=(root / "uv.lock").exists(),
    )
    output = scratch / "index.scip"
    ProcessIndexer.beside(
        root / ".git" / "librarian" / "graph.db",
        installs=indexer_cache(environ),
        venv=scratch / "venv",
    ).index(root, plan=chosen, output=output)
    index = output.read_bytes()
    recording = Recording(
        repo=repo_digest(repo), commands=chosen.commands, indexers=_tools(index)
    )
    INDEXES.mkdir(parents=True, exist_ok=True)
    _ = (INDEXES / f"{repo.name}.scip").write_bytes(index)
    _ = (INDEXES / f"{repo.name}.json").write_bytes(
        RECORDING.dump_json(recording, indent=2) + b"\n"
    )


def main(names: Sequence[str]) -> int:
    repos = (
        FrozenList(REPOS / name for name in names)
        if names
        else FrozenList(
            sorted(path for path in REPOS.iterdir() if path.is_dir())
        )
    )
    for repo in repos:
        with TemporaryDirectory() as scratch:
            _record(repo, scratch=Path(scratch))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
