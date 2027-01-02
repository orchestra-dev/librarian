import pytest
from std.collections import FrozenList, FrozenOrderedDict
from std.result import Err

from librarian.core.incremental import PatchedIndex, refreshed_index
from librarian.core.indexers import BuildSources, PythonSourcePath
from librarian.core.scip import (
    Document,
    Implementation,
    Occurrence,
    ScipPath,
    decode_index,
    document,
    indexable,
    syntax_errors,
)
from librarian.core.symbols import Position
from librarian.shell.infrastructure.index.store import unwrapped
from tests.scip_fixtures import (
    Range,
    doc,
    field_bytes,
    field_int,
    index,
    occ,
    varint,
)


def _occurrence(data: bytes) -> Occurrence:
    source_document = document(field_bytes(2, data))
    [found] = unwrapped(source_document).occurrences
    return found


def test_an_empty_occurrence_has_no_symbol_roles_or_range() -> None:
    assert _occurrence(b"") == Occurrence(
        symbol="",
        roles=0,
        start=Position(line=1, column=0),
        end=Position(line=1, column=0),
    )


def test_the_last_symbol_and_roles_win() -> None:
    data = (
        field_bytes(2, b"first")
        + field_bytes(2, b"last")
        + field_int(3, 1)
        + field_int(3, 6)
    )
    found = _occurrence(data)
    assert (found.symbol, found.roles) == ("last", 6)
    assert not found.is_definition
    assert found.is_import


def test_roles_mark_a_definition_apart_from_an_import() -> None:
    found = _occurrence(field_int(3, 1))
    assert found.is_definition
    assert not found.is_import


def test_a_packed_range_on_one_line() -> None:
    found = _occurrence(field_bytes(1, varint(4) + varint(2) + varint(9)))
    assert (found.start, found.end) == (
        Position(line=5, column=2),
        Position(line=5, column=9),
    )


def test_a_packed_range_over_lines() -> None:
    data = field_bytes(1, varint(4) + varint(2) + varint(6) + varint(1))
    found = _occurrence(data)
    assert (found.start, found.end) == (
        Position(line=5, column=2),
        Position(line=7, column=1),
    )


def test_a_numeric_range_of_loose_ints() -> None:
    data = field_int(1, 4) + field_int(1, 2) + field_int(1, 9)
    found = _occurrence(data)
    assert (found.start, found.end) == (
        Position(line=5, column=2),
        Position(line=5, column=9),
    )


@pytest.mark.parametrize(
    "data",
    FrozenList(
        field_bytes(1, varint(4) + varint(2)) + field_int(1, 9),
        field_int(1, 4) + field_bytes(1, varint(2) + varint(9)),
    ),
)
def test_a_numeric_range_keeps_packed_and_loose_values_in_order(
    data: bytes,
) -> None:
    found = _occurrence(data)
    assert (found.start, found.end) == (
        Position(line=5, column=2),
        Position(line=5, column=9),
    )


def test_a_numeric_range_reads_negative_int32() -> None:
    data = field_bytes(1, varint(4) + varint(2) + varint(-1))
    assert _occurrence(data).end == Position(line=5, column=-1)


def test_loose_range_ints_are_int32() -> None:
    data = field_int(1, 4) + field_int(1, 2) + field_int(1, (1 << 32) + 9)
    assert _occurrence(data).end == Position(line=5, column=9)


def test_a_range_of_the_wrong_length_is_the_file_start() -> None:
    found = _occurrence(field_bytes(1, varint(4) + varint(2)))
    assert (found.start, found.end) == (
        Position(line=1, column=0),
        Position(line=1, column=0),
    )


def single_line(line: int, start: int, end: int) -> bytes:
    return field_bytes(
        8, field_int(1, line) + field_int(2, start) + field_int(3, end)
    )


def multi_line(line: int, start: int, end_line: int, end: int) -> bytes:
    return field_bytes(
        9,
        field_int(1, line)
        + field_int(2, start)
        + field_int(3, end_line)
        + field_int(4, end),
    )


def test_a_typed_single_line_range() -> None:
    found = _occurrence(single_line(4, 2, 9))
    assert (found.start, found.end) == (
        Position(line=5, column=2),
        Position(line=5, column=9),
    )


