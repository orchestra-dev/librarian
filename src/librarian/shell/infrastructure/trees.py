from contextlib import contextmanager
from enum import Enum, auto
from functools import partial
from importlib.resources import as_file, files
from os import fspath
from pathlib import Path, PurePosixPath
from shlex import split
from shutil import copyfile, rmtree
from stat import S_ISLNK, S_ISREG, S_IXUSR
from subprocess import SubprocessError
from typing import Final, assert_never, final
lazy from collections.abc import Callable, Generator, Iterable, Iterator
lazy from os import stat_result

from pydantic import TypeAdapter, ValidationError
from pygit2 import IndexEntry, Repository
from std import effect
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSet,
)
from std.effect import Effect, collected, threaded
from std.files import allocate_directory, write_bytes
from std.record import record, stateful
from std.result import Err, Ok, catching, raised, value

from librarian.core.hermetic import (
    EnvironmentFailed,
    Scratch,
    TreeRun,
    Unrunnable,
    tree_run,
)
from librarian.core.indexers import UV_ENVIRONMENT, UV_LOCK, UV_SYNC
from librarian.core.keys import INTERPRETER_PROBE, interpreter_of
from librarian.shell.infrastructure.shared.files import (
    STATE_DIR,
    directories_below,
    ensure_directory,
    lstat_all,
    read_optional,
    resolved,
    waiting,
    worktree_state,
)
from librarian.shell.infrastructure.shared.processes import (
    Process,
    ProcessOutput,
    Start,
    start_process,
)
from librarian.shell.installations import installed, venv_listing
from librarian.shell.runtime import run
from librarian.shell.wire import Listed
lazy from librarian.core.dependencies import Installed
lazy from librarian.core.keys import Interpreter

TREE: Final = "tree"
GITLINK: Final = 0o160000
EXECUTABLE: Final = 0o755
REGULAR: Final = 0o644
PLUGINS: Final = "librarian.shell.plugins"
HYPOTHESIS: Final = "lib/python*/site-packages/hypothesis-*.dist-info"
PYPROJECT: Final = "pyproject.toml"
ENVIRONMENT_INPUTS: Final = FrozenOrderedSet((
    UV_LOCK,
    PYPROJECT,
    "uv.toml",
    ".python-version",
))


class _Purpose(Enum):
    KEY = auto()
    RUN = auto()


@final
@record
class Placed:
    path: PurePosixPath
    stamp: str


@final
@record
class TreeSync:
    root: Path
    copied: int
    removed: int


type Manifest = Listed[Placed]
MANIFEST: Final = TypeAdapter(Manifest)


def _environment_inputs(placed: OrderedMapping[str, str]) -> bytes | None:
    if UV_LOCK not in placed or PYPROJECT not in placed:
        return None
    inputs = (
        Placed(path=PurePosixPath(name), stamp=stamp)
        for name, stamp in sorted(placed.items())
        if PurePosixPath(name).name in ENVIRONMENT_INPUTS
    )
    return MANIFEST.dump_json(FrozenList(inputs))


def _stamp(found: stat_result) -> str:
    return (
        f"{found.st_mode}:{found.st_mtime_ns}:{found.st_ctime_ns}"
        f":{found.st_size}:{found.st_ino}"
    )


def _copyable(found: stat_result) -> bool:
    return S_ISREG(found.st_mode) or S_ISLNK(found.st_mode)


def _files(entries: Iterable[object]) -> OrderedSet[str]:
    return FrozenOrderedSet(
        fspath(entry.path)
        for entry in entries
        if isinstance(entry, IndexEntry) and entry.mode != GITLINK
    )


def _tracked(repository: Repository) -> OrderedSet[str]:
    index = repository.index
    index.read(force=False)
    return _files(index)


@effect.catching(FileNotFoundError)
async def _written(source: Path, *, staging: Path, found: stat_result) -> None:
    if S_ISLNK(found.st_mode):
        link = value(await threaded(source.readlink))
        value(await threaded(partial(staging.symlink_to, link)))
        return
    _ = value(await threaded(partial(copyfile, source, staging)))
    mode = EXECUTABLE if found.st_mode & S_IXUSR else REGULAR
    value(await threaded(partial(staging.chmod, mode)))


@effect.effect
async def _placed(
    source: Path, *, target: Path, staging: Path, found: stat_result
) -> Ok[Path | None]:
    value(await threaded(partial(staging.unlink, missing_ok=True)))
    written = await _written(source, staging=staging, found=found)
    if isinstance(written, Err):
        value(await threaded(partial(target.unlink, missing_ok=True)))
        return Ok(None)
    value(await directories_below(staging.parent, target.parent))
    return Ok(value(await threaded(partial(staging.replace, target))))


def _empty(folder: Path) -> Effect[None, OSError]:
    return threaded(folder.rmdir, catching=OSError)


@effect.effect
async def _removed(root: Path, *, paths: Iterable[str]) -> Ok[None]:
    for path in paths:
        value(await threaded(partial((root / path).unlink, missing_ok=True)))
        for parent in PurePosixPath(path).parents[:-1]:
            if isinstance(await _empty(root / parent), Err):
                break
    return Ok(None)


def _has_hypothesis(glob: Callable[[str], Iterator[Path]]) -> bool:
    return any(glob(HYPOTHESIS))


@contextmanager
def _scratch(runs: Path) -> Generator[Scratch]:
    folder = raised(
        run(
            threaded(partial(runs.mkdir, exist_ok=True))
            >> allocate_directory(prefix="tmp", inside=runs)
        )
    )
    scratch = Scratch.within(PurePosixPath(folder))
    try:
        _ = value(
            run(
                collected(
                    (
                        threaded(Path(folder).mkdir)
                        for folder in scratch.folders()
                    ),
                    at_once=1,
                )
            )
        )
        yield scratch
    finally:
        _clean(folder)


