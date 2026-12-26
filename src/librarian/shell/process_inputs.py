from dataclasses import replace
from enum import Enum, auto
from functools import partial
from hashlib import file_digest
from io import DEFAULT_BUFFER_SIZE
from operator import attrgetter
from pathlib import Path, PurePosixPath
from stat import S_ISDIR, S_ISREG
from typing import Never, assert_never, final
lazy from collections.abc import Callable, Iterator
lazy from io import BufferedWriter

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
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet
lazy from std.result import Result

from librarian.core.digests import (
    Digest,
    FileDigest,
    Mode,
    blob_id,
    chunks_digest,
)
from librarian.core.process_inputs import ProcessEvidence, invocation_digest
from librarian.shell.file_reads import file_stamp
from librarian.shell.infrastructure.notes.process_inputs import (
    private_processes,
)
from librarian.shell.isolation import Namespace
lazy from librarian.core.process_inputs import Evaluated
lazy from librarian.core.verification import LocalCheck
lazy from librarian.shell.infrastructure.notes.process_inputs import (
    ProcessStore,
)

type BinaryRead = Callable[[Path, str], bytes]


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


def prior_evaluations(
    root: Path,
    *,
    check: LocalCheck,
) -> OrderedSequence[Evaluated]:
    store = process_store(root, check=check)
    return store.evaluations() if store is not None else FrozenList()


@final
@record
class InputTree:
    root: Path
    files: FrozenOrderedDict[PurePosixPath, str] = FrozenOrderedDict()
    trees: FrozenOrderedSet[PurePosixPath] = FrozenOrderedSet()
    omit_directories: FrozenOrderedSet[str] = FrozenOrderedSet()

    @catching(OSError, ValueError, RuntimeError)
    def contents(self) -> OrderedMapping[PurePosixPath, bytes] | None:
        entries = _inventory(PurePosixPath(), source=self)
        if entries is None or duplicates(
            (entry.path for entry in entries), at_most=1
        ):
            return None
        directories = FrozenOrderedSet(_directories(entries))
        files = FrozenOrderedDict(
            (entry.path, data)
            for entry in sorted(entries, key=attrgetter("path"))
            if entry.path not in directories
            and (data := _regular(entry)) is not None
        )
        return files if len(files) + len(directories) == len(entries) else None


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

    def projected(self) -> ProcessInputs | None:
        if self.namespace is None:
            return None
        mounted = FrozenOrderedDict(
            (guest, self._source(guest, path))
            for guest, path in self.namespace.readonly.items()
        )
        return replace(self.inputs, readonly=mounted)

    @do
    def intact(self) -> Steps[bool, Never]:
        single = ProcessGroup(members=FrozenOrderedDict((("one", self),)))
        valid = yield from single.intact()
        return valid


@final
@record
class ProcessGroup:
    members: FrozenOrderedDict[str, PreparedInputs]

    def evidence(self) -> Iterator[ProcessEvidence]:
        return (item.evidence for item in self.members.values())

    @do
    def intact(self) -> Steps[bool, Never]:
        projected = FrozenOrderedDict(
            (name, inputs)
            for name, item in self.members.items()
            if (inputs := item.projected()) is not None
        )
        if len(projected) != len(self.members):
            return False
        match (yield from process_group(projected).merged()):
            case ProcessGroup() as checked:
                return FrozenList(checked.evidence()) == FrozenList(
                    self.evidence()
                )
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


def _tree(entry: _Entry, *, omitted: OrderedSet[str]) -> Iterator[_Entry]:
    yield entry
    for child in entry.source.iterdir():
        found = _Entry(path=entry.path / child.name, source=child)
        if not child.info.is_dir(follow_symlinks=False):
            yield found
        elif child.name not in omitted:
            yield from _tree(found, omitted=omitted)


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
            _Entry(path=destination / nested, source=tree.root / nested),
            omitted=tree.omit_directories,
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


