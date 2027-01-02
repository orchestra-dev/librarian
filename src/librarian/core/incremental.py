from itertools import accumulate, chain, pairwise
from pathlib import PurePosixPath
from typing import Final, assert_never
lazy from collections.abc import Iterator

from std.codec import Json, Tags
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, record, to
from std.result import Err, Ok, collected
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.columns import PositionEncoding, columns
from librarian.core.digests import (
    Digest,
    FileDigest,
    Mode,
    blob_id,
    chunks_digest,
    content_digest,
    source_chunks,
)
from librarian.core.indexers import (
    PYTHON_INDEXER,
    SCIP_PYTHON,
    SCIP_TYPESCRIPT,
    TYPED_PYTHON,
    TYPESCRIPT_SUFFIXES,
    IndexPlan,
    PythonSourcePath,
    TsconfigPresence,
    UvLockPresence,
    command_for,
    detected,
    indexer_pins,
)
from librarian.core.keys import index_behind
from librarian.core.python_index import python_input
from librarian.core.python_reach import Edit, affected
from librarian.core.scip import (
    EncodedDocument,
    IndexContext,
    IndexMeta,
    IndexOutput,
    IndexRevision,
    PythonIndexInput,
    ScannedSource,
    ScipPath,
    Snapshot,
    decoded_document,
    decoded_documents,
    index_fields,
    source_paths,
)
from librarian.core.sync import WorktreePath, file_facts, parse_identity
from librarian.core.tree import RepoPath, parse_path
lazy from librarian.core.indexers import BuildSources
lazy from librarian.core.scip import (
    DecodedDocument,
    Document,
    IndexerPin,
    IndexField,
    IndexFile,
    IndexInfo,
    IndexManifest,
    IndexUpdate,
    SnapshotRef,
)
lazy from librarian.core.sync import ParsedFile, ParsedFiles

PLAN: Final = Json(IndexPlan, tags=Tags.OMITTED)
PYTHON_COMMANDS: Final = FrozenOrderedSet.of(
    command_for(
        PYTHON_INDEXER, has_tsconfig=TsconfigPresence.PRESENT, has_uv_lock=lock
    )
    for lock in UvLockPresence
)


@record
class AnalysisIdentity:
    context: IndexContext
    exact: Digest

    def matches(self, recorded: IndexManifest) -> bool:
        return (
            recorded.revision is not None
            and self.context == recorded.revision.context
        )


@record
class AnalysisEnvironment:
    location: str
    parser: Digest | None
    version: str
    python: bytes
    mounted: bytes
    projections: FrozenOrderedDict[str, Digest] = FrozenOrderedDict()


def project_scripts(
    plan: IndexPlan,
    *,
    taken: BuildSources,
) -> FrozenList[str] | None:
    python: FrozenOrderedSet[str] = FrozenOrderedSet.of(plan.python_files)
    if (
        not python
        or plan.environment is None
        or len(python) != len(plan.python_files)
        or any(path not in taken.sources for path in python)
    ):
        return None
    scripts = FrozenList.of(
        sorted(path for path in taken.sources if path not in python)
    )
    if any(
        PurePosixPath(path).suffix not in TYPESCRIPT_SUFFIXES
        for path in scripts
    ):
        return None
    names = FrozenList[str](*plan.python_files, *scripts, *taken.settings)
    expected = detected(names, project=plan.project)
    pins = (SCIP_PYTHON, SCIP_TYPESCRIPT) if scripts else (SCIP_PYTHON,)
    return (
        scripts
        if plan
        == amend(expected, to(IndexPlan, python_roots=plan.python_roots))
        and indexer_pins(plan.commands) == pins
        else None
    )


