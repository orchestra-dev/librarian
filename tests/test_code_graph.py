from typing import Final

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
)

from librarian.core.code_graph import (
    CodeGraph,
    GraphLink,
    GraphNode,
    GraphNodeId,
    Level,
    code_graph,
    cycles,
)
from librarian.core.codemap import (
    MapData,
    MapFile,
    MapPackage,
    MapRelationship,
    MapRole,
    MapSymbol,
    MapSymbolId,
)
from librarian.core.measures import BUILT_IN, LINES, TOKENS, Counts
from librarian.core.profiles import (
    CODE,
    DATA,
    DEFAULT_PROFILE,
    TESTS,
    Glob,
    Profile,
    Scale,
)

SIZE: Final = Profile(
    scales=FrozenOrderedDict.of({
        "size": Scale(
            measures=FrozenOrderedDict.of({TOKENS: 1.0}),
            categories=FrozenOrderedDict.of({TESTS: 0.5}),
        )
    })
)


def _symbol(
    text: str,
    *,
    kind: str = "function",
    role: MapRole = MapRole.CODE,
) -> MapSymbol:
    file, _, name = text.partition("::")
    return MapSymbol(
        id=MapSymbolId(text),
        name=name,
        file=MapFile(file),
        kind=kind,
        role=role,
    )


def _uses(
    consumer: str,
    used: str,
    *,
    evidence: str = "scip · call",
    resolution: str = "resolved",
) -> MapRelationship:
    return MapRelationship(
        consumer=consumer,
        input=used,
        kind="symbol",
        aspect="body",
        evidence=evidence,
        resolution=resolution,
    )


def _tokens(amount: int) -> Counts:
    return FrozenOrderedDict.of({TOKENS: amount})


RUN: Final = "app/src/run.py::run"
STEP: Final = "app/src/run.py::step"
LOAD: Final = "lib/load.py::load"
SAVE: Final = "lib/save.py::save"
CHECK: Final = "tests/test_run.py::test_run"
MOUNTED: Final = "@deps/six.py::b"
DATA_MAP: Final = MapData(
    groups=FrozenList(),
    symbols=FrozenList((
        _symbol(SAVE),
        _symbol(RUN),
        _symbol(STEP, kind="class"),
        _symbol(LOAD),
        _symbol(CHECK, role=MapRole.TEST_CANDIDATE),
        _symbol(MOUNTED),
    )),
    changes=FrozenList(),
    tests=FrozenList(),
    relationships=FrozenList((
        _uses(RUN, STEP),
        _uses(RUN, LOAD),
        _uses(RUN, LOAD, evidence="scip · type"),
        _uses(STEP, LOAD),
        _uses(LOAD, SAVE),
        _uses(SAVE, LOAD, evidence="declaration"),
        _uses(SAVE, SAVE),
        _uses(CHECK, RUN),
        _uses(SAVE, RUN, evidence="name · ref", resolution="unresolved"),
        _uses(RUN, MOUNTED),
        _uses("Check 1", RUN),
        _uses(RUN, "pyproject.toml"),
    )),
    limitations=FrozenList(("stale",)),
    packages=FrozenList((
        MapPackage(name="root", root=""),
        MapPackage(name="app", root="app"),
        MapPackage(name="library", root="lib"),
    )),
)
MEASURED: Final = FrozenOrderedDict.of({
    RUN: _tokens(10),
    STEP: _tokens(5),
    LOAD: FrozenOrderedDict.of({TOKENS: 40, "literals": 20}),
    SAVE: _tokens(3),
    CHECK: _tokens(8),
    MOUNTED: _tokens(99),
})


def _graph(level: Level, *, profile: Profile = SIZE) -> CodeGraph:
    return code_graph(DATA_MAP, measured=MEASURED, profile=profile, level=level)


def _link(source: int, target: int, **kinds: int) -> GraphLink:
    return GraphLink(
        source=source, target=target, kinds=FrozenOrderedDict.of(kinds)
    )


def test_files_fold_symbols_links_and_counts() -> None:
    graph = _graph(Level.FILE)
    assert graph.nodes == FrozenList((
        GraphNode(
            id=GraphNodeId("app/src/run.py"),
            kind="file",
            file=MapFile("app/src/run.py"),
            package="app",
            symbols=2,
            kinds=FrozenOrderedDict.of({"class": 1, "function": 1}),
            counts=FrozenOrderedDict.of({CODE: _tokens(15)}),
            scores=FrozenOrderedDict.of({"size": 15.0}),
        ),
        GraphNode(
            id=GraphNodeId("lib/load.py"),
            kind="file",
            file=MapFile("lib/load.py"),
            package="library",
            symbols=1,
            kinds=FrozenOrderedDict.of({"function": 1}),
            counts=FrozenOrderedDict.of({
                DATA: FrozenOrderedDict.of({TOKENS: 40, "literals": 20})
            }),
            scores=FrozenOrderedDict.of({"size": 40.0}),
            cycle=0,
        ),
        GraphNode(
            id=GraphNodeId("lib/save.py"),
            kind="file",
            file=MapFile("lib/save.py"),
            package="library",
            symbols=1,
            kinds=FrozenOrderedDict.of({"function": 1}),
            counts=FrozenOrderedDict.of({CODE: _tokens(3)}),
            scores=FrozenOrderedDict.of({"size": 3.0}),
            cycle=0,
        ),
        GraphNode(
            id=GraphNodeId("tests/test_run.py"),
            kind="file",
            file=MapFile("tests/test_run.py"),
            package="root",
            symbols=1,
            kinds=FrozenOrderedDict.of({"function": 1}),
            counts=FrozenOrderedDict.of({TESTS: _tokens(8)}),
            scores=FrozenOrderedDict.of({"size": 4.0}),
        ),
    ))
    assert graph.links == FrozenList((
        _link(0, 1, call=2, type=1),
        _link(1, 2, call=1),
        _link(2, 1, declaration=1),
        _link(3, 0, call=1),
    ))
    assert graph.cycles == FrozenList((FrozenList((1, 2)),))


