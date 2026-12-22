from typing import Final
lazy from pathlib import Path

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core import units
from librarian.core.incremental import refreshed_index
from librarian.core.indexers import (
    BuildSources,
    FailedBuild,
    IndexPlan,
    PythonSourcePath,
    detected,
    given,
)
from librarian.core.keys import Snapshot
from librarian.core.scip import IndexMeta
from librarian.core.tree import file_tree
from librarian.shell.infrastructure.graph import GraphStore
from librarian.shell.infrastructure.index import IndexFiles
from tests.fakes import RecordedIndex
from tests.recorded import RecordedRepo, stored
from tests.scip_fixtures import field_int, index
from tests.support import PINS, entry, repo_path, symbol, unit_keys, written
from tests.test_data_keys import PYTEST
from tests.test_scip import dependencies, dependents
from tests.test_scip_edges import DEFINITION, document, edges, occurrence

PROBE: Final = "test_probe.py"
EXPECTED: Final = "scip-python python probe 1 test_probe/expected."
TEST: Final = "scip-python python probe 1 test_probe/test_value()."


def _index(column: int, encoding: bytes = b"") -> bytes:
    return index(
        document(
            PROBE,
            occurrence(EXPECTED, 0, column, column + 8, DEFINITION),
            occurrence(TEST, 2, 4, 14, DEFINITION),
            occurrence(EXPECTED, 3, 11, 19),
            infos=encoding,
        )
    )


def _probe(prefix: str, value: int) -> str:
    return f'prefix = "{prefix}"; expected = {value}\n\ndef test_value():\n    assert expected == 7\n'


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
    source = _probe(prefix, 7).encode()
    (edge,) = edges(
        _index(column, encoding), FrozenOrderedDict(((PROBE, source),))
    )
    assert edge.dst == symbol("test_probe.py::expected")


def _build(
    root: Path,
    source: bytes,
    *,
    plan: IndexPlan,
    data: bytes,
) -> IndexFiles:
    root.mkdir(exist_ok=True)
    _ = (root / PROBE).write_bytes(source)

    def taken() -> BuildSources:
        return BuildSources(
            commit=None, sources=FrozenOrderedDict(((PROBE, source),))
        )

    files = IndexFiles.beside(root / "graph.db", override=None, cache=root)
    _ = files.build(
        root, plan=plan, indexer=RecordedIndex(data=data), snapshot=taken
    )
    return files


@pytest.mark.parametrize("encoding", FrozenList((b"", field_int(6, 25))))
def test_ambiguous_or_unsupported_columns_cannot_publish_an_index(
    tmp_path: Path,
    encoding: bytes,
) -> None:
    files = _build(
        tmp_path,
        _probe("🟣", 7).encode(),
        plan=given(("custom",), project="probe"),
        data=_index(15, encoding),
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
    files = _build(
        tmp_path,
        _probe("🟣", 7).encode(),
        plan=detected(FrozenList((PROBE,)), project="probe"),
        data=_index(column, field_int(6, encoding)),
    )
    assert isinstance(files.last_build(), FailedBuild)


def test_an_index_cannot_claim_utf16_positions_in_undecodable_source(
    tmp_path: Path,
) -> None:
    files = _build(
        tmp_path,
        _probe("é", 7).encode("latin-1"),
        plan=detected(FrozenList((PROBE,)), project="probe"),
        data=_index(14, field_int(6, 2)),
    )
    assert isinstance(files.last_build(), FailedBuild)


def test_an_incremental_update_checks_columns_against_the_new_source() -> None:
    taken = BuildSources(
        commit=None,
        sources=FrozenOrderedDict(((PROBE, _probe("🟣", 8).encode()),)),
    )
    files = FrozenList((PythonSourcePath(PROBE),))
    original = _index(14)
    assert (
        refreshed_index(original, output=_index(11), files=files, taken=taken)
        is None
    )
    assert refreshed_index(
        original, output=_index(15), files=files, taken=taken
    ) == _index(15)


def _key(root: Path, *, prefix: str, value: int) -> str:
    text = _probe(prefix, value)
    files = _build(
        root,
        text.encode(),
        plan=detected(FrozenList((PROBE,)), project="probe"),
        data=_index(15),
    )
    assert isinstance(files.built(), IndexMeta)
    index_view = files.view()
    graph = GraphStore.open(root / "graph.db")
    _ = graph.load_index(index_view.stamp, contents=index_view.load)
    _ = stored(
        graph, FrozenOrderedDict(((PROBE, text.encode()),)), mtime_ns=value
    )
    reopened = GraphStore.open(root / "graph.db")
    caller = symbol("test_probe.py::test_value")
    target = symbol("test_probe.py::expected")
    assert dependencies(reopened, caller) == FrozenOrderedSet((target,))
    assert dependents(reopened, target) == FrozenOrderedSet((caller,))
    return _test_key(reopened, text=text)


def _test_key(reopened: GraphStore, *, text: str) -> str:
    path = repo_path(PROBE)
    tree = file_tree(FrozenList((path,)))
    view = RecordedRepo(graph=reopened, tree=tree).graph_of()
    snapshot = Snapshot(
        tree=tree,
        graph=view,
        files=FrozenOrderedDict(((path, written(text)),)),
        pins=PINS,
    )
    test = entry(view.by_id, symbol("test_probe.py::test_value"))
    unit = units.Unit(
        check=PYTEST, subject=units.TestCase(test=test, case=None)
    )
    key = entry(unit_keys((unit,), snapshot=snapshot), unit)
    assert isinstance(key, str)
    return key


def test_a_changed_assignment_after_an_astral_character_rekeys_its_test(
    tmp_path: Path,
) -> None:
    database = tmp_path / "working"
    passing = _key(database, prefix="🟣", value=7)
    failing = _key(database, prefix="🟣", value=8)
    assert passing != failing
    assert failing == _key(tmp_path / "clean", prefix="🟣", value=8)
    assert failing == _key(database, prefix="ab", value=8)


def test_both_ends_of_an_implicit_constructor_call_use_byte_columns() -> None:
    source = 'class C:\n    def __init__(self): pass\n\ndef f():\n    return "🟣", C()\n'
    data = index(
        document(
            "a.py",
            occurrence("py a/C#", 0, 6, 7, DEFINITION),
            occurrence("py a/C#__init__().", 1, 8, 16, DEFINITION),
            occurrence("py a/C#", 4, 17, 18),
            infos=field_int(6, 2),
        )
    )
    found = edges(data, FrozenOrderedDict((("a.py", source.encode()),)))
    assert symbol("a.py::C.__init__") in FrozenOrderedSet(
        edge.dst for edge in found
    )
