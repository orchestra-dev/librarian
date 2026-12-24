from dataclasses import replace
from itertools import chain, pairwise
from typing import Final, assert_never, final
lazy from collections.abc import Iterator

from std.codec import Json
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
from std.result import Err, Ok
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet
lazy from tree_sitter import Node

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
    TYPED_PYTHON,
    IndexPlan,
    PythonSourcePath,
    TsconfigPresence,
    UvLockPresence,
    command_for,
    indexer_pins,
)
from librarian.core.keys import index_behind
from librarian.core.languages import PYTHON, parse, preorder
from librarian.core.scip import (
    EncodedDocument,
    IndexMeta,
    IndexRevision,
    document,
    index_fields,
    snapshot,
)
from librarian.core.tree import RepoPath, parse_path
lazy from librarian.core.indexers import BuildSources
lazy from librarian.core.scip import (
    Document,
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
LOCAL_EXPRESSIONS: Final = FrozenOrderedSet[str]((
    "return_statement",
    "identifier",
    "attribute",
    "binary_operator",
    "unary_operator",
    "parenthesized_expression",
    "boolean_operator",
    "comparison_operator",
    "integer",
    "float",
    "true",
    "false",
    "none",
))
ARGUMENT_EXPRESSIONS: Final = LOCAL_EXPRESSIONS | FrozenOrderedSet[str]((
    "argument_list",
    "call",
    "generator_expression",
    "for_in_clause",
    "if_clause",
    "string",
    "string_start",
    "string_content",
    "string_end",
    "escape_sequence",
    "interpolation",
))


def _ordinary_function(node: Node) -> bool:
    name = node.child_by_field_name(PYTHON.name_field)
    return (
        node.type in PYTHON.function_types
        and not node.has_error
        and node.child_by_field_name("return_type") is not None
        and name is not None
        and not (name.text or b"").startswith(b"__")
    )


def _local_expression(node: Node, *, allowed: OrderedSet[str]) -> bool:
    return all(part.type in allowed for part in preorder(node) if part.is_named)


def _binding(node: Node) -> bool:
    return node.type == "identifier" and not (node.text or b"").startswith(
        b"__"
    )


def _assignment_targets(statement: Node) -> FrozenList[Node]:
    if statement.type != "expression_statement":
        return FrozenList()
    match statement.named_children:
        case [assignment] if assignment.type == "assignment":
            left = assignment.child_by_field_name("left")
            right = assignment.child_by_field_name("right")
            if (
                left is not None
                and right is not None
                and assignment.child_by_field_name("type") is None
                and _local_expression(right, allowed=LOCAL_EXPRESSIONS)
            ):
                if _binding(left):
                    return FrozenList((left,))
                if left.type == "pattern_list" and all(
                    map(_binding, left.named_children)
                ):
                    return FrozenList(left.named_children)
        case _:
            pass
    return FrozenList()


def _bindings(body: Node, *, function: Node) -> Iterator[Node]:
    statements = FrozenList(
        _assignment_targets(statement) for statement in body.named_children[:-1]
    )
    if not statements or not all(statements):
        return
    targets = FrozenList(chain.from_iterable(statements))
    names = FrozenOrderedSet(target.text for target in targets)
    if len(names) == len(targets) and not any(
        part.text in names
        for child in function.named_children
        if child.type in {"parameters", "type_parameter"}
        for part in preorder(child)
        if part.type == "identifier"
    ):
        yield from targets


def _local_edits(node: Node) -> Iterator[Node]:
    body = node.child_by_field_name(PYTHON.body_field)
    if (
        body is None
        or not (last := next(reversed(body.named_children), None))
        or last.type != "return_statement"
        or last.start_point.row != last.end_point.row
    ):
        return
    if _local_expression(last, allowed=LOCAL_EXPRESSIONS):
        yield from _bindings(body, function=node)
        yield last
        return
    match last.named_children:
        case [call] if (
            call.type == "call"
            and (arguments := call.child_by_field_name("arguments"))
            and _local_expression(arguments, allowed=ARGUMENT_EXPRESSIONS)
        ):
            yield arguments
        case _:
            pass


def _surface(source: bytes) -> bytes:
    root = parse(PYTHON, source=source).root_node
    bodies = (
        (body.start_byte, body.end_byte)
        for node in root.named_children
        if _ordinary_function(node)
        for body in _local_edits(node)
    )
    boundaries = chain(((0, 0),), bodies, ((len(source), len(source)),))
    return b"".join(
        chunk
        for (_, left), (right, _) in pairwise(boundaries)
        for chunk in source_chunks("", data=source[left:right])
    )


def _interface(name: str, *, source: bytes) -> Digest:
    return content_digest(_surface(source) if name.endswith(".py") else source)


@final
@record
class AnalysisIdentity:
    context: Digest
    exact: Digest


@final
@record
class AnalysisEnvironment:
    location: str
    version: str
    python: bytes
    mounted: bytes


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
    included = FrozenOrderedSet[str](plan.python_files)
    context = chunks_digest(
        part
        for name, data in chain(
            (
                ("format", b"librarian analysis 4"),
                ("location", environment.location.encode()),
                ("version", environment.version.encode()),
                ("python", TYPED_PYTHON.encode()),
                ("plan", encoded.value.encode()),
                ("environment", environment.python),
                ("dependencies", environment.mounted),
            ),
            (
                ("indexer", str(pin).encode())
                for pin in indexer_pins(plan.commands)
            ),
            (
                (f"setting/{path}", data)
                for path, data in sorted(taken.settings.items())
            ),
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
            for path in plan.python_files
            for part in source_chunks(path, data=taken.sources.get(path))
        ),
    )
    exact = chunks_digest(combined_source_chunks)
    return AnalysisIdentity(context=context, exact=exact)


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
    files: OrderedSequence[PythonSourcePath],
    *,
    taken: BuildSources,
) -> Iterator[tuple[str, bytes]]:
    return (
        (str(name), source)
        for name in files
        if (source := taken.sources.get(name)) is not None
    )


