lazy from pathlib import Path

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.incremental import refreshed_index
from librarian.core.indexers import (
    BuildSources,
    FailedBuild,
    PythonSourcePath,
    detected,
    given,
)
from tests import position_index
from tests.position_index import (
    PROBE,
)
from tests.scip_fixtures import field_int, index
from tests.support import symbol
from tests.test_scip_edges import DEFINITION, document, edges, occurrence


@pytest.mark.parametrize(
    ("prefix", "column", "encoding"),
    FrozenList((
        ("x", 14, b""),
        ("é", 14, field_int(6, 2)),
        ("🟣", 15, b""),
        ("🟣", 17, field_int(6, 1)),
        ("é🟣", 16, field_int(6, 2)),
        ("é🟣", 15, field_int(6, 3)),
    )),
)
def test_a_reference_binds_to_the_definition_after_the_prefix(
    prefix: str,
    column: int,
    encoding: bytes,
) -> None:
    source = position_index.probe(prefix, 7).encode()
    (edge,) = edges(
        position_index.column_index(column, encoding),
        FrozenOrderedDict(((PROBE, source),)),
    )
    assert edge.dst == symbol("test_probe.py::expected")


@pytest.mark.parametrize("encoding", FrozenList((b"", field_int(6, 25))))
def test_ambiguous_or_unsupported_columns_cannot_publish_an_index(
    tmp_path: Path,
    encoding: bytes,
) -> None:
    files = position_index.build(
        tmp_path,
        position_index.probe("🟣", 7).encode(),
        plan=given(("custom",), project="probe"),
        data=position_index.column_index(15, encoding),
    )
    assert isinstance(files.last_build(), FailedBuild)
    assert files.built() is None


@pytest.mark.parametrize(
    ("column", "encoding"),
    FrozenList(((11, 2), (11, 1), (13, 1))),
)
def test_a_column_inside_a_character_cannot_supply_a_binding(
    tmp_path: Path,
    column: int,
    encoding: int,
) -> None:
    plan = detected(FrozenList((PROBE,)), project="probe")
    data = position_index.column_index(column, field_int(6, encoding))
    files = position_index.build(
        tmp_path,
        position_index.probe("🟣", 7).encode(),
        plan=plan,
        data=data,
    )
    assert isinstance(files.last_build(), FailedBuild)


def test_a_retained_source_cannot_validate_new_incorrect_columns(
    tmp_path: Path,
) -> None:
    source = position_index.probe("🟣", 7).encode()
    encoding = field_int(6, 2)
    original = position_index.build(
        tmp_path,
        source,
        plan=given(("first",), project="probe"),
        data=position_index.column_index(15, encoding),
    ).built()
    assert original is not None
    changed = position_index.build(
        tmp_path,
        source,
        plan=given(("second",), project="probe"),
        data=position_index.column_index(11, encoding),
    )
    assert isinstance(changed.last_build(), FailedBuild)
    assert changed.built() == original


def test_an_index_cannot_claim_utf16_positions_in_undecodable_source(
    tmp_path: Path,
) -> None:
    plan = detected(FrozenList((PROBE,)), project="probe")
    data = position_index.column_index(14, field_int(6, 2))
    files = position_index.build(
        tmp_path,
        position_index.probe("é", 7).encode("latin-1"),
        plan=plan,
        data=data,
    )
    assert isinstance(files.last_build(), FailedBuild)


def test_an_incremental_update_checks_columns_against_the_new_source() -> None:
    taken = BuildSources(
        commit=None,
        sources=FrozenOrderedDict((
            (PROBE, position_index.probe("🟣", 8).encode()),
        )),
    )
    files = FrozenList((PythonSourcePath(PROBE),))
    original = position_index.column_index(14)
    assert (
        refreshed_index(
            original,
            output=position_index.column_index(11),
            files=files,
            taken=taken,
        )
        is None
    )
    updated = refreshed_index(
        original,
        output=position_index.column_index(15),
        files=files,
        taken=taken,
    )
    assert updated is not None
    assert updated.data == position_index.column_index(15)
    (parsed,) = updated.decoded
    assert parsed.document.relative_path == PROBE


def test_both_ends_of_an_implicit_constructor_call_use_byte_columns() -> None:
    source = 'class C:\n    def __init__(self): pass\n\ndef f():\n    return "🟣", C()\n'
    source_document = document(
        "a.py",
        occurrence("py a/C#", 0, 6, 7, DEFINITION),
        occurrence("py a/C#__init__().", 1, 8, 16, DEFINITION),
        occurrence("py a/C#", 4, 17, 18),
        infos=field_int(6, 2),
    )
    data = index(source_document)
    found = edges(data, FrozenOrderedDict((("a.py", source.encode()),)))
    assert symbol("a.py::C.__init__") in FrozenOrderedSet(
        edge.dst for edge in found
    )
