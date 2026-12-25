from dataclasses import replace
from enum import Enum, auto
from functools import partial
from operator import attrgetter
from pathlib import Path, PurePosixPath
from stat import S_ISDIR, S_ISREG
from typing import Never, assert_never, final
lazy from collections.abc import Iterator

from std import blocking
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    duplicates,
)
from std.effect import Steps, do, effect
from std.record import record
from std.result import Ok, catching
lazy from std.collections import OrderedSequence, OrderedSet
lazy from std.result import Result

from librarian.core.digests import FileDigest, Mode, blob_id, content_digest
from librarian.core.process_inputs import ProcessEvidence, invocation_digest
from librarian.shell.infrastructure.notes.process_inputs import (
    private_processes,
)
from librarian.shell.isolation import Namespace
lazy from librarian.core.verification import LocalCheck
lazy from librarian.shell.infrastructure.notes.process_inputs import (
    ProcessStore,
)


def process_store(
    root: Path,
    *,
    check: LocalCheck | None,
) -> ProcessStore | None:
    if check is None:
        return None
    match private_processes(root, check=check):
        case Ok(store):
            return store
        case _:
            return None


@final
@record
class InputTree:
    root: Path
    files: FrozenOrderedDict[PurePosixPath, str] = FrozenOrderedDict()
    trees: FrozenOrderedSet[PurePosixPath] = FrozenOrderedSet()


class ExecutablePath(Enum):
    HIDDEN = auto()
    DECLARED = auto()


@final
@record
class ProcessInputs:
    directory: PurePosixPath
    program: PurePosixPath
    arguments: FrozenList[str]
    environment: FrozenOrderedDict[str, str]
    readonly: FrozenOrderedDict[PurePosixPath, Path | InputTree]
    executable_path: ExecutablePath = ExecutablePath.HIDDEN

    def layout(self) -> Namespace | None:
        if any(
            parent in self.readonly
            for path in self.readonly
            for parent in path.parents
        ):
            return None
        return Namespace(
            directory=self.directory,
            executable=self.program
            if self.executable_path is ExecutablePath.DECLARED
            else None,
            readonly=FrozenOrderedDict(
                (path, path) for path in sorted(self.readonly)
            ),
        )


@final
@record
class PreparedInputs:
    inputs: ProcessInputs
    evidence: ProcessEvidence
    namespace: Namespace | None

    def command(self) -> FrozenList[str] | None:
        if self.namespace is None:
            return None
        prefix = self.namespace.prefix()
        return (
            FrozenList((*prefix, str(self.inputs.program))) if prefix else None
        )

    def _source(
        self,
        guest: PurePosixPath,
        path: PurePosixPath,
    ) -> InputTree | Path:
        if guest in self.evidence.directories:
            trees = FrozenOrderedSet((PurePosixPath(),))
            return InputTree(root=Path(path), trees=trees)
        return Path(path)

    @do
    def intact(self) -> Steps[bool, Never]:
        if self.namespace is None:
            return False
        mounted = FrozenOrderedDict(
            (guest, self._source(guest, path))
            for guest, path in self.namespace.readonly.items()
        )
        projected = replace(self.inputs, readonly=mounted)
        match (yield from process_inputs(projected).merged()):
            case PreparedInputs(evidence=current):
                return current == self.evidence
            case _:
                return False


@final
@record
class _Entry:
    path: PurePosixPath
    source: Path
    expected: str | None = None


def _inside(path: PurePosixPath) -> bool:
    return not path.anchor and ".." not in path.parts


def _tree(entry: _Entry) -> Iterator[_Entry]:
    yield entry
    for child in entry.source.iterdir():
        found = _Entry(path=entry.path / child.name, source=child)
        if child.info.is_dir(follow_symlinks=False):
            yield from _tree(found)
        else:
            yield found


def _entries(
    destination: PurePosixPath,
    *,
    tree: InputTree,
) -> Iterator[_Entry]:
    for path, expected in tree.files.items():
        yield _Entry(
            path=destination / path, source=tree.root / path, expected=expected
        )
    for nested in tree.trees:
        yield from _tree(
            _Entry(path=destination / nested, source=tree.root / nested)
        )