def revision(
    *,
    taken: BuildSources,
    plan: IndexPlan,
    context: Digest,
) -> IndexRevision:
    return IndexRevision(
        context=context,
        interfaces=FrozenOrderedDict(
            (name, _interface(name, source=source))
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


def narrowed(
    plan: IndexPlan,
    *,
    taken: BuildSources,
    recorded: IndexManifest,
) -> IndexPlan | None:
    basis = recorded.revision
    if (
        basis is None
        or recorded.syntax_errors
        or not plan.python_files
        or next(iter(plan.commands), None) not in PYTHON_COMMANDS
        or any(path not in taken.sources for path in plan.python_files)
    ):
        return None
    known = recorded.snapshots()
    changed = FrozenList(
        path
        for path in plan.python_files
        if _changed(path, taken=taken, known=known)
    )
    if (
        not changed
        or any(name not in known for name in plan.python_files)
        or any(
            basis.interfaces.get(name) != _interface(name, source=source)
            for name, source in _sources(changed, taken=taken)
        )
    ):
        return None
    return replace(
        plan, commands=plan.commands[:1], python_files=changed, tsconfig=None
    )


@final
@record
class _Parts:
    fields: FrozenList[IndexField]
    documents: FrozenOrderedDict[str, EncodedDocument]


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


def _valid(item: EncodedDocument, *, source: bytes) -> bool:
    found = document(item.payload)
    return (
        isinstance(found, Ok)
        and found.value.relative_path == item.path
        and not found.value.reports_error
        and found.value.valid_positions(columns(source))
    )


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
        _valid(item, source=source)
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


def updated_meta(
    recorded: IndexManifest,
    *,
    taken: BuildSources,
    data: bytes,
    files: OrderedSequence[PythonSourcePath],
) -> IndexMeta[IndexFile]:
    changed = FrozenOrderedDict(_sources(files, taken=taken))
    updated = FrozenList(
        snapshot(each.path, source=source)
        if (source := changed.get(str(each.path))) is not None
        else each
        for each in recorded.files
    )
    return replace(
        recorded.with_files(updated),
        commit=taken.commit,
        data=content_digest(data),
    )
