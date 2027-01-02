from functools import cache
from json import dumps
from pathlib import Path, PurePosixPath
from stat import S_ISDIR, S_ISREG
from typing import assert_never, final
lazy from collections.abc import Callable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.effect import Steps, do
from std.record import amend, record, to
from std.result import Err, Ok, catching, raised
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.digests import (
    Digest,
    chunks_digest,
    content_digest,
    source_chunks,
)
from librarian.core.hermetic import ProcessEvidence
from librarian.core.process_inputs import (
    ExternalResult,
    Recheck,
    invocation_digest,
)
from librarian.shell.file_reads import (
    FILE_BYTES,
    FILE_LSTAT,
    directory_entries,
    file_stamp,
    own_binary_digest,
)
from librarian.shell.infrastructure.shared.files import resolved
from librarian.shell.process_inputs import (
    InputTree,
    input_snapshot,
    process_store,
)
from librarian.shell.read_view import ReadView, listing_digest
from librarian.shell.runtime import run
lazy from librarian.core.file_queries import FileQueries
lazy from librarian.core.verification import LocalBinding, LocalCheck
lazy from librarian.shell.file_reads import DirectoryReads
lazy from librarian.shell.infrastructure.notes.process_inputs import (
    ProcessStore,
)


@do
def _listings(
    queries: FileQueries,
    *,
    reads: DirectoryReads | None,
) -> Steps[bool, OSError]:
    for name, expected in queries.directories.items():
        if expected is None:
            continue
        entries = yield from directory_entries(
            Path(name), omit=FrozenOrderedSet(), reads=reads
        )
        if listing_digest(entries) != expected:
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
    call: ExternalCall,
    reads: DirectoryReads | None,
) -> Digest | None:
    path = _controlled(name, roots=call.roots)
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
    digest = call.content(path, reads=reads)
    return digest if digest != queries.files.get(name) else None


@catching(OSError, ValueError, RuntimeError)
def _observed(
    queries: FileQueries,
    *,
    call: ExternalCall,
    reads: DirectoryReads | None,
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
                name,
                queries=queries,
                directory=directory,
                call=call,
                reads=reads,
            )
            if digest is not None:
                yield name, digest

    changes = FrozenOrderedDict.of_pairs(changed())
    if not raised(_listings(queries, reads=reads) > run):
        raise ValueError(queries.directories)
    return changes


def _tree(source: InputTree) -> bytes:
    found = raised(input_snapshot(source))
    if found is None:
        raise ValueError(source)
    inputs = (
        FrozenList.of(map(str, found.directories)),
        FrozenList.of(
            (str(name), file.mode, file.content)
            for name, file in found.files.items()
        ),
    )
    return dumps(inputs).encode()


def _own_binary(reads: DirectoryReads, *, source: Path, stamp: str) -> bytes:
    if resolved(source) != source:
        raise OSError(source)
    return reads.binary(source, stamp)


