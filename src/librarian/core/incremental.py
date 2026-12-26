from dataclasses import replace
from itertools import accumulate, chain, pairwise
from pathlib import PurePosixPath
from typing import Final, assert_never, final
lazy from collections.abc import Iterator

from std.codec import Json
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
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
from librarian.core.scip import (
    EncodedDocument,
    IndexContext,
    IndexMeta,
    IndexOutput,
    IndexRevision,
    PythonIndexInput,
    ScipPath,
    decode_index,
    document,
    index_fields,
    snapshot,
)
from librarian.core.tree import RepoPath, parse_path
lazy from librarian.core.indexers import BuildSources
lazy from librarian.core.scip import (
    Document,
    IndexerPin,
    IndexField,
    IndexFile,
    IndexInfo,
    IndexManifest,
    SnapshotRef,
)

PLAN: Final = Json(IndexPlan, preserve_type=False)
PYTHON_COMMANDS: Final = FrozenOrderedSet(
    command_for(
        PYTHON_INDEXER, has_tsconfig=TsconfigPresence.PRESENT, has_uv_lock=lock
    )
    for lock in UvLockPresence
)


@final
@record
class AnalysisIdentity:
    context: IndexContext
    exact: Digest

    def matches(self, recorded: IndexManifest) -> bool:
        return (
            recorded.revision is not None
            and self.context == recorded.revision.context
        )


@final
@record
class AnalysisEnvironment:
    location: str
    version: str
    python: bytes
    mounted: bytes
    projections: FrozenOrderedDict[str, Digest] = FrozenOrderedDict()


