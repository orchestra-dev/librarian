from re import fullmatch
from stat import S_ISREG
from typing import Final, Never, final, override
lazy from collections.abc import Callable, Iterable
lazy from pathlib import Path

from std.codec import Utf8
from std.collections import FrozenList, FrozenOrderedDict
from std.effect import do
from std.files import file_stat, read, renamed, write
from std.record import amend, record, stateful, to
from std.result import Err, Ok, raised
from std.schema import Malformed
lazy from std.effect import Effect, Steps
lazy from std.result import Result

from librarian.core.digests import Digest, content_digest
from librarian.core.index_view import IndexActivity, IndexStatus
from librarian.core.scip import IndexMeta, SnapshotRef
from librarian.shell.file_reads import file_stamp
from librarian.shell.index_inputs import NO_INPUTS, ParsedInputs
from librarian.shell.index_wire import (
    ANALYSIS,
    DependencyIndex,
    StoredMeta,
    analysis_bytes,
)
from librarian.shell.infrastructure.index.catalog import (
    NOTHING_REPORTED,
    Catalog,
    CatalogFiles,
    Reference,
    Reported,
)
from librarian.shell.infrastructure.index.payload import (
    IndexPayload,
    InvalidAnalysisError,
    PayloadVersion,
    open_payload,
)
from librarian.shell.infrastructure.index.proofs import GENERATION
from librarian.shell.infrastructure.index.snapshots import SnapshotFiles
from librarian.shell.infrastructure.shared.files import directories_below
from librarian.shell.runtime import run
lazy from librarian.core.scip import IndexManifest, IndexUpdate, Snapshot

type Unsaved = OSError | Malformed


@final
@record
class _Selected:
    meta: IndexManifest
    dependencies: FrozenList[DependencyIndex]


@final
@stateful
class Analysis:
    entry: Reference
    payload: IndexPayload
    stored: StoredMeta
    dependencies: FrozenList[DependencyIndex]
    parsed: ParsedInputs = NO_INPUTS

    @property
    def data(self) -> bytes:
        return raised(self.payload.validated() > run)

    @override
    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Analysis)
            and self.entry == other.entry
            and self.stored == other.stored
            and self.dependencies == other.dependencies
            and self.parsed == other.parsed
        )

    @override
    def __hash__(self) -> int:
        return hash(self.entry)


@final
@record
class _AnalysisRead:
    path: Path
    entry: Reference
    commit: str | None
    stamp: str


@final
@record
class _Remembered:
    request: _AnalysisRead
    selected: _Selected | None


def _decoded(
    request: _AnalysisRead,
    payload: bytes,
) -> Result[_Selected | None, Malformed]:
    match Utf8.parse(payload):
        case Ok(text):
            pass
        case failed:
            return Err(failed.error)
    match ANALYSIS.parse(text):
        case Ok(wire):
            pass
        case failed:
            return Err(failed.error)
    entry = request.entry
    revision = wire.meta.revision
    if wire.identity != entry.identity or (
        revision is not None and revision.context.parser != entry.parser
    ):
        return Ok(None)
    return Ok(
        _Selected(
            meta=amend(
                wire.meta, to(IndexMeta[SnapshotRef], commit=request.commit)
            ),
            dependencies=FrozenList.of(
                each.indexed for each in wire.dependencies
            ),
        )
    )


def _chosen(request: _AnalysisRead, payload: bytes | None) -> _Selected | None:
    if payload is None or content_digest(payload) != request.entry.generation:
        return None
    match _decoded(request, payload):
        case Ok(selected):
            return selected
        case _:
            return None


@final
@record
class Placed:
    entry: Reference
    snapshots: FrozenOrderedDict[Digest, Snapshot]


@final
@record
class Fresh:
    entry: Reference
    parsed: ParsedInputs


@final
@stateful
class Seen:
    catalog: Catalog
    stamp: str | None
    found: Analysis | None
    reported: Reported


@final
@record
class Publication:
    staging: Path
    identity: Digest
    meta: IndexUpdate
    dependencies: FrozenList[DependencyIndex]
    parser: Digest | None
    data: bytes | None = None


@do
def _matches(path: Path, *, digest: Digest) -> Steps[bool, Never]:
    looked = path >> file_stat
    found = yield from (looked | Ok(None))
    if found is None or not S_ISREG(found.st_mode):
        return False
    data = yield from ((path >> read(bytes)) | Ok(None))
    return data is not None and content_digest(data) == digest


