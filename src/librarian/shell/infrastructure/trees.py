from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from importlib.resources import as_file, files
from os import fspath
from pathlib import Path, PurePosixPath
from shlex import split
from shutil import copyfile
from stat import S_ISLNK, S_ISREG, S_IXUSR
from subprocess import CalledProcessError, SubprocessError
from typing import Final, Never, assert_never, final
lazy from collections.abc import Generator, Iterable, Iterator
lazy from os import stat_result

from pygit2 import IndexEntry, Repository
from std import blocking, effect
from std.codec import Json
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSet,
)
from std.effect import collected
from std.files import read, unlinked, write
from std.record import record, stateful
from std.result import Err, Ok, Result, catching, raised, value
lazy from std.collections import OrderedSequence

from librarian.core.dependencies import Local, dependencies
from librarian.core.digests import Mode
from librarian.core.hermetic import (
    PYTEST,
    TRACKED_PYTEST,
    EnvironmentFailed,
    InstallationScope,
    Isolation,
    PreparationFailure,
    PytestProfile,
    PytestResult,
    Scratch,
    TreeRun,
    TreeSync,
    Unrunnable,
    pytest_limitation,
    tree_run,
)
from librarian.core.indexers import (
    ENVIRONMENT_INPUTS,
    PYPROJECT,
    UV_LOCK,
    UV_SYNC,
)
from librarian.core.keys import INTERPRETER_PROBE, interpreter_of
from librarian.core.tree import DEPENDENCIES, InvalidPath, parse_paths
from librarian.shell.environment import ProjectLock
from librarian.shell.file_reads import file_stamp, glob_paths, lstat_all
from librarian.shell.infrastructure.shared.files import (
    STATE_DIR,
    Removal,
    directories_below,
    ensure_directory,
    read_optional,
    remove_tree,
    resolved,
    scratch_directory,
    waiting,
    worktree_state,
)
from librarian.shell.infrastructure.shared.installation import (
    Installation,
    local_installation,
)
from librarian.shell.infrastructure.shared.processes import (
    Inherit,
    Process,
    ProcessOutput,
    Start,
    start_process,
)
from librarian.shell.installations import (
    PackageDetails,
    installed,
    uv_environment,
    venv_listing,
)
from librarian.shell.manifests import LOCKFILE, read_lock
from librarian.shell.runtime import run
from librarian.shell.tracked_files import (
    mounted_digests,
    tracked_digests,
)
lazy from librarian.core.dependencies import Installed
lazy from librarian.core.keys import Interpreter, Snapshot

TREE: Final = "tree"
GITLINK: Final = 0o160000
EXECUTABLE: Final = 0o755
REGULAR: Final = 0o644
PLUGINS: Final = "librarian.shell.plugins"
HYPOTHESIS: Final = "lib/python*/site-packages/hypothesis-*.dist-info"
SYNC_COMMAND: Final = FrozenList(split(UV_SYNC))
BWRAP: Final = "/usr/bin/bwrap"
NAMESPACES: Final = FrozenList((
    BWRAP,
    "--unshare-net",
    "--unshare-ipc",
    "--unshare-pid",
    "--die-with-parent",
    "--new-session",
    "--dev",
    "/dev",
    "--proc",
    "/proc",
))
SYSTEM_MOUNTS: Final = ("/usr", "/bin", "/lib", "/lib64", "/etc/ld.so.cache")


@final
@record
class Placed:
    path: PurePosixPath
    stamp: str


type Manifest = FrozenList[Placed]
MANIFEST: Final = Json(Manifest, preserve_type=False)


def _environment_inputs(placed: OrderedMapping[str, str]) -> bytes | None:
    if UV_LOCK not in placed or PYPROJECT not in placed:
        return None
    inputs = (
        Placed(path=PurePosixPath(name), stamp=stamp)
        for name, stamp in sorted(placed.items())
        if PurePosixPath(name).name in ENVIRONMENT_INPUTS
    )
    manifest = FrozenList(inputs)
    return raised(MANIFEST.render(manifest)).encode()