def analysis_identity(
    plan: IndexPlan,
    *,
    taken: BuildSources,
    environment: AnalysisEnvironment,
) -> AnalysisIdentity | None:
    encoded = PLAN.render(plan)
    match encoded:
        case Err():
            return None
        case _:
            pass
    projected = (
        project_scripts(plan, taken=taken) if environment.projections else None
    )
    scripts = projected or FrozenList[str]()
    included = FrozenOrderedSet[str](*plan.python_files, *scripts)
    context = chunks_digest(
        part
        for name, data in chain(
            (
                ("format", b"librarian analysis 11"),
                (
                    "parser",
                    environment.parser.encode() if environment.parser else None,
                ),
                ("location", environment.location.encode()),
                ("version", environment.version.encode()),
                ("python", TYPED_PYTHON.encode()),
                ("plan", encoded.value.encode()),
                ("environment", environment.python),
                ("dependencies", environment.mounted),
            ),
            (
                (f"projection/{command}", proof.encode())
                for command, proof in environment.projections.items()
            ),
            (
                ("indexer", str(pin).encode())
                for pin in indexer_pins(plan.commands)
            ),
            (
                (f"setting/{path}", data)
                for path, data in sorted(taken.settings.items())
            ),
            ((f"script/{path}", None) for path in scripts),
            (
                (f"source/{path}", data)
                for path, data in sorted(taken.sources.items())
                if path not in included
            ),
        )
        for part in source_chunks(name, data=data)
    )
    context_chunks = source_chunks("context", data=context.encode())
    combined_source_chunks = chain(
        context_chunks,
        (
            part
            for path in chain(plan.python_files, scripts)
            for part in source_chunks(path, data=taken.sources.get(path))
        ),
    )
    exact = chunks_digest(combined_source_chunks)
    isolated = (
        FrozenOrderedSet.of(
            command
            for command in plan.commands
            if command in environment.projections
        )
        if projected is not None
        else FrozenOrderedSet[str]()
    )
    return AnalysisIdentity(
        context=IndexContext(
            digest=context,
            parser=environment.parser,
            scripts=scripts,
            isolated=isolated,
        ),
        exact=exact,
    )


def known_columns(
    documents: OrderedSequence[Document],
    *,
    commands: OrderedSequence[str],
    sources: OrderedMapping[str, bytes],
    prefix: str = "",
) -> bool:
    python = any(command in PYTHON_COMMANDS for command in commands)
    return all(
        doc.valid_positions(lines)
        and (
            not lines
            or doc.encoding is not PositionEncoding.UNSPECIFIED
            or (python and PYTHON_INDEXER.matches(doc.relative_path))
        )
        for doc in documents
        if (source := sources.get(prefix + doc.relative_path)) is not None
        for lines in (columns(source),)
    )


def covers_inputs(
    recorded: IndexInfo,
    *,
    plan: IndexPlan,
    taken: BuildSources,
) -> bool:
    files = FrozenOrderedDict.of_pairs(
        (path, FileDigest(content=blob_id(data), mode=Mode.REGULAR))
        for name, data in (taken.sources | taken.settings).items()
        if isinstance(path := parse_path(name), RepoPath)
    )
    return (
        all(path in taken.sources for path in plan.python_files)
        and index_behind(recorded, files=files) is None
    )


def _sources(
    files: OrderedSequence[str],
    *,
    taken: BuildSources,
) -> Iterator[tuple[str, bytes]]:
    return (
        (str(name), source)
        for name in files
        if (source := taken.sources.get(name)) is not None
    )


@record
class IndexProducts:
    decoded: FrozenList[DecodedDocument]
    outputs: FrozenList[IndexOutput]

    def documents(self) -> Iterator[Document]:
        return (item.document for item in self.decoded)


def _measured(
    outputs: OrderedSequence[bytes],
    *,
    commands: OrderedSequence[str],
    isolated: OrderedSet[str],
) -> Iterator[IndexOutput]:
    python, scripts = commands
    python_data, script_data = outputs
    for command, data in ((python, python_data), (scripts, script_data)):
        yield IndexOutput(
            size=len(data),
            complete=content_digest(data) if command in isolated else None,
        )


def _owned(
    documents: OrderedSequence[DecodedDocument],
    *,
    files: OrderedSequence[str],
) -> bool:
    paths: FrozenOrderedSet[str] = FrozenOrderedSet.of(
        item.document.relative_path for item in documents
    )
    return len(paths) == len(documents) == len(files) and all(
        name in paths for name in files
    )


