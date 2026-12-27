from dataclasses import replace
from functools import cache
from json import dumps
from pathlib import Path, PurePosixPath
from stat import S_ISDIR, S_ISREG
from typing import assert_never, final
lazy from collections.abc import Callable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.effect import Steps, do
from std.files import FileKind
from std.record import record
from std.result import Err, Ok, catching, raised
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.digests import chunks_digest, content_digest, source_chunks
from librarian.core.process_inputs import (
    ExternalResult,
    Recheck,
    invocation_digest,
)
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


def _controlled(name: PurePosixPath, *, roots: OrderedSet[Path]) -> Path:
    if ".." in name.parts or not any(
        name.is_relative_to(root) for root in roots
    ):
        raise ValueError(name)
    return Path(name)


def _answer(
    name: PurePosixPath,
    *,
    queries: FileQueries,
    directory: Callable[[Path], bool],
    roots: OrderedSet[Path],
) -> Digest | None:
    path = _controlled(name, roots=roots)
    if name in queries.directories:
        if not directory(path):
            raise NotADirectoryError(path)
        return None
    mode = _mode(path) if directory(path.parent) else None
    if name not in queries.files:
        if mode is not None:
            raise FileExistsError(path)
        return None
    if mode is None or not S_ISREG(mode):
        raise OSError(path)
    data = raised(FILE_BYTES(path))
    digest = content_digest(data)
    return digest if digest != queries.files.get(name) else None


@catching(OSError, ValueError, RuntimeError)
def _observed(
    queries: FileQueries,
    *,
    roots: OrderedSet[Path],
) -> FrozenOrderedDict[PurePosixPath, Digest]:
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

    def changed() -> Iterator[tuple[PurePosixPath, Digest]]:
        for name in queries.paths():
            digest = _answer(
                name, queries=queries, directory=directory, roots=roots
            )
            if digest is not None:
                yield name, digest

    changes = FrozenOrderedDict(changed())
    if not raised(_listings(queries) > run):
        raise ValueError(queries.directories)
    return changes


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


def runtime_file(
    source: Path,
    *,
    reads: DirectoryReads | None,
) -> Iterator[bytes]:
    version = raised(FILE_LSTAT(source))
    if not S_ISREG(version.st_mode) or resolved(source) != source:
        raise OSError(source)
    read = reads.binary if reads is not None else binary_digest
    digest = read(source, file_stamp(version))
    yield from source_chunks(str(source), data=digest)
    yield from source_chunks("mode", data=str(version.st_mode).encode())


def _runtime(
    sources: OrderedSequence[Path | InputTree],
    *,
    reads: DirectoryReads | None,
) -> Iterator[bytes]:
    for source in sources:
        match source:
            case InputTree():
                yield from source_chunks(str(source.root), data=_tree(source))
            case Path():
                yield from runtime_file(source, reads=reads)
            case _:
                assert_never(source)


@final
@record
class ExternalCall:
    invocation: Digest
    roots: FrozenOrderedSet[Path]
    required: FrozenOrderedSet[Path]
    subjects: FrozenOrderedSet[PurePosixPath]

    def confirmed(self, queries: FileQueries) -> bool:
        if any(path not in queries.files for path in self.required):
            return False
        match _observed(queries, roots=self.roots):
            case Ok(changes):
                return not changes
            case _:
                return False

    def _compatible(self, result: ExternalResult) -> bool:
        return (
            result.invocation == self.invocation
            and result.covered()
            and (
                result.analysis is None
                or FrozenOrderedSet(result.analysis.imports) == self.subjects
            )
        )

    def matches(self, result: ExternalResult) -> bool:
        return self._compatible(result) and self.confirmed(result.queries)

    def plan(
        self,
        result: ExternalResult,
        *,
        binding: LocalBinding,
    ) -> tuple[ExternalResult, LocalBinding] | Recheck | None:
        if not self._compatible(result) or any(
            path not in result.queries.files for path in self.required
        ):
            return None
        match _observed(result.queries, roots=self.roots):
            case Ok(changes):
                pass
            case _:
                return None
        if not changes:
            return result, binding
        return self._recheck(result, changes=changes, binding=binding)

    def _recheck(
        self,
        result: ExternalResult,
        *,
        changes: OrderedMapping[PurePosixPath, Digest],
        binding: LocalBinding,
    ) -> Recheck | None:
        changed = FrozenOrderedSet(changes)
        analysis = result.analysis
        if not changed or analysis is None or changed - self.subjects:
            return None
        affected = analysis.affected(changed)
        selected = FrozenList(
            path for path in self.subjects if path in affected
        )
        limited = analysis.limited(changed, selected=selected)
        if affected == self.subjects and limited is None:
            return None
        return Recheck(
            invocation=self.invocation,
            baseline=binding,
            selected=selected,
            limited=limited,
            queries=replace(
                result.queries, files=result.queries.files | changes
            ),
            analysis=analysis,
            output=result.output,
        )

    def complete(
        self,
        fresh: ExternalResult,
        *,
        earlier: ExternalResult,
        recheck: Recheck,
    ) -> ExternalResult | None:
        changes = FrozenOrderedDict(
            (name, digest)
            for name, digest in recheck.queries.files.items()
            if earlier.queries.files.get(name) != digest
        )
        expected = self._recheck(
            earlier, changes=changes, binding=recheck.baseline
        )
        if expected != recheck:
            return None
        return recheck.complete(fresh)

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

    def prior(self) -> tuple[ExternalResult, LocalBinding] | Recheck | None:
        match self.store.external():
            case (result, binding):
                return self.call.plan(result, binding=binding)
            case _:
                return None

    def _complete(
        self,
        result: ExternalResult,
        *,
        recheck: Recheck | None,
    ) -> ExternalResult | None:
        if recheck is None:
            if result.analysis is None or result.analysis.checked == FrozenList(
                self.call.subjects
            ):
                return result
            return None
        match self.store.external():
            case (earlier, binding) if binding == recheck.baseline:
                return self.call.complete(
                    result, earlier=earlier, recheck=recheck
                )
            case _:
                return None

    def record(
        self,
        result: ExternalResult,
        *,
        recheck: Recheck | None = None,
    ) -> tuple[ExternalResult, LocalBinding] | None:
        complete = self._complete(result, recheck=recheck)
        if complete is None or not self.call.matches(complete):
            return None
        match self.store.save(FrozenList((complete,))):
            case Ok(binding) if binding is not None:
                return complete, binding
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
    subjects: FrozenOrderedSet[PurePosixPath] = FrozenOrderedSet()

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
            or any(path not in self.required for path in self.subjects)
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
            FrozenList(map(str, self.subjects)),
        )
        return ExternalCall(
            invocation=content_digest(dumps(inputs).encode()),
            roots=self.roots,
            required=self.required,
            subjects=self.subjects,
        )
