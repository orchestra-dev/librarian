from contextlib import contextmanager
from hashlib import blake2b
from importlib.resources import as_file, files
from os import fsdecode, fspath
from pathlib import Path, PurePosixPath
from shlex import split
from shutil import copyfile, rmtree
from stat import S_ISLNK, S_ISREG, S_IXUSR
from subprocess import SubprocessError
from tempfile import mkdtemp
from typing import Final, assert_never, final
lazy from collections.abc import Generator, Iterable, Mapping
lazy from os import stat_result

from pydantic import TypeAdapter, ValidationError
from pygit2 import GitError, IndexEntry, Repository, discover_repository
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.core.hermetic import (
    EnvironmentFailed,
    InsideRepository,
    Scratch,
    TreeRun,
    Unrunnable,
    stale_copies,
    tree_run,
)
from librarian.core.indexers import UV_ENVIRONMENT, UV_SYNC
from librarian.core.keys import INTERPRETER_PROBE, interpreter_of
from librarian.shell.environment import installed, venv_listing
from librarian.shell.infrastructure.shared.files import (
    cache_home,
    claimed,
    lstat_optional,
    read_optional,
    waiting,
)
from librarian.shell.infrastructure.shared.processes import (
    Process,
    Start,
    start_process,
)
from librarian.shell.wire import Listed
lazy from librarian.core.dependencies import Installed
lazy from librarian.core.keys import Interpreter

TREES: Final = "librarian/trees"
DIGEST_SIZE: Final = 8
GITLINK: Final = 0o160000
EXECUTABLE: Final = 0o755
REGULAR: Final = 0o644
PLUGINS: Final = "librarian.shell.plugins"
HYPOTHESIS: Final = "lib/python*/site-packages/hypothesis-*.dist-info"
CHECKOUT: Final = "checkout"
LOCK: Final = "tree.lock"


@final
@record
class Placed:
    path: str
    stamp: str


@final
@record
class TreeSync:
    root: Path
    copied: int
    removed: int


type Manifest = Listed[Placed]
MANIFEST: Final = TypeAdapter(Manifest)


def _stamp(found: stat_result) -> str:
    return (
        f"{found.st_mode}:{found.st_mtime_ns}:{found.st_ctime_ns}"
        f":{found.st_size}:{found.st_ino}"
    )


def _copyable(found: stat_result) -> bool:
    return S_ISREG(found.st_mode) or S_ISLNK(found.st_mode)


def _files(entries: Iterable[object]) -> FrozenOrderedSet[str]:
    return FrozenOrderedSet(
        fspath(entry.path)
        for entry in entries
        if isinstance(entry, IndexEntry) and entry.mode != GITLINK
    )


def _tracked(repository: Repository) -> FrozenOrderedSet[str]:
    index = repository.index
    index.read(force=False)
    return _files(index)


def _within_repository(path: Path) -> bool:
    existing = next(
        (folder for folder in (path, *path.parents) if folder.is_dir()), path
    )
    try:
        return discover_repository(str(existing)) is not None
    except GitError:
        return True


def _written(source: Path, *, staging: Path, found: stat_result) -> None:
    if S_ISLNK(found.st_mode):
        staging.symlink_to(source.readlink())
        return
    _ = copyfile(source, staging)
    staging.chmod(EXECUTABLE if found.st_mode & S_IXUSR else REGULAR)


def _placed(
    source: Path, *, target: Path, staging: Path, found: stat_result
) -> bool:
    staging.unlink(missing_ok=True)
    try:
        _written(source, staging=staging, found=found)
    except FileNotFoundError:
        target.unlink(missing_ok=True)
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    _ = staging.replace(target)
    return True


def _emptied(folder: Path) -> bool:
    try:
        folder.rmdir()
    except OSError:
        return False
    return True


def _removed(root: Path, *, path: str) -> None:
    (root / path).unlink(missing_ok=True)
    for parent in PurePosixPath(path).parents[:-1]:
        if not _emptied(root / parent):
            return


def _has_hypothesis(venv: Path) -> bool:
    return any(venv.glob(HYPOTHESIS))


def _owner(copy: Path) -> PurePosixPath | None:
    data = read_optional(copy / CHECKOUT)
    return PurePosixPath(fsdecode(data)) if data else None


def _present(checkout: PurePosixPath | None) -> bool:
    return checkout is None or Path(checkout).is_dir()


def _removed_copy(copy: Path) -> None:
    with claimed(copy / LOCK) as free:
        if free and not _present(_owner(copy)):
            rmtree(copy, ignore_errors=True)


def _swept(trees: Path) -> None:
    owners = FrozenOrderedDict(
        (copy.name, _owner(copy)) for copy in trees.iterdir() if copy.is_dir()
    )
    existing = FrozenOrderedSet(
        checkout
        for checkout in owners.values()
        if checkout is not None and _present(checkout)
    )
    for name in stale_copies(owners, existing=existing):
        _removed_copy(trees / name)


@contextmanager
def _scratch(runs: Path) -> Generator[Scratch]:
    runs.mkdir(parents=True, exist_ok=True)
    folder = Path(mkdtemp(dir=runs))
    scratch = Scratch.within(PurePosixPath(folder))
    try:
        for each in scratch.folders():
            Path(each).mkdir()
        yield scratch
    finally:
        rmtree(folder, ignore_errors=True)