def _inventory(
    destination: PurePosixPath,
    *,
    source: Path | InputTree,
) -> FrozenList[_Entry] | None:
    match source:
        case Path():
            if (
                not S_ISREG(source.lstat().st_mode)
                or source.resolve(strict=True) != source
            ):
                return None
            return FrozenList((_Entry(path=destination, source=source),))
        case InputTree(root=root, files=files, trees=trees):
            pass
        case _:
            assert_never(source)
    if (
        root.resolve(strict=True) != root
        or not all(map(_inside, (*files, *trees)))
        or PurePosixPath() in files
    ):
        return None
    parents = FrozenOrderedSet((
        PurePosixPath(),
        *(parent for path in (*files, *trees) for parent in path.parents),
    ))
    if any(
        not S_ISDIR((root / path).lstat().st_mode) for path in parents | trees
    ):
        return None
    return FrozenList((
        *(
            _Entry(path=destination / path, source=root / path)
            for path in parents - trees
        ),
        *_entries(destination, tree=source),
    ))


def _copy(entry: _Entry, *, target: Path | None) -> FileDigest | None:
    stat = entry.source.lstat()
    if not S_ISREG(stat.st_mode):
        return None
    data = entry.source.read_bytes()
    if entry.expected is not None and blob_id(data) != entry.expected:
        return None
    mode = Mode.EXECUTABLE if stat.st_mode & 0o111 else Mode.REGULAR
    if target is not None:
        with target.open("xb") as output:
            if output.write(data) != len(data):
                return None
        target.chmod(0o500 if mode is Mode.EXECUTABLE else 0o400)
    return FileDigest(content=content_digest(data), mode=mode)


def _place(path: PurePosixPath, *, folder: Path) -> Path:
    return folder / path.relative_to("/")


def _placed(
    layout: Namespace,
    *,
    directories: OrderedSet[PurePosixPath],
    folder: Path,
) -> Namespace:
    mkdir = Path.mkdir
    mkdir(folder, mode=0o700)
    mounts = FrozenOrderedDict(
        (path, _place(path, folder=folder)) for path in layout.readonly
    )
    for path in mounts.values():
        mkdir(path.parent, parents=True, exist_ok=True)
    for directory in directories:
        mkdir(_place(directory, folder=folder))
    return replace(
        layout,
        readonly=FrozenOrderedDict(
            (name, PurePosixPath(path)) for name, path in mounts.items()
        ),
    )


def _listed(inputs: ProcessInputs) -> FrozenList[_Entry] | None:
    groups = FrozenList(
        _inventory(destination, source=source)
        for destination, source in inputs.readonly.items()
    )
    if None in groups:
        return None
    entries = FrozenList(
        entry for group in groups if group is not None for entry in group
    )
    if duplicates((entry.path for entry in entries), at_most=1):
        return None
    ordered = sorted(entries, key=attrgetter("path"))
    return FrozenList(ordered)


def _material(
    entries: OrderedSequence[_Entry],
    *,
    folders: OrderedSet[PurePosixPath],
    folder: Path | None,
) -> Iterator[tuple[PurePosixPath, FileDigest]]:
    def placed(entry: _Entry) -> FileDigest | None:
        target = (
            _place(entry.path, folder=folder) if folder is not None else None
        )
        return _copy(entry, target=target)

    return (
        (entry.path, file)
        for entry in entries
        if entry.path not in folders
        if (file := placed(entry)) is not None
    )


def _directories(
    entries: OrderedSequence[_Entry],
) -> Iterator[PurePosixPath]:
    return (
        entry.path
        for entry in entries
        if entry.expected is None and S_ISDIR(entry.source.lstat().st_mode)
    )


@catching(OSError, ValueError, RuntimeError)
def _capture(
    inputs: ProcessInputs,
    *,
    folder: Path | None,
) -> PreparedInputs | None:
    layout = inputs.layout()
    if layout is None or (prefix := layout.prefix()) is None:
        return None
    entries = _listed(inputs)
    if entries is None:
        return None
    folders = FrozenOrderedSet(_directories(entries))
    if inputs.directory not in folders or (
        folder is not None and folder.resolve() != folder
    ):
        return None
    namespace = (
        _placed(layout, directories=folders, folder=folder)
        if folder is not None
        else None
    )
    files = FrozenOrderedDict(
        _material(entries, folders=folders, folder=folder)
    )
    program = files.get(inputs.program)
    if (
        len(files) + len(folders) != len(entries)
        or program is None
        or program.mode is not Mode.EXECUTABLE
    ):
        return None
    evidence = ProcessEvidence(
        invocation=invocation_digest(
            FrozenList((*prefix, str(inputs.program), *inputs.arguments)),
            environment=inputs.environment,
        ),
        directories=folders,
        files=files,
    )
    return PreparedInputs(inputs=inputs, evidence=evidence, namespace=namespace)


@effect
async def process_inputs(
    inputs: ProcessInputs,
    *,
    folder: Path | None = None,
) -> Result[PreparedInputs | None, OSError | ValueError | RuntimeError]:
    return await blocking.call(partial(_capture, inputs, folder=folder))