def index_products(
    outputs: OrderedSequence[bytes],
    *,
    plan: IndexPlan,
    identity: AnalysisIdentity,
) -> IndexProducts | None:
    match collected(map(decoded_documents, outputs)):
        case Ok(parts):
            pass
        case _:
            return None
    match parts:
        case [python] if (
            len(plan.commands) == 1
            and identity.context.isolated
            and _owned(python, files=plan.python_files)
            and not identity.context.scripts
        ):
            [content] = outputs
            evidence = FrozenList(
                IndexOutput(size=len(content), complete=content_digest(content))
            )
        case [python, scripts] if (
            identity.context.scripts
            and _owned(python, files=plan.python_files)
            and _owned(scripts, files=identity.context.scripts)
        ):
            evidence = FrozenList.of(
                _measured(
                    outputs,
                    commands=plan.commands,
                    isolated=identity.context.isolated,
                )
            )
        case _:
            evidence = FrozenList.of(
                IndexOutput(size=len(data), complete=None) for data in outputs
            )
    return IndexProducts(
        decoded=FrozenList.of(chain.from_iterable(parts)),
        outputs=evidence,
    )


def _parse_keys(
    sources: OrderedMapping[str, bytes],
) -> Iterator[tuple[str, Digest]]:
    return (
        (name, parse_identity(WorktreePath(name), data=data))
        for name, data in sources.items()
    )


def revision(
    *,
    taken: BuildSources,
    plan: IndexPlan,
    identity: AnalysisIdentity,
    products: IndexProducts,
) -> IndexRevision:
    first = next(iter(products.outputs), None)
    documents = (
        FrozenOrderedDict.of_pairs(
            (str(doc.relative_path), doc) for doc in products.documents()
        )
        if first is not None and first.complete is not None
        else FrozenOrderedDict[str, Document]()
    )
    return IndexRevision(
        context=identity.context,
        sources=FrozenOrderedDict.of_pairs(_parse_keys(taken.sources)),
        outputs=products.outputs,
        python=FrozenOrderedDict.of_pairs(
            (name, python_input(name, source=source, doc=documents.get(name)))
            for name, source in _sources(plan.python_files, taken=taken)
        ),
        settings=FrozenOrderedDict.of_pairs(
            (name, blob_id(source)) for name, source in taken.settings.items()
        ),
    )


def _changed(
    path_text: str,
    *,
    taken: BuildSources,
    known: OrderedMapping[str, SnapshotRef],
) -> bool:
    before = known.get(path_text)
    source = taken.sources.get(path_text)
    return (
        before is not None
        and source is not None
        and before.hash != blob_id(source)
    )


def _retained(
    previous: IndexManifest | None,
    *,
    current: IndexRevision,
) -> OrderedMapping[RepoPath, SnapshotRef]:
    match previous:
        case IndexMeta(files=files, revision=IndexRevision() as prior) if (
            prior.context.parser is not None
            and prior.context.parser == current.context.parser
        ):
            return FrozenOrderedDict.of_pairs(
                (ref.path, ref)
                for ref in files
                if (key := prior.sources.get(str(ref.path))) is not None
                and key == current.sources.get(str(ref.path))
            )
        case _:
            return FrozenOrderedDict()


@record
class _Source:
    snapshot: IndexFile
    working: tuple[Digest, ParsedFile] | None

    @classmethod
    def of(
        cls,
        path: RepoPath,
        *,
        data: bytes,
        known: SnapshotRef | None,
    ) -> _Source:
        if known is not None and known.hash == blob_id(data):
            return cls(snapshot=known, working=None)
        scanned = ScannedSource.of(path, data=data)
        if scanned.parsed is None:
            return cls(snapshot=scanned.snapshot, working=None)
        identity = parse_identity(WorktreePath(str(path)), data=data)
        return cls(
            snapshot=scanned.snapshot,
            working=(identity, file_facts(scanned.parsed)),
        )