def test_the_graph_names_what_a_viewer_can_reweigh() -> None:
    graph = _graph(Level.FILE)
    assert graph.level is Level.FILE
    assert graph.measures == FrozenList((TOKENS, LINES, *BUILT_IN))
    assert graph.categories == FrozenList((TESTS, DATA, CODE))
    assert graph.scales == SIZE.scales
    assert graph.limitations == FrozenList(("stale",))


def test_symbols_keep_their_kind_and_their_own_recursion() -> None:
    graph = _graph(Level.SYMBOL)
    assert FrozenList(
        (node.id, node.kind, node.file) for node in graph.nodes
    ) == (
        FrozenList((
            (RUN, "function", "app/src/run.py"),
            (STEP, "class", "app/src/run.py"),
            (LOAD, "function", "lib/load.py"),
            (SAVE, "function", "lib/save.py"),
            (CHECK, "function", "tests/test_run.py"),
        ))
    )
    assert _link(3, 3, call=1) in graph.links
    assert _link(0, 1, call=1) in graph.links
    assert graph.cycles == FrozenList((FrozenList((2, 3)),))
    assert FrozenList(node.cycle for node in graph.nodes) == FrozenList((
        None,
        None,
        0,
        0,
        None,
    ))


def test_packages_fold_by_the_innermost_root() -> None:
    graph = _graph(Level.PACKAGE)
    assert FrozenList(
        (node.id, node.kind, node.file, node.package, node.symbols)
        for node in graph.nodes
    ) == FrozenList((
        ("app", "package", "app", "app", 2),
        ("library", "package", "lib", "library", 2),
        ("root", "package", "", "root", 1),
    ))
    assert graph.links == FrozenList((
        _link(0, 1, call=2, type=1),
        _link(2, 0, call=1),
    ))
    assert not graph.cycles
    assert FrozenList((node.counts, node.scores) for node in graph.nodes) == (
        FrozenList((
            (
                FrozenOrderedDict.of({CODE: _tokens(15)}),
                FrozenOrderedDict.of({"size": 15.0}),
            ),
            (
                FrozenOrderedDict.of({
                    DATA: FrozenOrderedDict.of({TOKENS: 40, "literals": 20}),
                    CODE: _tokens(3),
                }),
                FrozenOrderedDict.of({"size": 43.0}),
            ),
            (
                FrozenOrderedDict.of({TESTS: _tokens(8)}),
                FrozenOrderedDict.of({"size": 4.0}),
            ),
        ))
    )


def test_the_profile_chooses_which_files_stay_out() -> None:
    profile = Profile(ignore=FrozenList((Glob("lib/**"), Glob("tests/**"))))
    graph = _graph(Level.FILE, profile=profile)
    assert FrozenList(node.id for node in graph.nodes) == FrozenList((
        "@deps/six.py",
        "app/src/run.py",
    ))
    assert graph.links == FrozenList((_link(1, 0, call=1),))
    assert graph.scales == DEFAULT_PROFILE.scales


def test_a_file_outside_every_package_has_none() -> None:
    data = MapData(
        groups=FrozenList(),
        symbols=FrozenList((_symbol("a.py::f"),)),
        changes=FrozenList(),
        tests=FrozenList(),
        packages=FrozenList((MapPackage(name="app", root="app"),)),
    )
    graph = code_graph(
        data,
        measured=FrozenOrderedDict[str, Counts](),
        profile=SIZE,
        level=Level.FILE,
    )
    assert FrozenList(
        (node.package, node.counts, node.scores) for node in graph.nodes
    ) == FrozenList((
        (
            "",
            FrozenOrderedDict.of({CODE: FrozenOrderedDict[str, int]()}),
            FrozenOrderedDict.of({"size": 0.0}),
        ),
    ))


def _links(
    *pairs: tuple[int, int],
) -> OrderedMapping[int, FrozenOrderedSet[int]]:
    sources = FrozenOrderedSet(source for source, _ in pairs)
    return FrozenOrderedDict(
        (
            source,
            FrozenOrderedSet(
                target for start, target in pairs if start == source
            ),
        )
        for source in sources
    )


def test_cycles_are_the_groups_that_reach_themselves() -> None:
    links = _links(
        (0, 1),
        (1, 2),
        (2, 1),
        (2, 3),
        (3, 4),
        (4, 5),
        (5, 3),
        (5, 6),
        (7, 7),
        (8, 0),
    )
    assert cycles(links) == FrozenList((
        FrozenList((1, 2)),
        FrozenList((3, 4, 5)),
        FrozenList((7,)),
    ))
    assert not cycles(_links((0, 1), (1, 2), (0, 2)))
    assert not cycles(_links())