def _git_dir(repository: Repository) -> Path:
    return Path(repository.path).resolve()


@final
@record
class TrackedTree:
    repository: Repository
    path: Path
    start: Start = start_process

    @classmethod
    def of(
        cls, repository: Repository, *, environment: Mapping[str, str]
    ) -> TrackedTree:
        git_dir = _git_dir(repository).as_posix()
        digest = blake2b(git_dir.encode(), digest_size=DIGEST_SIZE).hexdigest()
        return cls(
            repository=repository,
            path=cache_home(environment) / TREES / digest,
        )

    @property
    def root(self) -> Path:
        return self.path / "tree"

    @property
    def venv(self) -> Path:
        return self.path / "venv"

    def installed(self) -> FrozenList[Installed]:
        return installed(self.venv, listing=venv_listing(self.venv))

    def interpreter(self) -> Interpreter | None:
        python = self.venv / "bin" / "python"
        if not python.exists():
            return None
        try:
            printed = self.start(
                Process(
                    arguments=FrozenList((
                        str(python),
                        "-I",
                        "-S",
                        "-c",
                        INTERPRETER_PROBE,
                    )),
                    cwd=self.path,
                    environment=FrozenOrderedDict(),
                    captured=True,
                )
            )
        except OSError, SubprocessError:
            return None
        return interpreter_of(printed)

    @property
    def _manifest(self) -> Path:
        return self.path / "tree.json"

    def _known(self) -> FrozenOrderedDict[str, str]:
        data = read_optional(self._manifest)
        if data is None:
            return FrozenOrderedDict()
        try:
            placed = MANIFEST.validate_json(data)
        except ValidationError:
            return FrozenOrderedDict()
        return FrozenOrderedDict((each.path, each.stamp) for each in placed)

    def _recorded(self, placed: Mapping[str, str]) -> None:
        staging = self.path / "tree.json.tmp"
        _ = staging.write_bytes(
            MANIFEST.dump_json(
                FrozenList(
                    Placed(path=path, stamp=stamp)
                    for path, stamp in placed.items()
                )
            )
        )
        _ = staging.replace(self._manifest)

    def _named(self) -> None:
        staging = self.path / "checkout.tmp"
        _ = staging.write_bytes(fspath(_git_dir(self.repository)).encode())
        _ = staging.replace(self.path / CHECKOUT)

    def _current(self) -> FrozenOrderedDict[str, stat_result]:
        workdir = Path(self.repository.workdir)
        return FrozenOrderedDict(
            (path, found)
            for path in _tracked(self.repository)
            if (found := lstat_optional(workdir / path)) is not None
            and _copyable(found)
        )

    def _copied(self, path: str, *, found: stat_result) -> Placed | None:
        placed = _placed(
            Path(self.repository.workdir) / path,
            target=self.root / path,
            staging=self.path / "staging",
            found=found,
        )
        return Placed(path=path, stamp=_stamp(found)) if placed else None

    def _synced(self) -> TreeSync:
        self._named()
        known = self._known()
        if not known:
            rmtree(self.root, ignore_errors=True)
        current = self._current()
        gone = FrozenList(path for path in known if path not in current)
        for path in gone:
            _removed(self.root, path=path)
        changed = FrozenList(
            copied
            for path, found in current.items()
            if known.get(path) != _stamp(found)
            and (copied := self._copied(path, found=found)) is not None
        )
        kept = FrozenOrderedDict(
            (path, stamp) for path, stamp in known.items() if path in current
        )
        if gone or changed:
            self._recorded(
                kept
                | FrozenOrderedDict((each.path, each.stamp) for each in changed)
            )
        return TreeSync(root=self.root, copied=len(changed), removed=len(gone))

    def synced(self) -> TreeSync | InsideRepository:
        if _within_repository(self.path):
            return InsideRepository(path=PurePosixPath(self.path))
        self.root.mkdir(parents=True, exist_ok=True)
        with waiting(self.path / LOCK):
            synced = self._synced()
        _swept(self.path.parent)
        return synced

    def _environment(self) -> Path | EnvironmentFailed:
        arguments = FrozenList(split(UV_SYNC))
        try:
            _ = self.start(
                Process(
                    arguments=arguments,
                    cwd=self.root,
                    environment=FrozenOrderedDict((
                        (UV_ENVIRONMENT, str(self.venv)),
                    )),
                    captured=True,
                )
            )
        except OSError, SubprocessError:
            return EnvironmentFailed(command=arguments)
        return self.venv

    def _ready(self) -> Path | Unrunnable:
        match self.synced():
            case InsideRepository() as inside:
                return inside
            case _:
                return self._environment()

    @contextmanager
    def run(self) -> Generator[TreeRun | Unrunnable]:
        match ready := self._ready():
            case Path() as venv:
                with (
                    _scratch(self.path / "runs") as scratch,
                    as_file(files(PLUGINS)) as plugins,
                ):
                    yield tree_run(
                        PurePosixPath(self.root),
                        venv=PurePosixPath(venv),
                        scratch=scratch,
                        plugins=PurePosixPath(plugins)
                        if _has_hypothesis(venv)
                        else None,
                    )
            case InsideRepository() | EnvironmentFailed() as failed:
                yield failed
            case _:
                assert_never(ready)
