from typing import Final
lazy from collections.abc import Iterable

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
lazy from std.collections import (
    OrderedMapping,
    OrderedSequence,
    OrderedSet,
)

from librarian.core import units
from librarian.core.digests import (
    FileDigest,
    Mode,
    TreeId,
    blob_id,
    tree_ids,
)
from librarian.core.edges import Edge, EdgeKind
from librarian.core.holds import Aspect, Read, read_digests
from librarian.core.imports import FileImport
from librarian.core.keys import Snapshot, Version
from librarian.core.probes import NO_NAMES, NO_SCANS, Beside, Listing
from librarian.core.selection import (
    Exactly,
    Graph,
    Under,
    import_graph,
)
from librarian.core.symbols import extract
from librarian.core.tree import ROOT, Segment, file_tree
from librarian.core.units import (
    Check,
    InFile,
    Local,
    Recorded,
    RuleId,
    RuleTool,
    Tool,
    ToolName,
    Unit,
)
from tests.support import (
    PINS,
    entry,
    repo_path,
    symbol,
    tracked_directory,
    tracked_file,
    unit_keys,
)
lazy from librarian.core.probes import Scan
lazy from librarian.core.reaches import UnitKey

APP: Final = "pkg/app.py"
NESTED: Final = "pkg/sub/deep.py"
OTHER: Final = "other/tool.py"
TESTS: Final = "tests/test_app.py"
TEXTS: Final = FrozenOrderedDict(
    ("pyproject.toml", "[project]\nname = 'app'\n"),
    ("pkg/__init__.py", ""),
    (APP, "def run():\n    return 1\n"),
    (NESTED, "VALUE = 2\n"),
    (OTHER, "VALUE = 3\n"),
    (TESTS, "from pkg.app import run\n\n\ndef test_run():\n    run()\n"),
)
NO_REMOVALS: Final = FrozenList[str]()
LINTED: Final = (APP, NESTED, OTHER)
LOCAL: Final = Local()
RUFF_CONFIGS: Final = FrozenOrderedSet(
    Segment("ruff.toml"), Segment(".ruff.toml"), Segment("pyproject.toml")
)


def _check(
    name: str,
    *,
    configs: OrderedSet[Segment] = NO_NAMES,
    scans: Iterable[Scan] = NO_SCANS,
    reach: units.Reach = LOCAL,
) -> Check:
    return Check(
        tool=Tool(
            name=ToolName(name),
            version=Version("1"),
            configs=FrozenOrderedSet.of(configs),
            scans=FrozenList.of(scans),
        ),
        rule=RuleTool(id=RuleId(name)),
        config=FrozenList(),
        reach=reach,
    )


RUFF: Final = _check("ruff", configs=RUFF_CONFIGS)
NAMESPACES: Final = _check(
    "namespaces", scans=FrozenList(Beside(name=Segment("__init__.py")))
)
ISORT: Final = _check("isort", scans=FrozenList(Listing(directory=ROOT)))
PLAIN: Final = _check("plain")
PYTEST: Final = _check("pytest", reach=Recorded())


def _snapshot(
    *added: tuple[str, str],
    removed: OrderedSequence[str] = NO_REMOVALS,
) -> Snapshot:
    texts = FrozenOrderedDict.of_pairs(
        (path, text)
        for path, text in (*TEXTS.items(), *added)
        if path not in removed
    )
    paths = FrozenList.of(map(repo_path, texts))
    tree = file_tree(paths)
    files = FrozenOrderedDict.of_pairs(
        (
            repo_path(path),
            FileDigest(content=blob_id(text.encode()), mode=Mode.REGULAR),
        )
        for path, text in texts.items()
    )
    test, run = symbol(f"{TESTS}::test_run"), symbol(f"{APP}::run")
    imports = import_graph(
        FrozenList.of(
            (FileImport(owner=symbol(f"{TESTS}::<toplevel>"), target=APP),)
            if APP in texts
            else ()
        ),
        tree=tree,
    )
    graph = Graph.of(
        imports,
        symbols=FrozenList.of(
            each
            for path, text in texts.items()
            if path.endswith(".py")
            for each in extract(repo_path(path), source=text.encode()).values()
        ),
        edges=FrozenList(
            Edge(src=test, dst=run, kind=EdgeKind.CALL, path=test.path)
        ),
    )
    return Snapshot(tree=tree, graph=graph, files=files, pins=PINS)