def project_scripts(
    plan: IndexPlan,
    *,
    taken: BuildSources,
) -> FrozenList[str] | None:
    python = FrozenOrderedSet[str](plan.python_files)
    if (
        not python
        or plan.environment is None
        or len(python) != len(plan.python_files)
        or any(path not in taken.sources for path in python)
    ):
        return None
    scripts = FrozenList(
        sorted(path for path in taken.sources if path not in python)
    )
    if any(
        PurePosixPath(path).suffix not in TYPESCRIPT_SUFFIXES
        for path in scripts
    ):
        return None
    names = FrozenList[str]((*plan.python_files, *scripts, *taken.settings))
    expected = detected(names, project=plan.project)
    pins = (SCIP_PYTHON, SCIP_TYPESCRIPT) if scripts else (SCIP_PYTHON,)
    return (
        scripts
        if plan == replace(expected, python_roots=plan.python_roots)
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
    included = FrozenOrderedSet[str]((*plan.python_files, *scripts))
    context = chunks_digest(
        part
        for name, data in chain(
            (
                ("format", b"librarian analysis 9"),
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
        FrozenOrderedSet(
            command
            for command in plan.commands
            if command in environment.projections
        )
        if projected is not None
        else FrozenOrderedSet[str]()
    )
    return AnalysisIdentity(
        context=IndexContext(
            digest=context, scripts=scripts, isolated=isolated
        ),
        exact=exact,
    )


def known_columns(
    documents: OrderedSequence[Document],
    *,
    meta: IndexMeta,
    prefix: str = "",
) -> bool:
    snapshots = meta.snapshots()
    python = any(command in PYTHON_COMMANDS for command in meta.commands)
    return all(
        doc.valid_positions(snap.columns)
        and (
            not snap.columns
            or doc.encoding is not PositionEncoding.UNSPECIFIED
            or (python and PYTHON_INDEXER.matches(doc.relative_path))
        )
        for doc in documents
        if (snap := snapshots.get(prefix + doc.relative_path)) is not None
    )


def covers_inputs(
    recorded: IndexInfo,
    *,
    plan: IndexPlan,
    taken: BuildSources,
) -> bool:
    files = FrozenOrderedDict(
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


@final
@record
class IndexProducts:
    documents: FrozenList[Document]
    outputs: FrozenList[IndexOutput]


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
    documents: OrderedSequence[Document],
    *,
    files: OrderedSequence[str],
) -> bool:
    paths = FrozenOrderedSet[str](doc.relative_path for doc in documents)
    return len(paths) == len(documents) == len(files) and all(
        name in paths for name in files
    )


def index_products(
    outputs: OrderedSequence[bytes],
    *,
    plan: IndexPlan,
    identity: AnalysisIdentity,
) -> IndexProducts | None:
    match collected(map(decode_index, outputs)):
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
            (content,) = outputs
            evidence = FrozenList((
                IndexOutput(
                    size=len(content), complete=content_digest(content)
                ),
            ))
        case [python, scripts] if (
            identity.context.scripts
            and _owned(python, files=plan.python_files)
            and _owned(scripts, files=identity.context.scripts)
        ):
            evidence = FrozenList(
                _measured(
                    outputs,
                    commands=plan.commands,
                    isolated=identity.context.isolated,
                )
            )
        case _:
            evidence = FrozenList(
                IndexOutput(size=len(data), complete=None) for data in outputs
            )
    return IndexProducts(
        documents=FrozenList(chain.from_iterable(parts)),
        outputs=evidence,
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
        FrozenOrderedDict[str, Document](
            (doc.relative_path, doc) for doc in products.documents
        )
        if first is not None and first.complete is not None
        else FrozenOrderedDict[str, Document]()
    )
    return IndexRevision(
        context=identity.context,
        outputs=products.outputs,
        python=FrozenOrderedDict(
            (name, python_input(name, source=source, doc=documents.get(name)))
            for name, source in _sources(plan.python_files, taken=taken)
        ),
        settings=FrozenOrderedDict(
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


@final
@record
class IndexChange:
    files: FrozenList[ScipPath]
    data: bytes
    revision: IndexRevision

    def meta(
        self,
        recorded: IndexManifest,
        *,
        taken: BuildSources,
    ) -> IndexMeta[IndexFile]:
        changed = FrozenOrderedDict(_sources(self.files, taken=taken))
        updated = FrozenList(
            snapshot(each.path, source=source)
            if (source := changed.get(str(each.path))) is not None
            else each
            for each in recorded.files
        )
        return replace(
            recorded.with_files(updated),
            commit=taken.commit,
            data=content_digest(self.data),
            revision=self.revision,
        )


@final
@record
class PythonPatch:
    plan: IndexPlan
    previous: _Previous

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
        proofs = FrozenList((
            IndexOutput(size=len(patched), complete=None),
            *basis.outputs[1:],
        ))
        updated = FrozenOrderedDict(
            (name, replace(prior, bindings=None))
            for name in self.plan.python_files
            if (prior := basis.python.get(name)) is not None
        )
        return IndexChange(
            files=FrozenList(map(ScipPath, self.plan.python_files)),
            data=b"".join((patched, *others)),
            revision=replace(
                basis, outputs=proofs, python=basis.python | updated
            ),
        )


@final
@record
class CommandRefresh:
    plan: IndexPlan
    companion: IndexPlan
    files: FrozenList[ScipPath]
    coverage: FrozenList[ScipPath]
    commands: FrozenList[str]
    previous: _Previous

    def assembled(
        self,
        output: bytes,
        *,
        companion: bytes,
    ) -> OrderedSequence[bytes]:
        return FrozenList(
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
        checked = FrozenOrderedDict(
            (path, doc)
            for path, item in fresh.documents.items()
            if (source := taken.sources.get(path)) is not None
            and (doc := _validated(item, source=source)) is not None
        )
        if len(checked) != len(self.coverage):
            return None
        python, scripts = self.previous.outputs
        companion = scripts if self.plan.python_files else python
        parts = self.assembled(output, companion=companion)
        proofs = FrozenList(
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
            revision=replace(basis, outputs=proofs, python=inputs),
        )

    def _inputs(
        self,
        fresh: _Parts,
        *,
        taken: BuildSources,
        checked: OrderedMapping[str, Document],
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
        changed = FrozenOrderedSet[str](self.files)
        return existing | FrozenOrderedDict(
            (
                path,
                python_input(
                    path,
                    source=source,
                    doc=checked.get(path)
                    if command in self.previous.basis.context.isolated
                    else None,
                ),
            )
            for path, item in fresh.documents.items()
            if (
                path in changed
                or prior is None
                or prior.documents.get(path) != item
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
    sizes = FrozenList(output.size for output in basis.outputs)
    outputs = FrozenList(_outputs(data, sizes=sizes))
    files = FrozenList[str](chain(plan.python_files, context.scripts))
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


@final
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

    def refresh(
        self,
        plan: IndexPlan,
        *,
        requested: IndexerPin,
        changed: OrderedSequence[str],
    ) -> CommandRefresh | None:
        if not self.basis.context.scripts:
            return None
        python = replace(plan, commands=plan.commands[:1], tsconfig=None)
        scripts = replace(
            plan, commands=plan.commands[1:], python_files=FrozenList()
        )
        if requested == SCIP_PYTHON:
            selected, companion = python, scripts
            files = FrozenList[str](plan.python_files)
            *_, recorded = self.basis.outputs
            *_, kept = self.outputs
        else:
            selected, companion = scripts, python
            files = self.basis.context.scripts
            recorded, *_ = self.basis.outputs
            kept, *_ = self.outputs
        (other,) = companion.commands
        if (
            other not in self.basis.context.isolated
            or recorded.complete != content_digest(kept)
        ):
            return None
        return CommandRefresh(
            plan=selected,
            companion=companion,
            files=FrozenList(map(ScipPath, changed)),
            coverage=FrozenList(map(ScipPath, files)),
            commands=plan.commands,
            previous=self,
        )


def _source_input(
    name: str,
    *,
    source: bytes,
    documents: OrderedMapping[str, EncodedDocument],
) -> PythonIndexInput:
    encoded = documents.get(name)
    decoded = document(encoded.payload) if encoded is not None else None
    return python_input(
        name,
        source=source,
        doc=decoded.value if isinstance(decoded, Ok) else None,
    )


def _changes(
    plan: IndexPlan,
    *,
    taken: BuildSources,
    known: OrderedMapping[str, SnapshotRef],
    previous: _Previous,
) -> PythonPatch | CommandRefresh | IndexChange | None:
    changed = FrozenList(
        path
        for path in plan.python_files
        if _changed(path, taken=taken, known=known)
    )
    if scripts := FrozenList(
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
    if len(plan.commands) > 1 and language is None:
        return None
    documents = previous.documents(plan)
    inputs = FrozenOrderedDict(
        (name, _source_input(name, source=source, documents=documents))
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
            files=FrozenList(map(ScipPath, changed)),
            data=b"".join(previous.outputs),
            revision=replace(previous.basis, python=known_python | inputs),
        )
    if any(
        (prior := known_python.get(name)) is None
        or prior.interface != current.interface
        for name, current in inputs.items()
    ):
        return language
    return PythonPatch(
        plan=replace(
            plan,
            commands=plan.commands[:1],
            python_files=FrozenList(changed),
            tsconfig=None,
        ),
        previous=previous,
    )


@final
@record
class _Parts:
    fields: FrozenList[IndexField]
    documents: FrozenOrderedDict[str, EncodedDocument]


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
            documents = FrozenList(
                item for item in fields if isinstance(item, EncodedDocument)
            )
            named = FrozenOrderedDict[str, EncodedDocument](
                (item.path, item) for item in documents
            )
            if len(named) != len(documents):
                return None
            return _Parts(fields=fields, documents=named)
        case _:
            assert_never(found)


def _validated(item: EncodedDocument, *, source: bytes) -> Document | None:
    match found := document(item.payload):
        case Err():
            return None
        case Ok(doc):
            pass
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
        return doc
    return None


def _matches(
    partial: _Parts,
    *,
    original: _Parts,
    changed: OrderedMapping[str, bytes],
) -> bool:
    return all(
        path in partial.documents and path in original.documents
        for path in changed
    ) and all(
        _validated(item, source=source) is not None
        if (source := changed.get(path)) is not None
        else original.documents.get(path) == item
        for path, item in partial.documents.items()
    )


def refreshed_index(
    data: bytes,
    *,
    output: bytes,
    files: OrderedSequence[PythonSourcePath],
    taken: BuildSources,
) -> bytes | None:
    changed = FrozenOrderedDict(_sources(files, taken=taken))
    match _parts(data), _parts(output):
        case _Parts() as original, _Parts() as update if _matches(
            update, original=original, changed=changed
        ):
            return b"".join(
                field
                if isinstance(field, bytes)
                else update.documents.get(field.path, field).encoded
                for field in original.fields
            )
        case _:
            return None