def _clean(folder: Path) -> None:
    value(run(threaded(partial(rmtree, folder, ignore_errors=True))))


@final
@stateful
class TrackedTree:
    repository: Repository
    path: Path
    start: Start = start_process

    @classmethod
    def of(cls, repository: Repository) -> TrackedTree:
        return cls(
            repository=repository,
            path=resolved(Path(repository.path)) / STATE_DIR / TREE,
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
        printed = catching(OSError, SubprocessError)(self.start)(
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
                output=ProcessOutput.CAPTURE,
            )
        )
        return (
            interpreter_of(printed.value) if isinstance(printed, Ok) else None
        )

    @property
    def _manifest(self) -> Path:
        return self.path / "tree.json"

    def _known(self) -> OrderedMapping[str, str]:
        data = read_optional(self._manifest)
        if data is None:
            return FrozenOrderedDict()
        placed = _read_manifest(data)
        if isinstance(placed, Err):
            return FrozenOrderedDict()
        return FrozenOrderedDict(
            (str(each.path), each.stamp) for each in placed.value
        )

    def _recorded(self, placed: OrderedMapping[str, str]) -> None:
        staging = self.path / "tree.json.tmp"
        _ = staging.write_bytes(
            MANIFEST.dump_json(
                FrozenList(
                    Placed(path=PurePosixPath(path), stamp=stamp)
                    for path, stamp in placed.items()
                )
            )
        )
        _ = staging.replace(self._manifest)

    def _current(self) -> OrderedMapping[str, stat_result]:
        workdir = Path(self.repository.workdir)
        return FrozenOrderedDict(
            (path, found)
            for path, found in lstat_all(
                workdir, _tracked(self.repository)
            ).items()
            if _copyable(found)
        )

    @effect.effect
    async def _copied(
        self, path: str, *, workdir: Path, found: stat_result
    ) -> Ok[Placed | None]:
        placed = await _placed(
            workdir / path,
            target=self.root / path,
            staging=self.path / "staging",
            found=found,
        )
        return Ok(
            Placed(path=PurePosixPath(path), stamp=_stamp(found))
            if value(placed) is not None
            else None
        )

    def _synced(self, purpose: _Purpose) -> TreeSync | EnvironmentFailed:
        known = self._known()
        if not known:
            _clean(self.root)
        ensure_directory(self.root)
        current = self._current()
        gone = FrozenList(path for path in known if path not in current)
        if gone:
            value(run(_removed(self.root, paths=gone)))
        workdir = Path(self.repository.workdir)
        copied = value(
            run(
                collected(
                    (
                        self._copied(path, workdir=workdir, found=found)
                        for path, found in current.items()
                        if known.get(path) != _stamp(found)
                    ),
                    at_once=1,
                )
            )
        )
        changed = FrozenList(each for each in copied if each is not None)
        kept = FrozenOrderedDict(
            (path, stamp) for path, stamp in known.items() if path in current
        )
        placed = kept | FrozenOrderedDict(
            (str(each.path), each.stamp) for each in changed
        )
        if gone or changed:
            self._recorded(placed)
        if failed := self._prepare(
            _environment_inputs(placed), purpose=purpose
        ):
            return failed
        return TreeSync(root=self.root, copied=len(changed), removed=len(gone))

    def synced(self) -> TreeSync | EnvironmentFailed:
        return self._locked(_Purpose.KEY)

    def _locked(self, purpose: _Purpose) -> TreeSync | EnvironmentFailed:
        worktree_state(
            Path(self.repository.workdir),
            git_dir=resolved(Path(self.repository.path)),
            path=self.path,
        )
        with waiting(self.path / "tree.lock"):
            return self._synced(purpose)

    def _prepare(
        self, inputs: bytes | None, *, purpose: _Purpose
    ) -> EnvironmentFailed | None:
        marker = self.venv / ".librarian-inputs"
        if purpose is _Purpose.KEY and (
            inputs is None or read_optional(marker) == inputs
        ):
            return None
        value(run(threaded(partial(marker.unlink, missing_ok=True))))
        arguments = FrozenList(split(UV_SYNC))
        synced = catching(OSError, SubprocessError)(self.start)(
            Process(
                arguments=arguments,
                cwd=self.root,
                environment=FrozenOrderedDict((
                    (UV_ENVIRONMENT, str(self.venv)),
                )),
                output=ProcessOutput.CAPTURE,
            )
        )
        if isinstance(synced, Err):
            return EnvironmentFailed(command=arguments)
        if inputs is not None:
            _ = raised(run(write_bytes(marker, inputs)))
        return None

    @contextmanager
    def run(self) -> Generator[TreeRun | Unrunnable]:
        match ready := self._locked(_Purpose.RUN):
            case TreeSync():
                venv = self.venv
                with (
                    _scratch(self.path / "runs") as scratch,
                    as_file(files(PLUGINS)) as plugins,
                ):
                    yield tree_run(
                        PurePosixPath(self.root),
                        venv=PurePosixPath(venv),
                        scratch=scratch,
                        plugins=PurePosixPath(plugins)
                        if value(
                            run(threaded(partial(_has_hypothesis, venv.glob)))
                        )
                        else None,
                    )
            case EnvironmentFailed() as failed:
                yield failed
            case _:
                assert_never(ready)


@catching(ValidationError)
def _read_manifest(data: bytes) -> FrozenList[Placed]:
    return MANIFEST.validate_json(data)
