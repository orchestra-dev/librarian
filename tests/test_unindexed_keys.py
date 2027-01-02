from functools import partial
from typing import Final
lazy from collections.abc import Iterator
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
lazy from std.collections import OrderedMapping

from librarian.core.keys import Snapshot, Version, without_names
from librarian.core.reaches import Unindexed
from librarian.core.tree import File, RepoPath, Role, file_tree, parse_path
from librarian.core.units import (
    Check,
    Composed,
    EveryMutation,
    InFile,
    Interface,
    Local,
    Mutant,
    NamedTest,
    Recorded,
    RuleId,
    RuleTool,
    Tool,
    ToolName,
    Unit,
)
from librarian.shell.infrastructure.graph import GraphStore, updating
from tests.examples import billing_files
from tests.recorded import (
    RECORDED_STAMP,
    RecordedRepo,
    recorded_contents,
    repo_sources,
    stored,
)
from tests.support import PINS, repo_path, unit_keys, written
lazy from librarian.core.reaches import UnitKey
lazy from librarian.core.units import Reach

CALLER: Final = "invoice.rs"
SAME_NAMED: Final = "elsewhere.rs"
CALLING: Final = FrozenOrderedDict((
    CALLER,
    b"pub fn report() -> i32 {\n    total()\n}\n",
))
ADDED: Final = FrozenOrderedDict((
    SAME_NAMED,
    b"pub fn total() -> i32 {\n    1\n}\n",
))


def _check(name: str, reach: Reach) -> Check:
    return Check(
        tool=Tool(name=ToolName(name), version=Version("1")),
        rule=RuleTool(id=RuleId(name)),
        config=FrozenList(),
        reach=reach,
    )


LOCAL: Final = _check("local", Local())
INTERFACE: Final = _check("interface", Interface())
PYTEST: Final = _check("pytest", Recorded())
MUTMUT: Final = _check("mutmut", Composed(by=PYTEST))


def _file_units(file: File, *, snapshot: Snapshot) -> Iterator[Unit]:
    yield Unit(check=LOCAL, subject=InFile(file=file))
    yield Unit(check=INTERFACE, subject=InFile(file=file))
    match file.role:
        case Role.TEST:
            yield Unit(check=PYTEST, subject=NamedTest(file=file, name="*"))
        case Role.SOURCE:
            for symbol in snapshot.graph.defines.get(file.path, ()):
                yield Unit(
                    check=MUTMUT,
                    subject=Mutant(symbol=symbol, mutation=EveryMutation()),
                )
        case _:
            pass


def _snapshot(db: Path, sources: OrderedMapping[str, bytes]) -> Snapshot:
    graph = GraphStore.open(db)
    contents = partial(recorded_contents, billing_files(), sources)
    with updating(graph) as writer:
        _ = writer.load_index(
            RECORDED_STAMP,
            contents=contents,
        )
    _ = stored(graph, sources)
    tree = file_tree(
        FrozenList.of(
            path
            for text in sources
            if isinstance(path := parse_path(text), RepoPath)
        )
    )
    return without_names(
        Snapshot(
            tree=tree,
            files=FrozenOrderedDict.of_pairs(
                (repo_path(path), written(data.decode()))
                for path, data in sources.items()
            ),
            pins=PINS,
            graph=RecordedRepo(graph=graph, tree=tree).graph_of(),
        )
    )


def _keys(
    db: Path,
    sources: OrderedMapping[str, bytes],
) -> FrozenOrderedDict[Unit, UnitKey]:
    snapshot = _snapshot(db, sources)
    return unit_keys(
        FrozenList.of(
            unit
            for node in snapshot.tree.nodes.values()
            if isinstance(node, File)
            for unit in _file_units(node, snapshot=snapshot)
        ),
        snapshot=snapshot,
    )


def test_a_same_named_symbol_changes_no_key_outside_its_file(
    tmp_path: Path,
) -> None:
    sources = FrozenOrderedDict(
        *repo_sources(billing_files()).items(), *CALLING.items()
    )
    before = _keys(tmp_path / "before.db", sources)
    after = _keys(
        tmp_path / "after.db",
        FrozenOrderedDict(*sources.items(), *ADDED.items()),
    )
    assert (
        FrozenOrderedDict.of_pairs(
            (unit, key) for unit, key in after.items() if unit in before
        )
        == before
    )


def test_a_file_without_an_index_leaves_its_interface_unkeyable(
    tmp_path: Path,
) -> None:
    sources = FrozenOrderedDict(
        *repo_sources(billing_files()).items(), *CALLING.items()
    )
    snapshot = _snapshot(tmp_path / "graph.db", sources)
    file = snapshot.tree.file(repo_path(CALLER))
    assert isinstance(file, File)
    assert unit_keys(
        (Unit(check=INTERFACE, subject=InFile(file=file)),), snapshot=snapshot
    ) == FrozenOrderedDict((
        Unit(check=INTERFACE, subject=InFile(file=file)),
        Unindexed(path=repo_path(CALLER)),
    ))


def test_units_keyed_together_match_each_unit_keyed_alone(
    tmp_path: Path,
) -> None:
    sources = FrozenOrderedDict(
        *repo_sources(billing_files()).items(), *CALLING.items()
    )
    snapshot = _snapshot(tmp_path / "graph.db", sources)
    units = FrozenList.of(
        unit
        for node in snapshot.tree.nodes.values()
        if isinstance(node, File)
        for unit in _file_units(node, snapshot=snapshot)
    )
    together = unit_keys(units, snapshot=snapshot)
    alone = FrozenOrderedDict.of_pairs(
        (unit, unit_keys((unit,), snapshot=snapshot).get(unit))
        for unit in units
    )
    assert Unindexed(path=repo_path(CALLER)) in together.values()
    assert together == alone


def test_a_rust_file_in_the_index_has_an_interface_key(tmp_path: Path) -> None:
    sources = FrozenOrderedDict(
        *repo_sources(billing_files()).items(), *CALLING.items()
    )
    snapshot = _snapshot(tmp_path / "graph.db", sources)
    path = repo_path(CALLER)
    file = snapshot.tree.file(path)
    assert isinstance(file, File)
    indexed = amend(
        snapshot, to(Snapshot, indexed_sources=FrozenOrderedSet(path))
    )
    unit = Unit(check=INTERFACE, subject=InFile(file=file))
    assert isinstance(unit_keys((unit,), snapshot=indexed).get(unit), str)