def _hashed(
    entry: _Entry,
    *,
    mode: Mode,
    binary: BinaryRead | None,
    stamp: str,
) -> FileDigest:
    if binary is None:
        with entry.source.open("rb") as source:
            digest = file_digest(source, "sha256").hexdigest()
    else:
        digest = binary(entry.source, stamp).decode("ascii")
    return FileDigest(content=Digest(digest), mode=mode)


def _regular(entry: _Entry) -> bytes | None:
    if not S_ISREG(entry.source.lstat().st_mode):
        return None
    return _bytes(entry)


def _bytes(entry: _Entry) -> bytes | None:
    data = entry.source.read_bytes()
    if entry.expected is not None and blob_id(data) != entry.expected:
        return None
    return data


def _stream(entry: _Entry) -> Iterator[bytes]:
    with entry.source.open("rb") as source:
        yield from iter(partial(source.read, DEFAULT_BUFFER_SIZE), b"")


def _blocks(entry: _Entry) -> Iterator[bytes] | None:
    if entry.expected is None:
        return _stream(entry)
    data = _bytes(entry)
    return iter((data,)) if data is not None else None


def _written(
    blocks: Iterator[bytes],
    *,
    output: BufferedWriter,
) -> Iterator[bytes]:
    for block in blocks:
        if output.write(block) != len(block):
            raise OSError(output.name)
        yield block


def _copy(
    entry: _Entry,
    *,
    target: Path | None,
    binary: BinaryRead | None,
) -> FileDigest | None:
    stat = entry.source.lstat()
    if not S_ISREG(stat.st_mode):
        return None
    mode = Mode.EXECUTABLE if stat.st_mode & 0o111 else Mode.REGULAR
    if target is None and entry.expected is None:
        return _hashed(entry, mode=mode, binary=binary, stamp=file_stamp(stat))
    blocks = _blocks(entry)
    if blocks is None:
        return None
    if target is None:
        return FileDigest(content=chunks_digest(blocks), mode=mode)
    with target.open("xb") as output:
        digest = chunks_digest(_written(blocks, output=output))
    target.chmod(0o500 if mode is Mode.EXECUTABLE else 0o400)
    return FileDigest(content=digest, mode=mode)


def _place(path: PurePosixPath, *, folder: Path) -> Path:
    return folder / path.relative_to("/")


def _material(
    entries: OrderedSequence[_Entry],
    *,
    folders: OrderedSet[PurePosixPath],
    folder: Path | None,
    binary: BinaryRead | None,
) -> Iterator[tuple[PurePosixPath, FileDigest]]:
    def placed(entry: _Entry) -> FileDigest | None:
        target = (
            _place(entry.path, folder=folder) if folder is not None else None
        )
        return _copy(entry, target=target, binary=binary)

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


@final
@record
class InputSnapshot:
    source: PurePosixPath
    directories: FrozenOrderedSet[PurePosixPath]
    files: FrozenOrderedDict[PurePosixPath, FileDigest]


type _Declaration = tuple[PurePosixPath, Path | InputTree]


def _mounted(
    declaration: _Declaration,
    *,
    folder: Path | None,
    binary: BinaryRead | None,
) -> InputSnapshot | None:
    destination, source = declaration
    listed = _inventory(destination, source=source)
    if listed is None or duplicates(
        (entry.path for entry in listed), at_most=1
    ):
        return None
    ordered = sorted(listed, key=attrgetter("path"))
    entries = FrozenList(ordered)
    folders = FrozenOrderedSet(_directories(entries))
    if folder is not None:
        mkdir = Path.mkdir
        placed = _place(destination, folder=folder)
        mkdir(placed.parent, parents=True)
        for directory in folders:
            mkdir(_place(directory, folder=folder))
        host = PurePosixPath(placed)
    else:
        host = destination
    files = FrozenOrderedDict(
        _material(entries, folders=folders, folder=folder, binary=binary)
    )
    if len(files) + len(folders) != len(entries):
        return None
    return InputSnapshot(source=host, directories=folders, files=files)


