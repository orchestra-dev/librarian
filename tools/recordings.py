from hashlib import sha256
from pathlib import Path
from typing import Final, TypedDict, final
lazy from collections.abc import Callable

from pydantic import TypeAdapter
from pygit2 import Repository, discover_repository
from std.collections import FrozenList
from std.effect import threaded
from std.record import record
from std.result import value

from librarian.shell.runtime import run
from librarian.shell.wire import Listed
from tools._files import glob_paths

ROOT: Final = value(run(threaded(Path(__file__).resolve))).parent.parent
REPOS: Final = ROOT / "tests/data/repos"
INDEXES: Final = ROOT / "tests/data/indexes"
RERECORD: Final = "uv run python -m tools.record_indexes"


class Tool(TypedDict, closed=True):
    name: str
    version: str


class Recording(TypedDict, closed=True):
    repo: str
    commands: Listed[str]
    indexers: Listed[Tool]


RECORDING: Final = TypeAdapter(Recording)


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


def repo_files(repo: Path) -> FrozenList[Path]:
    ignored = _ignored(repo)
    paths = value(run(glob_paths(repo, "**/*")))

    def relative(path: Path) -> str:
        return path.relative_to(repo).as_posix()

    return FrozenList(
        sorted(
            (path for path in paths if path.is_file() and not ignored(path)),
            key=relative,
        )
    )


def repo_digest(repo: Path) -> str:
    digest = sha256()
    for path in repo_files(repo):
        name = path.relative_to(repo).as_posix().encode()
        content = path.read_bytes()
        digest.update(len(name).to_bytes(8) + name)
        digest.update(len(content).to_bytes(8) + content)
    return digest.hexdigest()


def recorded(
    name: str, *, repos: Path = REPOS, indexes: Path = INDEXES
) -> Recorded:
    recording = RECORDING.validate_json((indexes / f"{name}.json").read_bytes())
    if recording.get("repo") != repo_digest(repos / name):
        raise StaleRecordingError(name)
    return Recorded(
        index=(indexes / f"{name}.scip").read_bytes(),
        commands=recording.get("commands"),
    )