@record
class SourceSnapshots:
    files: FrozenOrderedDict[RepoPath, IndexFile]
    working: ParsedFiles

    @classmethod
    def of(
        cls,
        sources: OrderedMapping[str, bytes],
        *,
        revision: IndexRevision,
        previous: IndexManifest | None = None,
    ) -> SourceSnapshots:
        kept = _retained(previous, current=revision)
        found = FrozenList.of(
            _Source.of(path, data=data, known=kept.get(path))
            for path, data in source_paths(sources)
        )
        return cls(
            files=FrozenOrderedDict.of_pairs(
                (item.snapshot.path, item.snapshot) for item in found
            ),
            working=FrozenOrderedDict.of_pairs(
                item.working for item in found if item.working is not None
            ),
        )


@record
class IndexPublication:
    data: bytes
    meta: IndexUpdate
    decoded: FrozenList[DecodedDocument]
    working: ParsedFiles


@record
class IndexChange:
    files: FrozenList[ScipPath]
    data: bytes
    revision: IndexRevision
    decoded: FrozenList[DecodedDocument]

    def prepare(
        self,
        recorded: IndexManifest,
        *,
        taken: BuildSources,
    ) -> IndexPublication:
        changed = FrozenOrderedDict.of_pairs(_sources(self.files, taken=taken))
        keys = FrozenOrderedDict.of_pairs(_parse_keys(changed))
        updated_revision = amend(
            self.revision,
            to(IndexRevision, sources=self.revision.sources | keys),
        )
        fresh = SourceSnapshots.of(changed, revision=updated_revision)
        updated: FrozenList[IndexFile] = FrozenList.of(
            fresh.files.get(each.path, each) for each in recorded.files
        )
        meta = amend(
            recorded.with_files(updated),
            to(
                IndexMeta[Snapshot | SnapshotRef],
                commit=taken.commit,
                data=content_digest(self.data),
                revision=updated_revision,
            ),
        )
        return IndexPublication(
            data=self.data,
            decoded=self.decoded,
            meta=meta,
            working=fresh.working,
        )


@record
class PythonPatch:
    plan: IndexPlan
    previous: _Previous

    def confirmed(self, companions: OrderedSequence[bytes]) -> bool:
        _, *others = self.previous.outputs
        expected = others[: len(self.plan.commands) - 1]
        return FrozenList.of(companions) == FrozenList.of(expected)

    def apply(
        self,
        output: bytes,
        *,
        taken: BuildSources,
    ) -> IndexChange | None:
        original, *others = self.previous.outputs
        patched = refreshed_index(
            original, output=output, files=self.plan.python_files, taken=taken
        )
        if patched is None:
            return None
        basis = self.previous.basis
        proofs = FrozenList(
            IndexOutput(size=len(patched.data), complete=None),
            *basis.outputs[1:],
        )
        updated = FrozenOrderedDict.of_pairs(
            (name, python_input(name, source=source, doc=None))
            for name, source in _sources(self.plan.python_files, taken=taken)
        )
        return IndexChange(
            files=FrozenList.of(map(ScipPath, self.plan.python_files)),
            data=b"".join((patched.data, *others)),
            decoded=patched.decoded,
            revision=amend(
                basis,
                to(
                    IndexRevision, outputs=proofs, python=basis.python | updated
                ),
            ),
        )


