from hashlib import sha256
from pathlib import Path
from typing import Final, final
lazy from collections.abc import Callable

from pygit2 import Repository, discover_repository
from std.codec import Json, Tags, decode
from std.collections import FrozenList, FrozenOrderedDict, OrderedMapping
from std.files import read, resolved_path
from std.record import record
from std.result import Err, raised, value
lazy from std.collections import OrderedSequence

from librarian.core.indexers import IndexPlan
from librarian.core.scip import IndexerPin
from librarian.shell.file_reads import glob_paths
from librarian.shell.manifests import ConfigReads
from librarian.shell.runtime import run

ROOT: Final = raised(Path(__file__) >> resolved_path > run).parent.parent
RERECORD: Final = "uv run python -m tools.record_indexes"


@final
@record
class RecordingFiles:
    repo: Path
    metadata: Path
    index: Path


def recording_repos() -> Path:
    return ROOT / "tests/data/repos"


def recording_files(repo: Path) -> RecordingFiles:
    indexes = ROOT / "tests/data/indexes"
    return RecordingFiles(
        repo=repo,
        metadata=indexes / f"{repo.name}.json",
        index=indexes / f"{repo.name}.scip",
    )


@final
@record
class Recording:
    repo: str
    plan: IndexPlan
    indexers: FrozenList[IndexerPin]


RECORDING: Final = Json(Recording, tags=Tags.OMITTED)


@final
class StaleRecordingError(AssertionError):
    def __init__(self, name: str) -> None:
        super().__init__(
            f"the recorded index of tests/data/repos/{name} is stale; rerecord it with: {RERECORD} {name}"
        )


@final
@record
class Recorded:
    index: bytes
    commands: FrozenList[str]


def _ignored(repo: Path) -> Callable[[Path], bool]:
    match discover_repository(str(repo)):
        case str(found):
            repository = Repository(found)

            def ignored(path: Path) -> bool:
                return repository.path_is_ignored(
                    path.relative_to(repo).as_posix()
                )

            return ignored
        case _:

            def no_ignored(_: Path) -> bool:
                return False

            return no_ignored


def sources_of(repo: Path) -> OrderedMapping[str, bytes]:
    ignored = _ignored(repo)
    paths = value(glob_paths(repo, "**/*") > run)

    def relative(path: Path) -> str:
        return path.relative_to(repo).as_posix()

    return FrozenOrderedDict.of_pairs(
        (relative(path), path.read_bytes())
        for path in sorted(paths, key=relative)
        if path.is_file() and not ignored(path)
    )


def repo_digest(sources: OrderedMapping[str, bytes]) -> str:
    digest = sha256()
    for path, content in sources.items():
        name = path.encode()
        digest.update(len(name).to_bytes(8) + name)
        digest.update(len(content).to_bytes(8) + content)
    return digest.hexdigest()


def recording_plan(
    sources: OrderedMapping[str, bytes],
    *,
    project: str,
) -> IndexPlan:
    def contents(names: OrderedSequence[str]) -> OrderedMapping[str, bytes]:
        return FrozenOrderedDict.of_pairs(
            (name, data)
            for name in names
            if (data := sources.get(name)) is not None
        )

    reads = ConfigReads(contents, tracked=sources)
    return reads.plan(project=project)


def recorded(files: RecordingFiles) -> Recorded:
    loaded = files.metadata >> read >> decode(RECORDING) > run
    sources = sources_of(files.repo)
    name = files.repo.name
    match loaded:
        case Err():
            raise StaleRecordingError(name)
        case _:
            if loaded.value.repo != repo_digest(
                sources
            ) or loaded.value.plan != recording_plan(sources, project=name):
                raise StaleRecordingError(name)
    return Recorded(
        index=files.index.read_bytes(),
        commands=loaded.value.plan.commands,
    )