@catching(OSError, ValueError, RuntimeError)
def input_snapshot(source: Path | InputTree) -> InputSnapshot | None:
    name = (
        PurePosixPath(source.name)
        if isinstance(source, Path)
        else PurePosixPath()
    )
    return _mounted((name, source), folder=None, binary=None)


def _prepared(
    inputs: ProcessInputs,
    *,
    mounts: OrderedMapping[_Declaration, InputSnapshot],
    folder: Path | None,
) -> PreparedInputs | None:
    layout = inputs.layout()
    if layout is None or (prefix := layout.prefix()) is None:
        return None
    visible = FrozenOrderedDict(
        (guest, mount)
        for guest, source in sorted(inputs.readonly.items())
        if (mount := mounts.get((guest, source))) is not None
    )
    if len(visible) != len(inputs.readonly):
        return None
    folders = FrozenOrderedSet(
        path for mount in visible.values() for path in mount.directories
    )
    files = FrozenOrderedDict(
        entry for mount in visible.values() for entry in mount.files.items()
    )
    program = files.get(inputs.program)
    if (
        inputs.directory not in folders
        or program is None
        or program.mode is not Mode.EXECUTABLE
    ):
        return None
    readonly = FrozenOrderedDict(
        (guest, mount.source) for guest, mount in visible.items()
    )
    namespace = (
        replace(layout, readonly=readonly) if folder is not None else None
    )
    evidence = ProcessEvidence(
        invocation=invocation_digest(
            FrozenList((*prefix, str(inputs.program), *inputs.arguments)),
            environment=inputs.environment,
        ),
        directories=folders,
        files=files,
    )
    return PreparedInputs(inputs=inputs, evidence=evidence, namespace=namespace)


def _valid(inputs: ProcessInputs, *, folder: Path | None) -> bool:
    layout = inputs.layout()
    if layout is None or layout.prefix() is None:
        return False
    return folder is None or not any(
        folder.is_relative_to(source.root / tree)
        for source in inputs.readonly.values()
        if isinstance(source, InputTree)
        for tree in source.trees
    )


@catching(OSError, ValueError, RuntimeError)
def _capture(
    inputs: OrderedMapping[str, ProcessInputs],
    *,
    folder: Path | None,
    binary: BinaryRead | None,
) -> ProcessGroup | None:
    valid = (_valid(command, folder=folder) for command in inputs.values())
    if not inputs or not all(valid):
        return None
    if folder is not None:
        if folder.resolve() != folder:
            return None
        mkdir = folder.mkdir
        mkdir(mode=0o700)
    declarations = FrozenOrderedSet(
        item for process in inputs.values() for item in process.readonly.items()
    )
    mounts = FrozenOrderedDict(
        (item, mount)
        for slot, item in enumerate(declarations)
        if (
            mount := _mounted(
                item,
                folder=folder / str(slot) if folder is not None else None,
                binary=binary,
            )
        )
        is not None
    )
    if len(mounts) != len(declarations):
        return None
    members = FrozenOrderedDict(
        (name, prepared)
        for name, process in inputs.items()
        if (prepared := _prepared(process, mounts=mounts, folder=folder))
        is not None
    )
    return (
        ProcessGroup(members=members) if len(members) == len(inputs) else None
    )


@effect
async def process_group(
    inputs: OrderedMapping[str, ProcessInputs],
    *,
    folder: Path | None = None,
    binary: BinaryRead | None = None,
) -> Result[ProcessGroup | None, OSError | ValueError | RuntimeError]:
    return await blocking.call(
        partial(_capture, inputs, folder=folder, binary=binary)
    )


@do
def process_inputs(
    inputs: ProcessInputs,
    *,
    folder: Path | None = None,
    binary: BinaryRead | None = None,
) -> Steps[PreparedInputs | None, OSError | ValueError | RuntimeError]:
    selection = FrozenOrderedDict[str, ProcessInputs]((("one", inputs),))
    group = yield from process_group(selection, folder=folder, binary=binary)
    if group is None:
        return None
    (single,) = group.members.values()
    return single
