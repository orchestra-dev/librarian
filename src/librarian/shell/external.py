from functools import cache
from json import dumps
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from typing import assert_never, final
lazy from collections.abc import Callable, Iterator
lazy from pathlib import PurePosixPath

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.effect import Steps, do
from std.files import FileKind
from std.record import record
from std.result import Err, Ok, catching, raised
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.digests import chunks_digest, content_digest, source_chunks
from librarian.core.process_inputs import ExternalResult, invocation_digest
from librarian.shell.file_reads import (
    FILE_BYTES,
    FILE_LSTAT,
    binary_digest,
    directory_entries,
    file_stamp,
)
from librarian.shell.infrastructure.shared.files import resolved
from librarian.shell.process_inputs import (
    InputTree,
    input_snapshot,
    process_store,
)
from librarian.shell.runtime import run
lazy from librarian.core.digests import Digest
lazy from librarian.core.process_inputs import FileQueries, ProcessEvidence
lazy from librarian.core.verification import LocalBinding, LocalCheck
lazy from librarian.shell.file_reads import DirectoryReads
lazy from librarian.shell.infrastructure.notes.process_inputs import (
    ProcessStore,
)


def _kind(kind: FileKind) -> str:
    match kind:
        case FileKind.DIRECTORY:
            return "directory"
        case FileKind.REGULAR:
            return "file"
        case _:
            raise OSError(kind)


def _listing(entries: OrderedMapping[str, FileKind]) -> Digest:
    names = sorted((name, _kind(kind)) for name, kind in entries.items())
    payload = dumps(names, ensure_ascii=False, separators=(",", ":"))
    return content_digest(payload.encode())


@do
def _listings(queries: FileQueries) -> Steps[bool, OSError]:
    for name, expected in queries.directories.items():
        if expected is None:
            continue
        entries = yield from directory_entries(
            Path(name), omit=FrozenOrderedSet()
        )
        if _listing(entries) != expected:
            return False
    return True


def _mode(path: Path) -> int | None:
    match result := FILE_LSTAT(path):
        case Ok(info):
            return info.st_mode
        case Err(FileNotFoundError()):
            return None
        case _:
            raise result.error


def _answer(
    name: PurePosixPath,
    *,
    queries: FileQueries,
    directory: Callable[[Path], bool],
) -> bool:
    path = Path(name)
    if name in queries.directories:
        return directory(path)
    mode = _mode(path) if directory(path.parent) else None
    if name not in queries.files:
        return mode is None
    if mode is None or not S_ISREG(mode):
        return False
    data = raised(FILE_BYTES(path))
    return content_digest(data) == queries.files.get(name)


@catching(OSError, ValueError, RuntimeError)
def _observed(
    queries: FileQueries,
    *,
    roots: OrderedSet[Path],
) -> bool:
    @cache
    def directory(path: Path) -> bool:
        if path.parent != path and not directory(path.parent):
            return False
        mode = _mode(path)
        if mode is None:
            return False
        if not S_ISDIR(mode):
            raise NotADirectoryError(path)
        return True

    return all(
        ".." not in path.parts
        and any(path.is_relative_to(root) for root in roots)
        and _answer(path, queries=queries, directory=directory)
        for path in queries.paths()
    ) and raised(_listings(queries) > run)


def _tree(source: InputTree) -> bytes:
    found = raised(input_snapshot(source))
    if found is None:
        raise ValueError(source)
    inputs = (
        FrozenList(map(str, found.directories)),
        FrozenList(
            (str(name), file.mode, file.content)
            for name, file in found.files.items()
        ),
    )
    return dumps(inputs).encode()


def _runtime(
    sources: OrderedSequence[Path | InputTree],
    *,
    reads: DirectoryReads | None,
) -> Iterator[bytes]:
    read = reads.binary if reads is not None else binary_digest
    for source in sources:
        match source:
            case InputTree():
                yield from source_chunks(str(source.root), data=_tree(source))
            case Path():
                version = raised(FILE_LSTAT(source))
                if not S_ISREG(version.st_mode) or resolved(source) != source:
                    raise OSError(source)
                digest = read(source, file_stamp(version))
                yield from source_chunks(str(source), data=digest)
                yield from source_chunks(
                    "mode", data=str(version.st_mode).encode()
                )
            case _:
                assert_never(source)


@final
@record
class ExternalCall:
    invocation: Digest
    roots: FrozenOrderedSet[Path]
    required: FrozenOrderedSet[Path]

    def confirmed(self, queries: FileQueries) -> bool:
        return all(
            path in queries.files for path in self.required
        ) and _observed(queries, roots=self.roots) == Ok(True)

    def matches(self, result: ExternalResult) -> bool:
        return (
            result.invocation == self.invocation
            and result.covered()
            and self.confirmed(result.queries)
        )

    def local(
        self,
        root: Path,
        *,
        check: LocalCheck | None,
    ) -> LocalExternal | None:
        store = process_store(root, check=check)
        return (
            LocalExternal(call=self, store=store) if store is not None else None
        )


@final
@record
class LocalExternal:
    call: ExternalCall
    store: ProcessStore

    def prior(self) -> tuple[ExternalResult, LocalBinding] | None:
        match self.store.external():
            case (result, binding) if self.call.matches(result):
                return result, binding
            case _:
                return None

    def record(self, result: ExternalResult) -> LocalBinding | None:
        if not self.call.matches(result):
            return None
        match self.store.save(FrozenList((result,))):
            case Ok(binding):
                return binding
            case _:
                return None


@final
@record
class ExternalAdapter:
    command: FrozenList[str]
    environment: FrozenOrderedDict[str, str]
    policy: str
    sources: FrozenList[Path | InputTree]
    roots: FrozenOrderedSet[Path]
    required: FrozenOrderedSet[Path]

    @catching(OSError, ValueError, RuntimeError)
    def call(
        self,
        process: ProcessEvidence,
        *,
        reads: DirectoryReads | None = None,
    ) -> ExternalCall | None:
        if (
            not self.policy
            or not self.command
            or not process.files
            or not self.sources
        ):
            return None
        if (
            not self.roots
            or not self.required
            or any(
                not path.is_absolute() or ".." in path.parts
                for path in self.roots
            )
        ):
            return None
        inputs = (
            process.fingerprint(),
            invocation_digest(self.command, environment=self.environment),
            self.policy,
            chunks_digest(_runtime(self.sources, reads=reads)),
            FrozenList(map(str, self.roots)),
            FrozenList(map(str, self.required)),
        )
        return ExternalCall(
            invocation=content_digest(dumps(inputs).encode()),
            roots=self.roots,
            required=self.required,
        )