@record
class CommandRefresh:
    plan: IndexPlan
    companion: IndexPlan
    files: FrozenList[ScipPath]
    coverage: FrozenList[ScipPath]
    commands: FrozenList[str]
    previous: _Previous

    @staticmethod
    def confirmed(companions: OrderedSequence[bytes]) -> bool:
        return not companions

    def assembled(
        self,
        output: bytes,
        *,
        companion: bytes,
    ) -> OrderedSequence[bytes]:
        return FrozenList.of(
            output if command in self.plan.commands else companion
            for command in self.commands
        )

    def apply(
        self,
        output: bytes,
        *,
        taken: BuildSources,
    ) -> IndexChange | None:
        fresh = _parts(output)
        if fresh is None or not _covers(fresh, files=self.coverage):
            return None
        checked = FrozenOrderedDict.of_pairs(fresh.checked(taken.sources))
        if len(checked) != len(self.coverage):
            return None
        python, scripts = self.previous.outputs
        companion = scripts if self.plan.python_files else python
        parts = self.assembled(output, companion=companion)
        proofs = FrozenList.of(
            _measured(
                parts,
                commands=self.commands,
                isolated=self.previous.basis.context.isolated,
            )
        )
        basis = self.previous.basis
        inputs = self._inputs(fresh, taken=taken, checked=checked)
        return IndexChange(
            files=self.files,
            data=b"".join(parts),
            decoded=FrozenList.of(checked.values()),
            revision=amend(
                basis, to(IndexRevision, outputs=proofs, python=inputs)
            ),
        )

    def _inputs(
        self,
        fresh: _Parts,
        *,
        taken: BuildSources,
        checked: OrderedMapping[str, DecodedDocument],
    ) -> FrozenOrderedDict[str, PythonIndexInput]:
        existing = self.previous.basis.python
        if not self.plan.python_files:
            return existing
        command, *_ = self.commands
        python, *_ = self.previous.outputs
        first, *_ = self.previous.basis.outputs
        prior = (
            _parts(python) if first.complete == content_digest(python) else None
        )
        changed: FrozenOrderedSet[str] = FrozenOrderedSet.of(self.files)
        return existing | FrozenOrderedDict.of_pairs(
            (
                path,
                python_input(
                    path,
                    source=source,
                    doc=decoded.document
                    if command in self.previous.basis.context.isolated
                    else None,
                ),
            )
            for path, decoded in checked.items()
            if (
                path in changed
                or prior is None
                or prior.documents.get(path) != fresh.documents.get(path)
            )
            and (source := taken.sources.get(path)) is not None
        )


def _outputs(
    data: bytes,
    *,
    sizes: OrderedSequence[int],
) -> Iterator[bytes]:
    if sum(sizes) != len(data) or any(size < 0 for size in sizes):
        return
    boundaries = accumulate(sizes, initial=0)
    yield from (data[start:end] for start, end in pairwise(boundaries))


def _all_present(
    files: OrderedSequence[str],
    *,
    known: OrderedMapping[str, SnapshotRef],
    taken: BuildSources,
) -> bool:
    return all(path in known and path in taken.sources for path in files)


def _compatible(
    plan: IndexPlan,
    *,
    recorded: IndexManifest,
    data: bytes,
) -> bool:
    return (
        bool(plan.python_files)
        and next(iter(plan.commands), None) in PYTHON_COMMANDS
        and recorded.commands == plan.commands
        and not recorded.syntax_errors
        and recorded.data == content_digest(data)
    )


def proposed(
    plan: IndexPlan,
    *,
    taken: BuildSources,
    recorded: IndexManifest,
    data: bytes,
) -> PythonPatch | CommandRefresh | IndexChange | None:
    basis = recorded.revision
    if basis is None or not _compatible(plan, recorded=recorded, data=data):
        return None
    context = basis.context
    if (
        context.scripts
        and project_scripts(plan, taken=taken) != context.scripts
    ):
        return None
    known = recorded.snapshots()
    sizes = FrozenList.of(output.size for output in basis.outputs)
    outputs = FrozenList.of(_outputs(data, sizes=sizes))
    files: FrozenList[str] = FrozenList.of(
        chain(plan.python_files, context.scripts)
    )
    if (
        len(outputs) != len(plan.commands)
        or not _all_present(files, known=known, taken=taken)
        or (context.isolated and len(known) != len(taken.sources))
    ):
        return None
    return _changes(
        plan,
        taken=taken,
        known=known,
        previous=_Previous(basis=basis, outputs=outputs),
    )


