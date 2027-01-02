from contextlib import contextmanager
from enum import Enum
from functools import cache, partial
from importlib.resources import as_file, files
from os import fspath
from pathlib import Path, PurePosixPath
from shlex import split
from shutil import copyfile
from stat import S_ISDIR, S_ISLNK, S_ISREG, S_IXUSR
from subprocess import CalledProcessError, SubprocessError
from typing import Final, Never, assert_never, final
lazy from collections.abc import Callable, Generator, Iterable, Iterator
lazy from os import stat_result

from pygit2 import IndexEntry, Repository
from std import blocking, effect
from std.codec import Json, Tags, decode, encode
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSet,
)
from std.effect import do, settled
from std.files import File, read, unlinked
from std.record import amend, record, stateful, to
from std.result import Err, Ok, Result, catching, raised, value
from std.schema import Malformed
lazy from std.collections import OrderedSequence
lazy from std.effect import Effect, Steps

from librarian.core.dependencies import Local, dependencies
from librarian.core.digests import Mode
from librarian.core.hermetic import (
    PYTEST,
    TRACKED_PROCESS,
    EnvironmentFailed,
    InstallationScope,
    Isolation,
    PreparationFailure,
    ProcessProfile,
    PytestResult,
    Scratch,
    TreeRun,
    TreeSync,
    Unrunnable,
    process_limitation,
    tree_run,
)
from librarian.core.indexers import (
    ENVIRONMENT_INPUTS,
    PYPROJECT,
    UV_LOCK,
    UV_SYNC,
)
from librarian.core.keys import INTERPRETER_PROBE, interpreter_of
from librarian.core.resync import IndexPolicy
from librarian.core.tree import DEPENDENCIES, InvalidPath, parse_paths
from librarian.shell.environment import ProjectLock
from librarian.shell.file_reads import (
    FILE_LSTAT,
    file_stamp,
    glob_paths,
    observed_below,
    stat_all,
    tree_modes,
)
from librarian.shell.index_progress import check_request, waiting_for_worktree
from librarian.shell.infrastructure.shared.files import (
    STATE_DIR,
    Removal,
    Waiting,
    directories_below,
    exclusively,
    in_turn,
    read_optional,
    remove_tree,
    removed_tree,
    resolved,
    scratch_directory,
    tree_state,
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
    InstallationError,
    Inventory,
    PackageDetails,
    uv_environment,
)
from librarian.shell.isolation import Namespace, SystemFiles
from librarian.shell.manifests import LOCKFILE, read_lock
from librarian.shell.runtime import run
from librarian.shell.tracked_files import (
    digests_of,
    mounted_digests,
    tracked_digests,
)
lazy from librarian.core.dependencies import Installed
lazy from librarian.core.keys import Interpreter, Snapshot

TREE: Final = "tree"
type Unplaced = OSError | Malformed
NOTHING_PLACED: Final = FrozenOrderedDict[str, str]()
GITLINK: Final = 0o160000
EXECUTABLE: Final = 0o755
REGULAR: Final = 0o644
PLUGINS: Final = "librarian.shell.plugins"
HYPOTHESIS: Final = "lib/python*/site-packages/hypothesis-*.dist-info"
SYNC_COMMAND: Final = FrozenList.of(split(UV_SYNC))
SYSTEM_MOUNTS: Final = ("/usr", "/bin", "/lib", "/lib64", "/etc/ld.so.cache")


@final
@record
class Placed:
    path: PurePosixPath
    stamp: str


type Manifest = FrozenList[Placed]
MANIFEST: Final = Json(Manifest, tags=Tags.OMITTED)


def _environment_inputs(placed: OrderedMapping[str, str]) -> bytes | None:
    if UV_LOCK not in placed or PYPROJECT not in placed:
        return None
    inputs = (
        Placed(path=PurePosixPath(name), stamp=stamp)
        for name, stamp in sorted(placed.items())
        if PurePosixPath(name).name in ENVIRONMENT_INPUTS
    )
    manifest = FrozenList.of(inputs)
    return raised(MANIFEST.render(manifest)).encode()