@final
class AnalysisFiles:
    def __init__(
        self,
        directory: Path,
        *,
        catalog: CatalogFiles,
        snapshots: SnapshotFiles,
    ) -> None:
        self.directory: Final = directory
        self.catalog: Final = catalog
        self.snapshots: Final = snapshots
        self._remembered: _Remembered | None = None
        self._verified: PayloadVersion | None = None

    @do
    def _selected(
        self,
        request: _AnalysisRead,
    ) -> Steps[_Selected | None, Never]:
        known = self._remembered
        if known is not None and known.request == request:
            return known.selected
        payload = yield from ((request.path >> read(bytes)) | Ok(None))
        selected = _chosen(request, payload)
        self._remembered = _Remembered(request=request, selected=selected)
        return selected

    @do
    def _opened(
        self,
        request: _AnalysisRead,
        selected: _Selected,
        *,
        parsed: ParsedInputs,
    ) -> Steps[Analysis | None, Never]:
        digest = selected.meta.data
        if digest is None:
            return None
        attempt = open_payload(
            request.path.with_suffix(".scip"),
            digest=digest,
            previous=self._verified,
        )
        payload = yield from (attempt | Ok(None))
        if payload is None:
            return None
        stored = yield from self.snapshots.stored(selected.meta)
        if not stored:
            return None
        self._verified = payload.version
        return Analysis(
            entry=request.entry,
            payload=payload,
            stored=stored,
            dependencies=selected.dependencies,
            parsed=parsed,
        )

    @do
    def first(
        self,
        candidates: Callable[[Catalog], Iterable[Reference]],
        *,
        commit: str | None,
        parser: Effect[Digest | None],
        accept: Callable[[Analysis], bool],
    ) -> Steps[Analysis | None, Never]:
        catalog = yield from self.catalog.catalog()
        for entry in candidates(catalog):
            found = yield from self.open(entry, commit=commit, parser=parser)
            if found is not None and accept(found):
                return found
        return None

    @do
    def open(
        self,
        entry: Reference,
        *,
        commit: str | None,
        parser: Effect[Digest | None],
        fresh: Fresh | None = None,
    ) -> Steps[Analysis | None, Never]:
        inputs = (
            fresh.parsed if fresh is not None and fresh.entry == entry else None
        )
        if (
            not fullmatch(GENERATION, entry.generation)
            or entry.parser != (yield from parser)
            or (entry.parser is None and inputs is None)
        ):
            return None
        path = self.directory / f"{entry.generation}.json"
        looked = path >> file_stat
        found = yield from (looked | Ok(None))
        if found is None or not S_ISREG(found.st_mode):
            return None
        request = _AnalysisRead(
            path=path, entry=entry, commit=commit, stamp=file_stamp(found)
        )
        selected = yield from self._selected(request)
        if selected is None:
            return None
        opened = yield from self._opened(
            request,
            selected,
            parsed=inputs if inputs is not None else NO_INPUTS,
        )
        return opened

    @do
    def selected(
        self,
        catalog: Catalog,
        *,
        parser: Effect[Digest | None],
        fresh: Fresh | None = None,
    ) -> Steps[Analysis | None, Never]:
        entry = next(iter(catalog.recent), None)
        if entry is None:
            return None
        opened = yield from self.open(
            entry, commit=catalog.commit, parser=parser, fresh=fresh
        )
        return opened

    @do
    def current(
        self,
        *,
        parser: Effect[Digest | None],
    ) -> Steps[Analysis | None, Never]:
        catalog = yield from self.catalog.catalog()
        found = yield from self.selected(catalog, parser=parser)
        return found

    @do
    def status[E](
        self,
        activity: Effect[IndexActivity | None, E],
    ) -> Steps[IndexStatus, E]:
        catalog = yield from self.catalog.catalog()
        stamp = yield from self.catalog.failure_stamp(catalog)
        error, _ = yield from self.catalog.reported(stamp)
        current = yield from activity
        last = next(iter(catalog.recent), None)
        return IndexStatus(
            activity=current,
            last_generation=last.generation if last is not None else None,
            last_error=str(error) if error is not None else None,
        )

    @do
    def seen(
        self,
        *,
        parser: Effect[Digest | None],
        fresh: Fresh | None,
    ) -> Steps[Seen, Never]:
        catalog = yield from self.catalog.catalog()
        stamp = yield from self.catalog.failure_stamp(catalog)
        found = yield from self.selected(catalog, parser=parser, fresh=fresh)
        reported = (
            NOTHING_REPORTED
            if found is not None
            else (yield from self.catalog.reported(stamp))
        )
        return Seen(
            catalog=catalog, stamp=stamp, found=found, reported=reported
        )

    @do
    def publish(self, request: Publication) -> Steps[Placed, Unsaved]:
        meta = request.meta
        if request.data is not None:
            _ = yield from (request.data >> write(bytes) >> request.staging)
        matches = meta.data is not None and (
            yield from _matches(request.staging, digest=meta.data)
        )
        if not matches:
            refused = yield from Err(InvalidAnalysisError(request.staging))
            return refused
        _ = yield from directories_below(self.directory.parent, self.directory)
        encoded = yield from self.snapshots.publish(meta)
        payload = analysis_bytes(
            request.identity,
            meta=encoded.manifest,
            dependencies=request.dependencies,
        )
        entry = Reference(
            identity=request.identity,
            generation=content_digest(payload),
            parser=request.parser,
        )
        target = self.directory / entry.generation
        yield from renamed(request.staging, to=target.with_suffix(".scip"))
        yield from (
            payload
            >> write(bytes, mode="replace")
            >> target.with_suffix(".json")
        )
        yield from self.catalog.select(entry, commit=meta.commit)
        return Placed(entry=entry, snapshots=encoded.snapshots)
