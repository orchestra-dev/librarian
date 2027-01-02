from re import fullmatch
from typing import Final, Never, final
lazy from pathlib import Path

from std.codec import Json, Tags, decode, encode
from std.collections import FrozenList, FrozenOrderedSet
from std.effect import do
from std.files import File, file_stat, read, unlinked
from std.record import amend, record, to
from std.result import Ok
from std.schema import Malformed
lazy from std.effect import Effect, Steps

from librarian.core.digests import Digest
from librarian.core.index_view import IndexFailure
from librarian.core.indexers import FailedBuild
from librarian.shell.file_reads import file_stamp, glob_paths
from librarian.shell.infrastructure.index.proofs import GENERATION, PROOF_SUFFIX
from librarian.shell.infrastructure.shared.files import directories_below

RETAINED: Final = 4
GENERATED: Final = FrozenOrderedSet(".json", ".scip", PROOF_SUFFIX)

type Unsaved = OSError | Malformed


@final
@record
class Reference:
    identity: Digest
    generation: Digest
    parser: Digest | None


@final
@record
class Catalog:
    commit: str | None = None
    recent: FrozenList[Reference] = FrozenList()
    failed: FailedBuild | None = None

    def selected(self, entry: Reference, *, commit: str | None) -> Catalog:
        others = (ref for ref in self.recent if ref.identity != entry.identity)
        return Catalog(
            commit=commit,
            recent=FrozenList(entry, *others)[:RETAINED],
        )


@final
@record
class _FailureReport:
    stamp: str
    problem: IndexFailure


@final
@record
class _FailedInputs:
    stamp: str
    digest: Digest


CATALOG: Final = Json(Catalog, tags=Tags.OMITTED)
FAILURE_REPORT: Final = Json(_FailureReport, tags=Tags.OMITTED)
FAILED_INPUTS: Final = Json(_FailedInputs, tags=Tags.OMITTED)

type Reported = tuple[IndexFailure | None, Digest | None]
NOTHING_REPORTED: Final[Reported] = (None, None)


@final
@record
class CatalogFiles:
    directory: Path

    @property
    def catalog_path(self) -> Path:
        return self.directory / "catalog.json"

    @property
    def failure_path(self) -> Path:
        return self.directory / "failure.json"

    @property
    def inputs_path(self) -> Path:
        return self.directory / "failed-inputs.json"

    def catalog(self) -> Effect[Catalog]:
        return (self.catalog_path >> read >> decode(CATALOG)) | Ok(Catalog())

    @do
    def failure_stamp(self, catalog: Catalog) -> Steps[str | None, Never]:
        if catalog.failed is None:
            return None
        looked = self.catalog_path >> file_stat
        found = yield from (looked | Ok(None))
        return file_stamp(found) if found is not None else None

    @do
    def superseded(
        self,
        catalog: Catalog,
        *,
        stamp: str | None,
    ) -> Steps[bool, Never]:
        current = yield from self.catalog()
        now = yield from self.failure_stamp(catalog)
        return catalog != current or now != stamp

    @do
    def reported(self, stamp: str | None) -> Steps[Reported, Never]:
        if stamp is None:
            return NOTHING_REPORTED
        report = yield from (
            (self.failure_path >> read >> decode(FAILURE_REPORT)) | Ok(None)
        )
        inputs = yield from (
            (self.inputs_path >> read >> decode(FAILED_INPUTS)) | Ok(None)
        )
        return (
            report.problem
            if report is not None and report.stamp == stamp
            else None,
            inputs.digest
            if inputs is not None and inputs.stamp == stamp
            else None,
        )

    def save(self, catalog: Catalog) -> Effect[str, Unsaved]:
        return catalog >> encode(CATALOG) >> File(self.catalog_path)

    @do
    def failure(
        self,
        failed: FailedBuild,
        *,
        problem: IndexFailure,
        inputs: Digest | None,
    ) -> Steps[None, Unsaved]:
        _ = yield from directories_below(self.directory.parent, self.directory)
        current = yield from self.catalog()
        revised = amend(current, to(Catalog, failed=failed))
        yield from self.save(revised)
        stamp = yield from self.failure_stamp(revised)
        if stamp is None:
            return None
        report = _FailureReport(stamp=stamp, problem=problem)
        reporting = (
            report >> encode(FAILURE_REPORT) >> File(self.failure_path)
        )
        yield from (reporting | Ok(None))
        if inputs is None:
            return None
        recorded = _FailedInputs(stamp=stamp, digest=inputs)
        recording = (
            recorded >> encode(FAILED_INPUTS) >> File(self.inputs_path)
        )
        yield from (recording | Ok(None))
        return None

    @do
    def select(
        self,
        entry: Reference,
        *,
        commit: str | None,
    ) -> Steps[None, Unsaved]:
        catalog = yield from self.catalog()
        selected = catalog.selected(entry, commit=commit)
        if selected != catalog:
            yield from self.save(selected)
        if catalog.failed is not None:
            yield from ((self.failure_path >> unlinked) | Ok(None))
            yield from ((self.inputs_path >> unlinked) | Ok(None))
        retained = FrozenOrderedSet.of(
            ref.generation for ref in selected.recent
        )
        present = yield from glob_paths(self.directory, "*")
        for path in present:
            if (
                path.suffix in GENERATED
                and path.stem not in retained
                and fullmatch(GENERATION, path.stem)
            ):
                yield from ((path >> unlinked) | Ok(None))
        return None