def _installation_inputs(
    snapshot: Snapshot,
    *,
    scope: InstallationScope,
    profile: ProcessProfile,
) -> bytes | None:
    if (
        scope is not InstallationScope.CHECKOUT
        or profile.isolation is not Isolation.TRACKED_TREE
        or not snapshot.lock
        or snapshot.pins.interpreter is None
    ):
        return None
    environment = FrozenOrderedDict.of_pairs(
        (str(path), digest)
        for path, digest in snapshot.project_files.items()
        if path.name in ENVIRONMENT_INPUTS
    )
    if any(digest.mode is Mode.SYMLINK for digest in environment.values()):
        return None
    config = _environment_inputs(
        FrozenOrderedDict.of_pairs(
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
    return FrozenOrderedSet.of(
        fspath(entry.path)
        for entry in entries
        if isinstance(entry, IndexEntry) and entry.mode != GITLINK
    )


def _tracked(repository: Repository) -> OrderedSet[str]:
    index = repository.index
    index.read(force=False)
    return _files(index)


@final
@stateful
class _Staging:
    path: Path
    copy: Callable[[Path], Path]
    permissions: Callable[[int], None]
    publish: Callable[[Path], Path]
    remove: Callable[[Path], None]
    directory: Callable[[Path], None]

    @catching(FileNotFoundError)
    def _write(self, source: Path, *, mode: int) -> None:
        _ = self.copy(source)
        if not S_ISLNK(mode):
            self.permissions(EXECUTABLE if mode & S_IXUSR else REGULAR)

    def place(
        self,
        name: str,
        *,
        workdir: Path,
        root: Path,
        found: stat_result,
    ) -> str | None:
        target = root / name
        self.remove(self.path)
        match self._write(workdir / name, mode=found.st_mode):
            case Err():
                self.remove(target)
                return None
            case _:
                pass
        relative = target.relative_to(root)
        for parent in reversed(relative.parents[:-1]):
            self.directory(root / parent)
        _ = self.publish(target)
        return file_stamp(found)


@effect.effect
async def _discard(path: Path) -> Ok[None]:
    match await (path >> unlinked):
        case Err(error) if not isinstance(error, FileNotFoundError):
            raise error
        case _:
            pass
    return Ok(None)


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


@do
def _scratched(folder: Path) -> Steps[Scratch, Never]:
    _ = yield from directories_below(folder.parent, folder)
    scratch = Scratch.within(PurePosixPath(folder))
    for path in scratch.folders():
        each = Path(path)
        _ = yield from directories_below(each.parent, each)
    return scratch


def _scratch(folder: Path) -> Scratch:
    return value(_scratched(folder) > run)


@effect.effect
async def _projected(root: Path) -> Result[OrderedSequence[str], Never]:
    walk = root.walk

    def listing() -> OrderedSequence[str]:
        return FrozenList.of(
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


def _clean_projection(
    root: Path,
    *,
    known: OrderedMapping[str, str],
    current: OrderedMapping[str, stat_result],
) -> bool:
    match FILE_LSTAT(root):
        case Ok(found) if S_ISDIR(found.st_mode):
            pass
        case _:
            return False
    parents = FrozenOrderedSet.of(
        str(folder)
        for name in known
        for folder in PurePosixPath(name).parents[:-1]
    )
    output = root / "target"
    if output.name not in parents and output.name not in known:
        match FILE_LSTAT(output):
            case Ok(found) if S_ISDIR(found.st_mode):
                if any(
                    name == output.name or name.startswith(f"{output.name}/")
                    for name in current
                ):
                    return False
                remove_tree(output, mode=Removal.REQUIRED)
            case Err(FileNotFoundError()):
                pass
            case _:
                return False
    match tree_modes(root) > run:
        case Ok(listed):
            return (
                len(listed) == len(parents) + len(known)
                and all(S_ISDIR(listed.get(name, 0)) for name in parents)
                and all(
                    (mode := listed.get(name)) is not None and not S_ISDIR(mode)
                    for name in known
                )
            )
        case _:
            return False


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


def _runtime_mounts(
    found: TreeRun,
    *,
    python: Path,
) -> Iterator[tuple[PurePosixPath, PurePosixPath]]:
    plugin = found.environment.get("PYTHONPATH")
    paths = FrozenOrderedSet(
        *stat_all(Path("/"), SYSTEM_MOUNTS),
        str(found.root),
        str(python.parent.parent),
        *_python_homes(python),
        *((plugin,) if plugin is not None else ()),
    )
    yield from (
        (path, path)
        for path in map(PurePosixPath, paths)
        if path != PurePosixPath("/")
    )


def _sandbox(found: TreeRun, *, scratch: Scratch, start: Start) -> TreeRun:
    if found.requested.isolation is not Isolation.NAMESPACES:
        return found
    python, *_ = found.command
    mounts = _runtime_mounts(found, python=Path(python))
    prefix = Namespace(
        directory=found.root,
        readonly=FrozenOrderedDict.of_pairs(mounts),
        scratch=scratch,
        system=SystemFiles.PROCESS,
    ).prefix()
    if prefix is None:
        return found
    match catching(OSError, SubprocessError)(start)(
        Process(
            arguments=FrozenList(*prefix, python, "-I", "-S", "-c", "pass"),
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
    return amend(
        found,
        to(
            TreeRun,
            command=FrozenList(*prefix, *found.command),
            isolation=Isolation.NAMESPACES,
            limitation=process_limitation(
                found.requested, isolation=Isolation.NAMESPACES
            ),
        ),
    )


def _executed(
    found: TreeRun,
    *,
    arguments: Iterable[str],
    start: Start,
) -> PytestResult | EnvironmentFailed:
    process = Process(
        arguments=FrozenList(*found.command, *arguments),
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


class ProjectionMode(Enum):
    REBUILD = "rebuild"
    VERIFY = "verify"
    UPDATE = "update"


def tree_under(repository: Repository, *, git_dir: Path) -> TrackedTree:
    return TrackedTree(repository=repository, path=git_dir / STATE_DIR / TREE)


@final
@stateful
class _Projection:
    owner: TrackedTree

    @property
    def _manifest(self) -> Path:
        return self.owner.path / "tree.json"

    @do
    def _known(self) -> Steps[OrderedMapping[str, str], Never]:
        placed = yield from (
            (self._manifest >> read >> decode(MANIFEST)) | Ok(None)
        )
        if placed is None:
            return NOTHING_PLACED
        match parse_paths(str(each.path) for each in placed):
            case InvalidPath():
                return NOTHING_PLACED
            case _:
                return FrozenOrderedDict.of_pairs(
                    (str(each.path), each.stamp) for each in placed
                )

    @do
    def _verified(
        self,
        current: OrderedMapping[str, stat_result],
    ) -> Steps[OrderedMapping[str, str], Never]:
        known = yield from self._known()
        if not known or not _clean_projection(
            self.owner.root, known=known, current=current
        ):
            return FrozenOrderedDict()
        paths = parse_paths(
            name
            for name, found in current.items()
            if known.get(name) == file_stamp(found)
        )
        match paths:
            case InvalidPath():
                return FrozenOrderedDict()
            case _:
                pass
        projected = yield from digests_of(self.owner.root, paths)
        workdir = Path(self.owner.repository.workdir)
        tracked = yield from digests_of(workdir, paths)
        if len(projected) != len(paths) or projected != tracked:
            return FrozenOrderedDict()
        return known

    def _recording(
        self,
        placed: OrderedMapping[str, str],
    ) -> Effect[str, Unplaced]:
        entries = FrozenList.of(
            Placed(path=PurePosixPath(path), stamp=stamp)
            for path, stamp in placed.items()
        )
        return Ok(entries) >> encode(MANIFEST) >> File(self._manifest)

    @effect.effect
    async def _copied(
        self,
        files: OrderedMapping[str, stat_result],
    ) -> Result[OrderedMapping[str, str], Never]:
        if not files:
            return Ok(FrozenOrderedDict())
        path = self.owner.path / "staging"
        staging = _Staging(
            path=path,
            copy=partial(copyfile, dst=path, follow_symlinks=False),
            permissions=partial(path.chmod, follow_symlinks=False),
            publish=path.replace,
            remove=partial(Path.unlink, missing_ok=True),
            directory=cache(partial(Path.mkdir, exist_ok=True)),
        )
        place = partial(
            staging.place,
            workdir=Path(self.owner.repository.workdir),
            root=self.owner.root,
        )

        def copy_batch() -> OrderedMapping[str, str]:
            return FrozenOrderedDict.of_pairs(
                (name, stamp)
                for name, found in files.items()
                if (stamp := place(name, found=found)) is not None
            )

        return await blocking.call(copy_batch)

    def _previous(
        self,
        current: OrderedMapping[str, stat_result],
        *,
        mode: ProjectionMode,
    ) -> Effect[OrderedMapping[str, str]]:
        match mode:
            case ProjectionMode.REBUILD:
                return settled(Ok(NOTHING_PLACED))
            case ProjectionMode.VERIFY:
                return self._verified(current)
            case ProjectionMode.UPDATE:
                return self._known()
            case _:
                assert_never(mode)

    def _reset(self) -> Effect[None, OSError]:
        match found_root := FILE_LSTAT(self.owner.root):
            case Ok(found) if not S_ISDIR(found.st_mode):
                return _discard(self.owner.root)
            case Ok():
                return removed_tree(self.owner.root, mode=Removal.REQUIRED)
            case Err(FileNotFoundError()):
                return settled(Ok(None))
            case Err(error):
                return settled(Err(error))
            case _:
                assert_never(found_root)

    @do
    def _placed(
        self,
        snapshot: Snapshot | None,
        *,
        mode: ProjectionMode,
    ) -> Steps[tuple[OrderedMapping[str, str], TreeSync], Unplaced]:
        root = self.owner.root
        stats = yield from observed_below(
            Path(self.owner.repository.workdir),
            _tracked(self.owner.repository),
            read=FILE_LSTAT,
        )
        current = FrozenOrderedDict.of_pairs(
            (path, found) for path, found in stats.items() if _copyable(found)
        )
        known = yield from self._previous(current, mode=mode)
        if not known:
            _ = yield from self._reset()
        _ = yield from directories_below(root.parent, root)
        gone = FrozenList.of(path for path in known if path not in current)
        if gone:
            _ = yield from _removed(root, path_names=gone)
        kept = FrozenOrderedDict.of_pairs(
            (path, stamp)
            for path, found in current.items()
            if (stamp := file_stamp(found)) == known.get(path)
        )
        pending = FrozenOrderedDict.of_pairs(
            (path, found) for path, found in current.items() if path not in kept
        )
        changed = yield from self._copied(pending)
        placed = kept | changed
        if snapshot is None and (gone or pending or not known):
            _ = yield from self._recording(placed)
        return placed, TreeSync(
            root=root, copied=len(changed), removed=len(gone)
        )

    def synced(
        self,
        snapshot: Snapshot | None,
        *,
        mode: ProjectionMode,
    ) -> TreeSync | EnvironmentFailed:
        placed, done = raised(self._placed(snapshot, mode=mode) > run)
        if failed := self._prepare(
            _environment_inputs(placed), snapshot=snapshot
        ):
            return failed
        return done

    @do
    def prepared(
        self,
        mode: ProjectionMode,
    ) -> Steps[TreeSync | EnvironmentFailed, Unplaced]:
        placed, done = yield from self._placed(None, mode=mode)
        preparing = partial(
            self._prepare, _environment_inputs(placed), snapshot=None
        )
        failed = yield from blocking.call(preparing)
        return failed or done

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
        return FrozenList(
            *SYNC_COMMAND,
            *(
                f"--reinstall-package={package.name}"
                for package in lock.sources
                if isinstance(package.source, Local)
            ),
        )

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
            _ = raised(inputs >> File(marker) > run)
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
        scanning = Inventory.at(venv, details=PackageDetails.CONTENTS)
        match found := scanning > run:
            case Err():
                return False
            case _:
                packages = found.value.packages
        if lock.refused(packages) is not None:
            return False
        expected = FrozenOrderedDict.of_pairs(
            (path, digest.content)
            for path, digest in snapshot.files.items()
            if DEPENDENCIES in path.parts[:1]
        )
        shipped = dependencies(lock.sources, installed=packages)
        return (
            FrozenOrderedDict.of_pairs(
                item
                for dependency in shipped
                for item in mounted_digests(dependency)
            )
            == expected
        )


def _packages(inventory: Inventory) -> OrderedSequence[Installed]:
    return inventory.packages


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
        git_dir = resolved(Path(repository.path))
        return tree_under(repository, git_dir=git_dir)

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

    def provenance(
        self,
    ) -> Effect[OrderedSequence[Installed], InstallationError]:
        scanning = Inventory.at(self.venv, details=PackageDetails.METADATA)
        return scanning >> _packages

    def interpreter(self) -> Interpreter | None:
        python = self.venv / "bin" / "python"
        if not python.exists():
            return None
        printed = catching(OSError, SubprocessError)(self.start)(
            Process(
                arguments=FrozenList(
                    str(python), "-I", "-S", "-c", INTERPRETER_PROBE
                ),
                cwd=self.path,
                environment=FrozenOrderedDict(),
                output=ProcessOutput.CAPTURE,
                inherit=Inherit.NONE,
            )
        )
        return (
            interpreter_of(printed.value) if isinstance(printed, Ok) else None
        )

    def _state(self) -> Effect[None, OSError]:
        return tree_state(
            Path(self.repository.workdir),
            repository=Path(self.repository.path),
            path=self.path,
        )

    @do
    def syncing(self) -> Steps[TreeSync | EnvironmentFailed, Unplaced]:
        _ = yield from self._state()
        done = yield from exclusively(
            self.path / "tree.lock",
            self._projection.prepared(ProjectionMode.UPDATE),
        )
        return done

    def synced(self) -> TreeSync | EnvironmentFailed:
        return raised(self.syncing() > run)

    def preparing(
        self,
        policy: IndexPolicy,
    ) -> Effect[TreeSync | EnvironmentFailed, Unplaced]:
        mode = (
            ProjectionMode.VERIFY
            if policy in {IndexPolicy.LOCAL, IndexPolicy.CLAIM}
            else ProjectionMode.REBUILD
        )
        return self._projection.prepared(mode)

    @do
    def admitted[T, E](
        self,
        work: Effect[T, E],
        *,
        policy: IndexPolicy,
    ) -> Steps[T, E | OSError]:
        yield from self._state()
        lock = self.path / "tree.lock"
        if policy is IndexPolicy.CLAIM:
            notices = Waiting(blocked=waiting_for_worktree, check=check_request)
            done = yield from in_turn(lock, work, notices=notices)
        else:
            done = yield from exclusively(lock, work)
        return done

    @contextmanager
    def _private(self, inputs: bytes | None) -> Generator[TrackedTree]:
        raised(self._state() > run)
        with (
            scratch_directory(prefix="run-", inside=self.path) as folder,
            local_installation(self.path, inputs=inputs) as installation,
        ):
            yield amend(
                self, to(TrackedTree, path=folder, installation=installation)
            )

    @contextmanager
    def run(
        self,
        snapshot: Snapshot,
        /,
        *,
        profile: ProcessProfile = TRACKED_PROCESS,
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
        profile: ProcessProfile,
        scratch: Scratch,
    ) -> TreeRun | Unrunnable:
        match ready := self._projection.synced(
            snapshot, mode=ProjectionMode.REBUILD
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
        profile: ProcessProfile,
    ) -> PytestResult | Unrunnable:
        with self.run(snapshot, profile=profile) as found:
            match found:
                case EnvironmentFailed():
                    return found
                case _:
                    pass
            return _executed(found, arguments=arguments, start=self.start)