def _installation_inputs(
    snapshot: Snapshot,
    *,
    scope: InstallationScope,
    profile: PytestProfile,
) -> bytes | None:
    if (
        scope is not InstallationScope.CHECKOUT
        or profile.isolation is not Isolation.TRACKED_TREE
        or not snapshot.lock
        or snapshot.pins.interpreter is None
    ):
        return None
    environment = FrozenOrderedDict(
        (str(path), digest)
        for path, digest in snapshot.project_files.items()
        if path.name in ENVIRONMENT_INPUTS
    )
    if any(digest.mode is Mode.SYMLINK for digest in environment.values()):
        return None
    config = _environment_inputs(
        FrozenOrderedDict(
            (name, repr(digest)) for name, digest in environment.items()
        )
    )
    return (
        repr((snapshot.pins.interpreter, SYNC_COMMAND, config)).encode()
        if config is not None
        else None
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
    _ = await blocking.call(
        partial(copyfile, source, staging, follow_symlinks=False)
    )
    if S_ISLNK(found.st_mode):
        return
    mode = EXECUTABLE if found.st_mode & S_IXUSR else REGULAR
    _ = await blocking.call(partial(staging.chmod, mode))


@effect.effect
async def _discard(path: Path) -> Ok[None]:
    match await (path >> unlinked):
        case Err(error) if not isinstance(error, FileNotFoundError):
            raise error
        case _:
            pass
    return Ok(None)


@effect.effect
async def _placed(
    source: Path,
    *,
    target: Path,
    staging: Path,
    found: stat_result,
) -> Result[Path | None, Never]:
    value(await _discard(staging))
    match await _written(source, staging=staging, found=found):
        case Err():
            value(await _discard(target))
            return Ok(None)
        case _:
            pass
    value(await directories_below(staging.parent, target.parent))
    return await blocking.call(partial(staging.replace, target))


@effect.catching(OSError)
async def _empty(folder: Path) -> None:
    _ = await blocking.call(folder.rmdir)


@effect.effect
async def _removed(root: Path, *, path_names: Iterable[str]) -> Ok[None]:
    for path in path_names:
        value(await _discard(root / path))
        for parent in PurePosixPath(path).parents[:-1]:
            match await _empty(root / parent):
                case Err():
                    break
                case _:
                    pass
    return Ok(None)


def _scratch(folder: Path) -> Scratch:
    ensure_directory(folder)
    scratch = Scratch.within(PurePosixPath(folder))
    for path in scratch.folders():
        ensure_directory(Path(path))
    return scratch


@effect.effect
async def _projected(root: Path) -> Result[OrderedSequence[str], Never]:
    walk = root.walk

    def listing() -> OrderedSequence[str]:
        return FrozenList(
            (folder / name).relative_to(root).as_posix()
            for folder, _, names in walk()
            for name in names
        )

    return await blocking.call(listing)


def _matches(root: Path, *, snapshot: Snapshot) -> bool:
    listed = value(_projected(root) > run)
    paths = parse_paths(listed)
    match paths:
        case InvalidPath():
            return False
        case _:
            pass
    expected = snapshot.project_files
    return (
        len(listed) == len(expected)
        and tracked_digests(root, paths) == expected
    )


@effect.catching(OSError)
async def _link(python: Path) -> Path:
    return value(await blocking.call(python.readlink))


def _python_homes(python: Path) -> Iterator[str]:
    yield str(resolved(python).parent.parent)
    match linked := (_link(python) > run):
        case Ok():
            yield str((python.parent / linked.value).parent.parent)
        case _:
            pass


def _runtime_mounts(found: TreeRun, *, python: Path) -> Iterator[str]:
    plugin = found.environment.get("PYTHONPATH")
    paths = FrozenOrderedSet((
        str(found.root),
        str(python.parent.parent),
        *_python_homes(python),
        *((plugin,) if plugin is not None else ()),
    ))
    yield from (
        flag for path in SYSTEM_MOUNTS for flag in ("--ro-bind-try", path, path)
    )
    yield from (
        flag
        for path in paths
        if path != "/"
        for flag in ("--ro-bind", path, path)
    )


def _sandbox(found: TreeRun, *, scratch: Scratch, start: Start) -> TreeRun:
    if found.requested.isolation is Isolation.TRACKED_TREE:
        return found
    python, *_ = found.command
    writable = str(scratch.home.parent)
    prefix = FrozenList((
        *NAMESPACES,
        *_runtime_mounts(found, python=Path(python)),
        "--bind",
        writable,
        writable,
        "--chdir",
        str(found.root),
        "--",
    ))
    match catching(OSError, SubprocessError)(start)(
        Process(
            arguments=FrozenList((
                *prefix,
                python,
                "-I",
                "-S",
                "-c",
                "pass",
            )),
            cwd=Path(found.root),
            environment=found.environment,
            output=ProcessOutput.SILENT,
            inherit=Inherit.NONE,
        )
    ):
        case Err():
            return found
        case _:
            pass
    return replace(
        found,
        command=FrozenList((*prefix, *found.command)),
        isolation=Isolation.NAMESPACES,
        limitation=pytest_limitation(
            found.requested, isolation=Isolation.NAMESPACES
        ),
    )


def _executed(
    found: TreeRun,
    *,
    arguments: Iterable[str],
    start: Start,
) -> PytestResult | EnvironmentFailed:
    process = Process(
        arguments=FrozenList((*found.command, *arguments)),
        cwd=Path(found.root),
        environment=found.environment,
        output=ProcessOutput.SILENT,
        inherit=Inherit.NONE,
    )
    match catching(OSError, CalledProcessError)(start)(process):
        case Ok():
            return PytestResult(exit_code=0, limitation=found.limitation)
        case Err(error=CalledProcessError(returncode=status)):
            return PytestResult(exit_code=status, limitation=found.limitation)
        case _:
            return EnvironmentFailed(command=PYTEST)


@final
@stateful
class _Projection:
    owner: TrackedTree

    @property
    def _manifest(self) -> Path:
        return self.owner.path / "tree.json"

    def known(self) -> OrderedMapping[str, str]:
        match self._manifest >> read(MANIFEST) > run:
            case Ok(placed):
                return FrozenOrderedDict(
                    (str(each.path), each.stamp) for each in placed
                )
            case _:
                return FrozenOrderedDict()

    def _recorded(self, placed: OrderedMapping[str, str]) -> None:
        entries = FrozenList(
            Placed(path=PurePosixPath(path), stamp=stamp)
            for path, stamp in placed.items()
        )
        raised(
            Ok(entries) >> write(MANIFEST, mode="replace") >> self._manifest
            > run
        )

    def _current(self) -> OrderedMapping[str, stat_result]:
        workdir = Path(self.owner.repository.workdir)
        return FrozenOrderedDict(
            (path, found)
            for path, found in lstat_all(
                workdir, _tracked(self.owner.repository)
            ).items()
            if _copyable(found)
        )

    @effect.effect
    async def _copied(
        self,
        path_text: str,
        *,
        workdir: Path,
        found: stat_result,
    ) -> Ok[Placed | None]:
        placed = await _placed(
            workdir / path_text,
            target=self.owner.root / path_text,
            staging=self.owner.path / "staging",
            found=found,
        )
        return Ok(
            Placed(path=PurePosixPath(path_text), stamp=file_stamp(found))
            if value(placed) is not None
            else None
        )

    def synced(
        self,
        snapshot: Snapshot | None,
        *,
        known: OrderedMapping[str, str],
    ) -> TreeSync | EnvironmentFailed:
        if not known:
            remove_tree(self.owner.root, mode=Removal.BEST_EFFORT)
        ensure_directory(self.owner.root)
        current = self._current()
        gone = FrozenList(path for path in known if path not in current)
        if gone:
            value(_removed(self.owner.root, path_names=gone) > run)
        workdir = Path(self.owner.repository.workdir)
        copied = value(
            collected(
                (
                    self._copied(path, workdir=workdir, found=found)
                    for path, found in current.items()
                    if known.get(path) != file_stamp(found)
                ),
                at_once=1,
            )
            > run
        )
        changed = FrozenList(each for each in copied if each is not None)
        kept = FrozenOrderedDict(
            (path, stamp) for path, stamp in known.items() if path in current
        )
        placed = kept | FrozenOrderedDict(
            (str(each.path), each.stamp) for each in changed
        )
        if snapshot is None and (gone or changed or not known):
            self._recorded(placed)
        if failed := self._prepare(
            _environment_inputs(placed), snapshot=snapshot
        ):
            return failed
        return TreeSync(
            root=self.owner.root, copied=len(changed), removed=len(gone)
        )

    def _lock(self, snapshot: Snapshot | None) -> ProjectLock | None:
        if snapshot is None or LOCKFILE not in snapshot.files:
            return None
        config = read_lock(read_optional(self.owner.root / UV_LOCK))
        return ProjectLock.of(config, versions=snapshot.lock)

    def _sync_command(
        self,
        lock: ProjectLock | None,
    ) -> FrozenList[str] | EnvironmentFailed:
        if self.owner.installation is None:
            return SYNC_COMMAND
        if lock is None or not lock.sources:
            return EnvironmentFailed(
                command=SYNC_COMMAND,
                reason=PreparationFailure.DEPENDENCIES_CHANGED,
            )
        return FrozenList((
            *SYNC_COMMAND,
            *(
                f"--reinstall-package={package.name}"
                for package in lock.sources
                if isinstance(package.source, Local)
            ),
        ))

    def _prepare(
        self,
        inputs: bytes | None,
        *,
        snapshot: Snapshot | None,
    ) -> EnvironmentFailed | None:
        marker = self.owner.venv / ".librarian-inputs"
        if snapshot is None and (
            inputs is None or read_optional(marker) == inputs
        ):
            return None
        value(_discard(marker) > run)
        if snapshot is not None and not _matches(
            self.owner.root, snapshot=snapshot
        ):
            return EnvironmentFailed(
                command=SYNC_COMMAND, reason=PreparationFailure.FILES_CHANGED
            )
        lock = self._lock(snapshot)
        match command := self._sync_command(lock):
            case EnvironmentFailed():
                return command
            case _:
                pass
        match catching(OSError, SubprocessError)(self.owner.start)(
            Process(
                arguments=command,
                cwd=self.owner.root,
                environment=uv_environment(self.owner.venv),
                output=ProcessOutput.CAPTURE,
                inherit=Inherit.TOOLCHAIN,
            )
        ):
            case Err():
                return EnvironmentFailed(command=command)
            case _:
                pass
        if snapshot is not None:
            return self._validated(snapshot, lock=lock)
        if inputs is not None:
            raised(inputs >> write(bytes, mode="replace") >> marker > run)
        return None

    def _validated(
        self,
        snapshot: Snapshot,
        *,
        lock: ProjectLock | None,
    ) -> EnvironmentFailed | None:
        if not _matches(self.owner.root, snapshot=snapshot):
            return EnvironmentFailed(
                command=SYNC_COMMAND, reason=PreparationFailure.FILES_CHANGED
            )
        interpreter = snapshot.pins.interpreter
        if interpreter is not None and self.owner.interpreter() != interpreter:
            return EnvironmentFailed(
                command=SYNC_COMMAND,
                reason=PreparationFailure.INTERPRETER_CHANGED,
            )
        if lock is not None and not self._dependencies_match(
            snapshot, lock=lock
        ):
            return EnvironmentFailed(
                command=SYNC_COMMAND,
                reason=PreparationFailure.DEPENDENCIES_CHANGED,
            )
        return None

    def _dependencies_match(
        self,
        snapshot: Snapshot,
        *,
        lock: ProjectLock,
    ) -> bool:
        venv = self.owner.venv
        packages = installed(venv, listing=venv_listing(venv))
        if lock.refused(packages) is not None:
            return False
        expected = FrozenOrderedDict(
            (path, digest.content)
            for path, digest in snapshot.files.items()
            if DEPENDENCIES in path.parts[:1]
        )
        shipped = dependencies(lock.sources, installed=packages)
        return (
            FrozenOrderedDict(
                item
                for dependency in shipped
                for item in mounted_digests(dependency)
            )
            == expected
        )


@final
@stateful
class TrackedTree:
    repository: Repository
    path: Path
    start: Start = start_process
    installation: Installation | None = None

    @property
    def _projection(self) -> _Projection:
        return _Projection(owner=self)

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
        return (
            self.installation.path
            if self.installation is not None
            else self.path / "venv"
        )

    def provenance(self) -> FrozenList[Installed]:
        return installed(
            self.venv,
            listing=venv_listing(self.venv),
            details=PackageDetails.METADATA,
        )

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
                inherit=Inherit.NONE,
            )
        )
        return (
            interpreter_of(printed.value) if isinstance(printed, Ok) else None
        )

    def _ensure_state(self) -> None:
        git_dir = resolved(Path(self.repository.path))
        worktree_state(
            Path(self.repository.workdir),
            git_dir=git_dir,
            path=self.path,
        )

    def synced(self) -> TreeSync | EnvironmentFailed:
        self._ensure_state()
        with waiting(self.path / "tree.lock"):
            return self._projection.synced(None, known=self._projection.known())

    @contextmanager
    def indexing(self) -> Generator[TreeSync | EnvironmentFailed]:
        self._ensure_state()
        with waiting(self.path / "tree.lock"):
            yield self._projection.synced(None, known=FrozenOrderedDict())

    @contextmanager
    def _private(self, inputs: bytes | None) -> Generator[TrackedTree]:
        self._ensure_state()
        with (
            scratch_directory(prefix="run-", inside=self.path) as folder,
            local_installation(self.path, inputs=inputs) as installation,
        ):
            yield replace(self, path=folder, installation=installation)

    @contextmanager
    def run(
        self,
        snapshot: Snapshot,
        /,
        *,
        profile: PytestProfile = TRACKED_PYTEST,
        installation: InstallationScope = InstallationScope.RUN,
    ) -> Generator[TreeRun | Unrunnable]:
        inputs = _installation_inputs(
            snapshot, scope=installation, profile=profile
        )
        with (
            self._private(inputs) as projection,
            as_file(files(PLUGINS)) as plugins,
        ):
            scratch = _scratch(projection.path / "runs")
            ready = projection.prepared(
                snapshot, plugins=plugins, profile=profile, scratch=scratch
            )
            match ready, projection.installation:
                case TreeRun(), Installation() as retained:
                    with retained.used(
                        scratch=Path(scratch.pycache), start=projection.start
                    ):
                        yield ready
                case _:
                    yield ready

    def prepared(
        self,
        snapshot: Snapshot,
        *,
        plugins: Path,
        profile: PytestProfile,
        scratch: Scratch,
    ) -> TreeRun | Unrunnable:
        match ready := self._projection.synced(
            snapshot, known=FrozenOrderedDict()
        ):
            case TreeSync():
                pass
            case EnvironmentFailed() as failed:
                return failed
            case _:
                assert_never(ready)
        venv = self.venv
        found = tree_run(
            PurePosixPath(self.root),
            venv=PurePosixPath(venv),
            scratch=scratch,
            profile=profile,
            plugins=PurePosixPath(plugins)
            if value(glob_paths(venv, HYPOTHESIS) > run)
            else None,
        )
        return _sandbox(found, scratch=scratch, start=self.start)

    def pytest(
        self,
        snapshot: Snapshot,
        arguments: Iterable[str],
        /,
        *,
        profile: PytestProfile,
    ) -> PytestResult | Unrunnable:
        with self.run(snapshot, profile=profile) as found:
            match found:
                case EnvironmentFailed():
                    return found
                case _:
                    pass
            return _executed(found, arguments=arguments, start=self.start)