def _lint_keys(
    snapshot: Snapshot,
    check: Check,
) -> OrderedMapping[str, UnitKey]:
    wanted = FrozenOrderedDict.of_pairs(
        (
            path,
            Unit(
                check=check,
                subject=InFile(file=tracked_file(snapshot.tree, path)),
            ),
        )
        for path in LINTED
        if repo_path(path) in snapshot.files
    )
    items_values = FrozenList.of(wanted.values())
    found = unit_keys(items_values, snapshot=snapshot)
    return FrozenOrderedDict.of_pairs(
        (path, entry(found, unit)) for path, unit in wanted.items()
    )


def _relinted(
    check: Check,
    after: Snapshot,
    before: Snapshot | None = None,
) -> OrderedSequence[str]:
    old = _lint_keys(before or _snapshot(), check)
    new = _lint_keys(after, check)
    return FrozenList.of(
        path for path, key in old.items() if key != new.get(path)
    )


def _test_key(snapshot: Snapshot) -> UnitKey:
    test = entry(snapshot.graph.by_id, symbol(f"{TESTS}::test_run"))
    unit = Unit(check=PYTEST, subject=units.TestCase(test=test, case=None))
    return entry(unit_keys((unit,), snapshot=snapshot), unit)


def test_tree_ids_are_gits_tree_ids() -> None:
    files = FrozenOrderedDict(
        (
            repo_path("a.txt"),
            FileDigest(content=blob_id(b"a\n"), mode=Mode.REGULAR),
        ),
        (
            repo_path("bin/run"),
            FileDigest(content=blob_id(b"#!/bin/sh\n"), mode=Mode.EXECUTABLE),
        ),
    )
    assert tree_ids(files) == FrozenOrderedDict(
        (repo_path("bin"), TreeId("6f2c44ec570e49318e3d2f293795575fcf8c1f01")),
        (ROOT, TreeId("aa336a488fb94916b63fe2f2b71b8c199babd05a")),
    )


def test_a_directory_holding_one_file_keys_as_that_file() -> None:
    snapshot = _snapshot()
    read = Read(
        selection=Under(directory=tracked_directory(snapshot.tree, "pkg/sub")),
        aspect=Aspect.BODY,
    )
    alone = Read(
        selection=Exactly(file=tracked_file(snapshot.tree, NESTED)),
        aspect=Aspect.BODY,
    )
    digests = read_digests(FrozenList(read, alone), snapshot=snapshot)
    assert entry(digests, read) == entry(digests, alone)


def test_a_config_file_above_a_file_relints_only_the_files_below_it() -> None:
    added = _snapshot(("pkg/ruff.toml", "line-length = 100\n"))
    assert _relinted(RUFF, added) == (APP, NESTED)
    assert _relinted(PLAIN, added) == ()


def test_a_config_probe_reads_presence_not_content() -> None:
    before = _snapshot(("pkg/ruff.toml", "line-length = 100\n"))
    after = _snapshot(("pkg/ruff.toml", "line-length = 90\n"))
    assert _relinted(RUFF, after, before) == ()


def test_a_module_shadowing_an_import_rekeys_the_test() -> None:
    before = _test_key(_snapshot())
    assert isinstance(before, str)
    assert _test_key(_snapshot(("tests/pkg.py", ""))) != before
    assert _test_key(_snapshot(("tests/pkg/__init__.py", ""))) != before


def test_a_new_file_elsewhere_keeps_the_test_key() -> None:
    before = _test_key(_snapshot())
    assert _test_key(_snapshot(("tests/helpers.py", ""))) == before
    assert _test_key(_snapshot(("other/pkg.py", ""))) == before


def test_a_package_init_beside_a_file_rekeys_the_checks_scanning_for_it() -> (
    None
):
    removed = _snapshot(removed=FrozenList("pkg/__init__.py"))
    assert _relinted(NAMESPACES, removed) == (APP,)
    assert _relinted(PLAIN, removed) == ()
    added = _snapshot(("other/__init__.py", ""))
    assert _relinted(NAMESPACES, added) == (OTHER,)
    assert _relinted(PLAIN, added) == ()


def test_a_listing_scan_reads_names_not_content() -> None:
    assert _relinted(ISORT, _snapshot(("lib/x.py", ""))) == LINTED
    edited = _snapshot((OTHER, "VALUE = 4\n"))
    assert _relinted(ISORT, edited) == (OTHER,)


def test_a_namespace_portion_before_the_import_rekeys_the_test() -> None:
    namespace = FrozenList("pkg/__init__.py")
    before = _test_key(_snapshot(removed=namespace))
    portion = _snapshot(("tests/pkg/data.txt", ""), removed=namespace)
    assert _test_key(portion) != before


def test_a_snapshot_derives_its_directories_from_its_files() -> None:
    snapshot = _snapshot()
    assert repo_path("pkg/sub") in snapshot.trees
    assert snapshot.trees == tree_ids(snapshot.files)