def runtime_file(
    source: Path,
    *,
    reads: DirectoryReads | None,
) -> Iterator[bytes]:
    version = raised(FILE_LSTAT(source))
    if not S_ISREG(version.st_mode):
        raise OSError(source)
    stamp = file_stamp(version)
    digest = (
        _own_binary(reads, source=source, stamp=stamp)
        if reads is not None
        else own_binary_digest(source, stamp)
    )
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
    reviewed: FrozenOrderedDict[Path, Digest] = FrozenOrderedDict()

    def content(self, path: Path, *, reads: DirectoryReads | None) -> Digest:
        if path in self.reviewed and reads is not None:
            info = raised(FILE_LSTAT(path))
            signature = reads.binary(path, file_stamp(info))
            return Digest(signature.decode())
        data = raised(FILE_BYTES(path))
        return content_digest(data)

    def _covered(self, queries: FileQueries) -> bool:
        return (
            queries.covered()
            and all(path in queries.files for path in self.required)
            and all(
                queries.files.get(PurePosixPath(path)) == digest
                for path, digest in self.reviewed.items()
            )
        )

    def confirmed(
        self,
        queries: FileQueries,
        *,
        reads: DirectoryReads | None = None,
    ) -> bool:
        return self._covered(queries) and _observed(
            queries, call=self, reads=reads
        ) == Ok(FrozenOrderedDict[PurePosixPath, Digest]())

    def _compatible(self, result: ExternalResult) -> bool:
        return (
            result.invocation == self.invocation
            and result.covered()
            and (
                result.analysis is None
                or FrozenOrderedSet.of(result.analysis.imports) == self.subjects
            )
        )

    def matches(
        self,
        result: ExternalResult,
        *,
        reads: DirectoryReads | None = None,
    ) -> bool:
        return self._compatible(result) and self.confirmed(
            result.queries, reads=reads
        )

    def plan(
        self,
        result: ExternalResult,
        *,
        binding: LocalBinding,
        reads: DirectoryReads | None = None,
    ) -> tuple[ExternalResult, LocalBinding] | Recheck | None:
        if not self._compatible(result) or not self._covered(result.queries):
            return None
        match _observed(
            result.queries,
            call=self,
            reads=reads,
        ):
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
        changed = FrozenOrderedSet.of(changes)
        analysis = result.analysis
        if not changed or analysis is None or changed - self.subjects:
            return None
        affected = analysis.affected(changed)
        selected = FrozenList.of(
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
            queries=amend(
                result.queries,
                to(FileQueries, files=result.queries.files | changes),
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
        changes = FrozenOrderedDict.of_pairs(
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

    def prior(
        self,
        *,
        reads: DirectoryReads | None = None,
    ) -> tuple[ExternalResult, LocalBinding] | Recheck | None:
        match self.store.external():
            case (result, binding):
                return self.call.plan(result, binding=binding, reads=reads)
            case _:
                return None

    def _complete(
        self,
        result: ExternalResult,
        *,
        recheck: Recheck | None,
    ) -> ExternalResult | None:
        if recheck is None:
            if (
                result.analysis is None
                or result.analysis.checked == FrozenList.of(self.call.subjects)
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
        reads: DirectoryReads | None = None,
    ) -> tuple[ExternalResult, LocalBinding] | None:
        complete = self._complete(result, recheck=recheck)
        if complete is None or not self.call.matches(complete, reads=reads):
            return None
        match self.store.save(FrozenList(complete)):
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
    reviewed: FrozenOrderedDict[Path, Digest] = FrozenOrderedDict()

    def _complete(self) -> bool:
        return (
            bool(self.roots and self.required)
            and all(path in self.required for path in self.reviewed)
            and all(
                path in self.required and path not in self.reviewed
                for path in self.subjects
            )
            and all(
                path.is_absolute() and ".." not in path.parts
                for path in self.roots
            )
        )

    def _ready(self, process: ProcessEvidence | ReadView) -> bool:
        match process:
            case ReadView():
                return (
                    process.available()
                    and self.roots
                    == FrozenOrderedSet.of(process.roots.values())
                    and all(path in self.required for path in process.programs)
                )
            case ProcessEvidence():
                return bool(process.files)
            case _:
                assert_never(process)

    @catching(OSError, ValueError, RuntimeError)
    def call(
        self,
        process: ProcessEvidence | ReadView,
        *,
        reads: DirectoryReads | None = None,
    ) -> ExternalCall | None:
        if not (
            self.policy
            and self.command
            and self.sources
            and self._ready(process)
        ):
            return None
        if not self._complete():
            return None
        inputs = (
            process.fingerprint(),
            invocation_digest(self.command, environment=self.environment),
            self.policy,
            chunks_digest(_runtime(self.sources, reads=reads)),
            FrozenList.of(map(str, self.roots)),
            FrozenList.of(map(str, self.required)),
            FrozenList.of(map(str, self.subjects)),
            FrozenList.of(
                (str(path), digest) for path, digest in self.reviewed.items()
            ),
        )
        return ExternalCall(
            invocation=content_digest(dumps(inputs).encode()),
            roots=self.roots,
            required=self.required,
            subjects=self.subjects,
            reviewed=self.reviewed,
        )