def test_a_typed_single_line_range_reads_fields_by_number() -> None:
    data = field_bytes(
        8, field_int(3, 9) + field_int(2, 2) + field_int(1, 4) + field_int(4, 1)
    )
    found = _occurrence(data)
    assert (found.start, found.end) == (
        Position(line=5, column=2),
        Position(line=5, column=9),
    )


def test_a_typed_range_defaults_missing_fields_to_zero() -> None:
    field = field_bytes(8, field_int(3, 9))
    found = _occurrence(field)
    assert (found.start, found.end) == (
        Position(line=1, column=0),
        Position(line=1, column=9),
    )


def test_a_typed_multi_line_range() -> None:
    found = _occurrence(multi_line(4, 2, 6, 1))
    assert (found.start, found.end) == (
        Position(line=5, column=2),
        Position(line=7, column=1),
    )


def test_a_typed_multi_line_range_wins_over_single_and_numeric() -> None:
    data = (
        multi_line(4, 2, 6, 1)
        + single_line(10, 0, 3)
        + field_bytes(1, varint(20) + varint(0) + varint(1))
    )
    found = _occurrence(data)
    assert (found.start, found.end) == (
        Position(line=5, column=2),
        Position(line=7, column=1),
    )


def test_a_typed_single_line_range_wins_over_numeric() -> None:
    data = single_line(4, 2, 9) + field_bytes(
        1, varint(20) + varint(0) + varint(1)
    )
    found = _occurrence(data)
    assert (found.start, found.end) == (
        Position(line=5, column=2),
        Position(line=5, column=9),
    )


def test_the_last_typed_range_wins() -> None:
    found = _occurrence(single_line(1, 1, 1) + single_line(4, 2, 9))
    assert (found.start, found.end) == (
        Position(line=5, column=2),
        Position(line=5, column=9),
    )
    spanning = _occurrence(multi_line(1, 1, 1, 1) + multi_line(4, 2, 6, 1))
    assert (spanning.start, spanning.end) == (
        Position(line=5, column=2),
        Position(line=7, column=1),
    )


def relationship(symbol: bytes | None, implementation: int | None) -> bytes:
    return (field_bytes(1, symbol) if symbol is not None else b"") + (
        field_int(3, implementation) if implementation is not None else b""
    )


def info(symbol: bytes, *relationships: bytes) -> bytes:
    return field_bytes(1, symbol) + b"".join(
        field_bytes(4, found) for found in relationships
    )


def test_a_document_reads_path_occurrences_and_implementations() -> None:
    details = info(
        b"impl",
        relationship(b"base", 1),
        relationship(b"ref", 0),
        relationship(b"loose", None),
        relationship(None, 1),
        relationship(b"other", 1),
    )
    input_details = info(b"second", relationship(b"third", 1))
    data = (
        field_bytes(1, b"old.py")
        + field_bytes(1, b"a.py")
        + field_bytes(2, field_bytes(2, b"x"))
        + field_bytes(2, field_bytes(2, b"y"))
        + field_bytes(
            3,
            details,
        )
        + field_bytes(3, input_details)
    )
    empty = Position(line=1, column=0)
    assert unwrapped(document(data)) == Document(
        relative_path=ScipPath("a.py"),
        occurrences=FrozenList(
            Occurrence(symbol="x", roles=0, start=empty, end=empty),
            Occurrence(symbol="y", roles=0, start=empty, end=empty),
        ),
        implementations=FrozenList(
            Implementation(implementer="impl", implemented="base"),
            Implementation(implementer="impl", implemented="other"),
            Implementation(implementer="second", implemented="third"),
        ),
    )


def test_an_implementation_of_an_empty_symbol_is_kept() -> None:
    details = info(b"impl", relationship(b"", 1))
    data = field_bytes(3, details)
    assert unwrapped(document(data)).implementations == FrozenList(
        Implementation(implementer="impl", implemented="")
    )


def test_an_index_reads_only_its_documents() -> None:
    data = (
        field_bytes(1, field_bytes(1, b"meta.py"))
        + field_bytes(2, field_bytes(1, b"a.py"))
        + field_bytes(3, field_bytes(1, b"external.py"))
        + field_bytes(2, field_bytes(1, b"b.rs"))
    )
    assert [found.relative_path for found in unwrapped(decode_index(data))] == [
        "a.py",
        "b.rs",
    ]


