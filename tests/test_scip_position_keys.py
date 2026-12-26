lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core import units
from librarian.core.indexers import detected
from librarian.core.keys import Snapshot
from librarian.core.scip import IndexMeta
from librarian.core.tree import file_tree
from librarian.shell.infrastructure.graph import GraphStore
from tests import position_index
from tests.position_index import (
    PROBE,
)
from tests.recorded import RecordedRepo, stored
from tests.support import (
    PINS,
    PYTEST,
    entry,
    repo_path,
    symbol,
    unit_keys,
    written,
)
from tests.test_scip import dependencies, dependents


def _key(root: Path, *, prefix: str, value: int) -> str:
    text = position_index.probe(prefix, value)
    plan = detected(FrozenList((PROBE,)), project="probe")
    files = position_index.build(
        root,
        text.encode(),
        plan=plan,
        data=position_index.column_index(15),
    )
    assert isinstance(files.built(), IndexMeta)
    index_view = files.view()
    graph = GraphStore.open(root / "graph.db")
    with graph.updating() as writer:
        _ = writer.load_index(index_view.state.stamp, contents=index_view.load)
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