@record
class _Previous:
    basis: IndexRevision
    outputs: FrozenList[bytes]

    def documents(
        self,
        plan: IndexPlan,
    ) -> FrozenOrderedDict[str, EncodedDocument]:
        command, *_ = plan.commands
        python, *_ = self.outputs
        first, *_ = self.basis.outputs
        if (
            command not in self.basis.context.isolated
            or first.complete != content_digest(python)
        ):
            return FrozenOrderedDict()
        found = _parts(python)
        if found is None or not _covers(found, files=plan.python_files):
            return FrozenOrderedDict()
        return found.documents

    def python(self) -> FrozenOrderedDict[str, Document] | None:
        output, *_ = self.outputs
        found = _parts(output)
        if found is None:
            return None
        documents = FrozenOrderedDict.of_pairs(
            (path, parsed.value.document)
            for path, item in found.documents.items()
            if isinstance(parsed := decoded_document(item.payload), Ok)
        )
        return documents if len(documents) == len(found.documents) else None

    def refresh(
        self,
        plan: IndexPlan,
        *,
        requested: IndexerPin,
        changed: OrderedSequence[str],
    ) -> CommandRefresh | None:
        if not self.basis.context.scripts:
            return None
        python = amend(
            plan, to(IndexPlan, commands=plan.commands[:1], tsconfig=None)
        )
        scripts = amend(
            plan,
            to(
                IndexPlan, commands=plan.commands[1:], python_files=FrozenList()
            ),
        )
        if requested == SCIP_PYTHON:
            selected, companion = python, scripts
            files: FrozenList[str] = FrozenList.of(plan.python_files)
            *_, recorded = self.basis.outputs
            *_, kept = self.outputs
        else:
            selected, companion = scripts, python
            files = self.basis.context.scripts
            recorded, *_ = self.basis.outputs
            kept, *_ = self.outputs
        [other] = companion.commands
        if (
            other not in self.basis.context.isolated
            or recorded.complete != content_digest(kept)
        ):
            return None
        return CommandRefresh(
            plan=selected,
            companion=companion,
            files=FrozenList.of(map(ScipPath, changed)),
            coverage=FrozenList.of(map(ScipPath, files)),
            commands=plan.commands,
            previous=self,
        )


def _changes(
    plan: IndexPlan,
    *,
    taken: BuildSources,
    known: OrderedMapping[str, SnapshotRef],
    previous: _Previous,
) -> PythonPatch | CommandRefresh | IndexChange | None:
    changed = FrozenList.of(
        path
        for path in plan.python_files
        if _changed(path, taken=taken, known=known)
    )
    if scripts := FrozenList.of(
        path
        for path in previous.basis.context.scripts
        if _changed(path, taken=taken, known=known)
    ):
        if changed:
            return None
        return previous.refresh(
            plan, requested=SCIP_TYPESCRIPT, changed=scripts
        )
    if not changed:
        return None
    return _python_change(plan, taken=taken, changed=changed, previous=previous)


def _python_change(
    plan: IndexPlan,
    *,
    taken: BuildSources,
    changed: OrderedSequence[PythonSourcePath],
    previous: _Previous,
) -> PythonPatch | CommandRefresh | IndexChange | None:
    language = previous.refresh(plan, requested=SCIP_PYTHON, changed=changed)
    documents = previous.documents(plan)
    decoded = FrozenOrderedDict.of_pairs(
        (str(name), found.value)
        for name in changed
        if (encoded := documents.get(name)) is not None
        and isinstance(found := decoded_document(encoded.payload), Ok)
    )
    inputs = FrozenOrderedDict.of_pairs(
        (
            name,
            python_input(
                name,
                source=source,
                doc=parsed.document
                if (parsed := decoded.get(name)) is not None
                else None,
            ),
        )
        for name, source in _sources(changed, taken=taken)
    )
    known_python = previous.basis.python
    if all(
        current.bindings is not None
        and (prior := known_python.get(name)) is not None
        and prior.bindings == current.bindings
        for name, current in inputs.items()
    ):
        return IndexChange(
            files=FrozenList.of(map(ScipPath, changed)),
            data=b"".join(previous.outputs),
            decoded=FrozenList.of(decoded.values()),
            revision=amend(
                previous.basis, to(IndexRevision, python=known_python | inputs)
            ),
        )
    edits = FrozenOrderedDict.of_pairs(
        (name, Edit(before=prior.definitions, after=current.definitions))
        for name, current in inputs.items()
        if (prior := known_python.get(name)) is not None
    )
    stored = previous.python()
    if len(edits) != len(inputs) or stored is None:
        return language
    reached = affected(edits, documents=stored, sources=taken.sources)
    if reached is None:
        return language
    selected = language.plan if language is not None else plan
    return PythonPatch(
        plan=amend(
            selected,
            to(
                IndexPlan,
                python_files=FrozenList.of(
                    path for path in plan.python_files if path in reached
                ),
            ),
        ),
        previous=previous,
    )