def _diagnosed(*severities: int) -> bytes:
    return b"".join(
        field_bytes(6, field_int(1, severity) + field_bytes(3, b"Expected"))
        for severity in severities
    )


def test_an_occurrence_with_an_error_diagnostic_reports_an_error() -> None:
    assert _occurrence(_diagnosed(2, 1)).reports_error
    assert not _occurrence(_diagnosed(2, 3)).reports_error
    assert not _occurrence(field_bytes(2, b"x")).reports_error


def test_syntax_errors_name_the_documents_that_report_an_error() -> None:
    clean = doc("clean.py", field_bytes(2, b"x"))
    broken = doc("broken.py", field_bytes(2, b"x"), _diagnosed(1))
    warned = doc("warned.py", _diagnosed(2))
    decoded = decode_index(
        index(
            clean,
            broken,
            warned,
        )
    )
    documents = unwrapped(decoded)
    assert [str(path) for path in syntax_errors(documents)] == ["broken.py"]


def test_indexable_keeps_documents_in_known_languages() -> None:
    documents = FrozenList.of(
        Document(
            relative_path=ScipPath(path),
            occurrences=FrozenList(),
            implementations=FrozenList(),
        )
        for path in ("a.py", "notes.txt", "b.rs")
    )
    assert indexable(documents) == FrozenList("a.py", "b.rs")


@pytest.mark.parametrize(
    "data",
    FrozenList(
        doc("file.py")[:-1],
        field_int(2, 1),
        doc("file.py", field_bytes(1, b"\x80")),
        doc("file.py", field_bytes(2, b"\xff")),
        field_bytes(2, field_bytes(1, b"\xff")),
    ),
)
def test_invalid_scip_cannot_be_published_as_an_empty_index(
    data: bytes,
) -> None:
    assert isinstance(decode_index(data), Err)


def test_a_patch_decodes_only_the_changed_documents() -> None:
    prefix = field_bytes(1, b"metadata") + field_int(17, 123)
    untouched = doc("other.py", field_bytes(1, b"\x80"))
    suffix = field_bytes(3, b"external") + field_bytes(18, b"unknown")
    path = field_bytes(1, b"changed.py")
    before = field_bytes(2, field_int(6, 1) + path)
    after = field_bytes(2, field_int(6, 1) + path + field_bytes(15, b"extra"))
    taken = BuildSources(
        commit=None,
        sources=FrozenOrderedDict(("changed.py", b"x = 1")),
    )
    patch = refreshed_index(
        prefix + untouched + before + suffix,
        output=index(after),
        files=FrozenList(PythonSourcePath("changed.py")),
        taken=taken,
    )
    assert patch is not None
    assert patch.data == prefix + untouched + after + suffix
    [changed] = patch.decoded
    assert changed.document.relative_path == "changed.py"


def _patched(extra: bytes) -> PatchedIndex | None:
    other = field_bytes(1, b"other.py")
    changed = doc("changed.py")
    stored = field_bytes(2, other)
    moved = field_bytes(2, other + extra)
    before = index(stored, changed)
    after = index(moved, changed)
    return refreshed_index(
        before,
        output=after,
        files=FrozenList(PythonSourcePath("changed.py")),
        taken=BuildSources(
            commit=None,
            sources=FrozenOrderedDict(("changed.py", b"x = 1")),
        ),
    )


def test_a_patch_is_refused_when_another_file_resolves_differently() -> None:
    moved = occ("local 0", Range(line=0, start=0, end=1))
    assert _patched(field_bytes(2, moved)) is None


def test_a_patch_ignores_hover_text_that_moved_to_another_file() -> None:
    assert _patched(field_bytes(15, b"hover text")) is not None


def test_a_patch_requires_source_bytes_for_every_requested_file() -> None:
    files = FrozenList(
        PythonSourcePath("changed.py"), PythonSourcePath("missing.py")
    )
    original = index(doc("changed.py"), doc("missing.py"))
    output = index(doc("changed.py"))
    taken = BuildSources(
        commit=None,
        sources=FrozenOrderedDict(("changed.py", b"x = 1")),
    )
    assert (
        refreshed_index(
            original,
            output=output,
            files=files,
            taken=taken,
        )
        is None
    )
