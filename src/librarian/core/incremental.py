from dataclasses import replace
from itertools import chain, pairwise
from typing import Final, assert_never, final
lazy from collections.abc import Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
from std.result import Err, Ok, catching
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet
lazy from tree_sitter import Node

from librarian.core.digests import (
    Digest,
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
)
from librarian.core.languages import PYTHON, parse, preorder
from librarian.core.scip import (
    EncodedDocument,
    IndexMeta,
    IndexRevision,
    document,
    index_fields,
    snapshot,
)
lazy from librarian.core.indexers import BuildSources
lazy from librarian.core.scip import IndexField, Snapshot

PYTHON_COMMANDS: Final = FrozenOrderedSet(
    command_for(
        PYTHON_INDEXER, has_tsconfig=TsconfigPresence.PRESENT, has_uv_lock=lock
    )
    for lock in UvLockPresence
)
LOCAL_EXPRESSIONS: Final = FrozenOrderedSet((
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


def _ordinary_function(node: Node) -> bool:
    name = node.child_by_field_name(PYTHON.name_field)
    return (
        node.type in PYTHON.function_types
        and not node.has_error
        and node.child_by_field_name("return_type") is not None
        and name is not None
        and not (name.text or b"").startswith(b"__")
    )


def _single_return(node: Node) -> Node | None:
    body = node.child_by_field_name(PYTHON.body_field)
    if body is None or body.start_point.row != body.end_point.row:
        return None
    match body.named_children:
        case [value] if value.type == "return_statement" and all(
            part.type in LOCAL_EXPRESSIONS
            for part in preorder(value)
            if part.is_named
        ):
            return value
        case _:
            return None


def _surface(source: bytes) -> bytes:
    root = parse(PYTHON, source=source).root_node
    bodies = (
        (body.start_byte, body.end_byte)
        for node in root.named_children
        if _ordinary_function(node)
        and (body := _single_return(node)) is not None
    )
    boundaries = chain(((0, 0),), bodies, ((len(source), len(source)),))
    return b"".join(
        chunk
        for (_, left), (right, _) in pairwise(boundaries)
        for chunk in source_chunks("", data=source[left:right])
    )


def _interface(name: str, *, source: bytes) -> Digest:
    return content_digest(_surface(source) if name.endswith(".py") else source)


def index_context(
    plan: IndexPlan,
    *,
    taken: BuildSources,
    location: str,
    version: str,
    mounted: bytes,
) -> Digest | None:
    if (
        not plan.python_files
        or next(iter(plan.commands), None) not in PYTHON_COMMANDS
        or any(path not in taken.sources for path in plan.python_files)
    ):
        return None
    identity = FrozenList((
        location,
        version,
        TYPED_PYTHON,
        plan.project,
        plan.environment or "",
        *plan.setup,
        *plan.commands,
        *plan.python_files,
    ))
    included = FrozenOrderedSet[str](plan.python_files)
    return chunks_digest(
        chain(
            source_chunks("dependencies", data=mounted),
            (
                part
                for name in identity
                for part in source_chunks(name, data=None)
            ),
            (
                part
                for name, data in chain(
                    taken.settings.items(),
                    (
                        (key, value)
                        for key, value in taken.sources.items()
                        if key not in included
                    ),
                )
                for part in source_chunks(name, data=data)
            ),
        )
    )


def _sources(
    files: OrderedSequence[PythonSourcePath], *, taken: BuildSources
) -> Iterator[tuple[str, bytes]]:
    return (
        (str(name), source)
        for name in files
        if (source := taken.sources.get(name)) is not None
    )


def revision(
    data: bytes, *, taken: BuildSources, plan: IndexPlan, context: Digest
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
        data=content_digest(data),
    )


def _changed(
    path: str, *, taken: BuildSources, known: OrderedMapping[str, Snapshot]
) -> bool:
    before = known.get(path)
    source = taken.sources.get(path)
    return (
        before is not None
        and source is not None
        and before.hash != blob_id(source)
    )


def narrowed(
    plan: IndexPlan, *, taken: BuildSources, recorded: IndexMeta
) -> IndexPlan | None:
    basis = recorded.revision
    if basis is None or recorded.syntax_errors:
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
    documents: FrozenOrderedDict[bytes, EncodedDocument]


def _parts(data: bytes) -> _Parts | None:
    match found := index_fields(data):
        case Err():
            return None
        case Ok(fields):
            documents = FrozenList(
                item for item in fields if isinstance(item, EncodedDocument)
            )
            named = FrozenOrderedDict((item.path, item) for item in documents)
            if len(named) != len(documents):
                return None
            return _Parts(fields=fields, documents=named)
        case _:
            assert_never(found)


@catching(UnicodeDecodeError)
def _valid(item: EncodedDocument) -> bool:
    found = document(item.payload)
    return (
        isinstance(found, Ok)
        and found.value.relative_path.encode() == item.path
        and not found.value.reports_error
    )


def _matches(
    partial: _Parts, *, original: _Parts, changed: OrderedSet[bytes]
) -> bool:
    return all(
        path in partial.documents and path in original.documents
        for path in changed
    ) and all(
        _valid(item) == Ok(True)
        if path in changed
        else original.documents.get(path) == item
        for path, item in partial.documents.items()
    )


def refreshed_index(
    data: bytes, *, output: bytes, files: OrderedSequence[PythonSourcePath]
) -> bytes | None:
    changed = FrozenOrderedSet(path.encode() for path in files)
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
    recorded: IndexMeta,
    *,
    taken: BuildSources,
    data: bytes,
    files: OrderedSequence[PythonSourcePath],
) -> IndexMeta:
    changed = FrozenOrderedDict(_sources(files, taken=taken))
    return replace(
        recorded,
        commit=taken.commit,
        files=FrozenList(
            snapshot(each.path, source=source)
            if (source := changed.get(str(each.path))) is not None
            else each
            for each in recorded.files
        ),
        revision=replace(recorded.revision, data=content_digest(data))
        if recorded.revision is not None
        else None,
    )