@record
class _Parts:
    fields: FrozenList[IndexField]
    documents: FrozenOrderedDict[str, EncodedDocument]

    def checked(
        self,
        sources: OrderedMapping[str, bytes],
    ) -> Iterator[tuple[str, DecodedDocument]]:
        return (
            (path, item)
            for path, encoded in self.documents.items()
            if (source := sources.get(path)) is not None
            and (item := _validated(encoded, source=source)) is not None
        )


def _covers(found: _Parts | None, *, files: OrderedSequence[str]) -> bool:
    return (
        found is not None
        and len(found.documents) == len(files)
        and all(path in found.documents for path in files)
    )


def _parts(data: bytes) -> _Parts | None:
    match found := index_fields(data):
        case Err():
            return None
        case Ok(fields):
            documents = FrozenList.of(
                item for item in fields if isinstance(item, EncodedDocument)
            )
            named: FrozenOrderedDict[str, EncodedDocument] = (
                FrozenOrderedDict.of_pairs(
                    (str(item.path), item) for item in documents
                )
            )
            if len(named) != len(documents):
                return None
            return _Parts(fields=fields, documents=named)
        case _:
            assert_never(found)


def _validated(
    item: EncodedDocument,
    *,
    source: bytes,
) -> DecodedDocument | None:
    match found := decoded_document(item.payload):
        case Err():
            return None
        case Ok(decoded):
            doc = decoded.document
        case _:
            assert_never(found)
    if doc.relative_path != item.path or doc.reports_error:
        return None
    offsets = columns(source)
    if doc.valid_positions(offsets) and (
        not offsets
        or doc.encoding is not PositionEncoding.UNSPECIFIED
        or PYTHON_INDEXER.matches(item.path)
    ):
        return decoded
    return None


def _same(
    recorded: EncodedDocument | None,
    *,
    update: EncodedDocument,
) -> bool:
    return recorded == update or (
        recorded is not None
        and isinstance(before := decoded_document(recorded.payload), Ok)
        and isinstance(after := decoded_document(update.payload), Ok)
        and before.value.document == after.value.document
    )


@record
class PatchedIndex:
    data: bytes
    decoded: FrozenList[DecodedDocument]


def refreshed_index(
    data: bytes,
    *,
    output: bytes,
    files: OrderedSequence[PythonSourcePath],
    taken: BuildSources,
) -> PatchedIndex | None:
    changed = FrozenOrderedDict.of_pairs(_sources(files, taken=taken))
    if len(changed) != len(files):
        return None
    match _parts(data), _parts(output):
        case _Parts() as original, _Parts() as update:
            pass
        case _:
            return None
    if any(path not in original.documents for path in changed) or any(
        path not in changed
        and not _same(original.documents.get(path), update=item)
        for path, item in update.documents.items()
    ):
        return None
    checked = FrozenList.of(item for _, item in update.checked(changed))
    if len(checked) != len(changed):
        return None
    return PatchedIndex(
        data=b"".join(
            field
            if isinstance(field, bytes)
            else update.documents.get(field.path, field).encoded
            for field in original.fields
        ),
        decoded=checked,
    )
