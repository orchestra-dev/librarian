from typing import Final
lazy from collections.abc import Iterable
lazy from pathlib import Path

from hypothesis import given, strategies
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
lazy from std.collections import OrderedSequence, OrderedSet

from librarian.core.digests import Digest
from librarian.core.edges import ALL_KINDS, Edge, EdgeKind
from librarian.core.holds import Aspect, Read, read_digests
from librarian.core.keys import Snapshot
from librarian.core.python_bindings import ModuleName
from librarian.core.selection import (
    Closure,
    DefinedIn,
    Defines,
    Dependencies,
    Exactly,
    Graph,
    Named,
    Node,
    One,
    Selection,
    Under,
    Union,
    UnknownName,
    Unparsed,
    UsedBy,
    Uses,
    all_symbols,
    files_of,
    import_graph,
    select,
    symbols_of,
    unknown_names,
    unparsed_in,
)
from librarian.core.symbols import (
    Function,
    Position,
    QualName,
    Span,
    Symbol,
    SymbolId,
    extract,
    parse_qualname,
)
from librarian.core.tree import File, file_tree
from tests.examples import calls_files
from tests.recorded import recorded_repo
from tests.support import (
    PINS,
    repo_path,
    symbol,
    tracked_directory,
    tracked_file,
)
lazy from librarian.core.keys import Key

TREE: Final = file_tree(
    FrozenList(
        repo_path(text)
        for text in ("src/a.py", "src/b.py", "lib/c.py", "tests/test_a.py")
    )
)
CALLS: Final = FrozenOrderedSet[EdgeKind]((EdgeKind.CALL,))
CALLS_AND_TYPES: Final = FrozenOrderedSet[EdgeKind]((
    EdgeKind.CALL,
    EdgeKind.TYPE,
))


def _symbol(text: str) -> Function:
    return Function(
        id=symbol(text),
        parent=None,
        span=Span(
            start=Position(line=1, column=0), end=Position(line=2, column=0)
        ),
        name_at=Position(line=1, column=4),
        signature=Digest("s"),
        body=Digest("b"),
    )


RUN: Final = _symbol("src/a.py::run")
HELPER: Final = _symbol("src/b.py::helper")
LEAF: Final = _symbol("lib/c.py::leaf")
MODEL: Final = _symbol("lib/c.py::Model")
TEST_RUN: Final = _symbol("tests/test_a.py::test_run")


def _edge(src: Symbol, dst: Symbol, kind: EdgeKind) -> Edge:
    return Edge(src=src.id, dst=dst.id, kind=kind, path=src.id.path)


_IMPORTS: Final = import_graph(FrozenList(), tree=TREE)
GRAPH: Final = Graph.of(
    _IMPORTS,
    symbols=FrozenList((RUN, HELPER, LEAF, MODEL, TEST_RUN)),
    edges=FrozenList((
        _edge(RUN, HELPER, EdgeKind.CALL),
        _edge(HELPER, LEAF, EdgeKind.CALL),
        _edge(HELPER, MODEL, EdgeKind.TYPE),
        _edge(TEST_RUN, RUN, EdgeKind.CALL),
    )),
)
EVERYTHING: Final = all_symbols(TREE)


def _selected(selection: Selection) -> FrozenList[Node]:
    return FrozenList(select(selection, tree=TREE, graph=GRAPH))


def _file(text: str) -> File:
    return tracked_file(TREE, text)


def test_one_selects_the_symbol() -> None:
    assert _selected(One(symbol=HELPER)) == FrozenList((HELPER,))


def test_one_selects_the_current_symbol_with_its_id() -> None:
    stale = amend(HELPER, to(Function, body=Digest("old")))
    assert _selected(One(symbol=stale)) == FrozenList((HELPER,))


def _named(module: str, qualname: str) -> Named:
    found = parse_qualname(qualname)
    assert isinstance(found, QualName)
    return Named(module=ModuleName(module), qualname=found)


def test_named_selects_the_symbol_its_module_and_qualname_name() -> None:
    assert _selected(_named("lib.c", "Model")) == _selected(One(symbol=MODEL))
    assert _selected(_named("a", "run")) == FrozenList((RUN,))


def test_named_finds_a_method_in_a_package_module() -> None:
    tree = file_tree(
        FrozenList(
            repo_path(text)
            for text in ("src/pkg/__init__.py", "src/pkg/mod/__init__.py")
        )
    )
    method = _symbol("src/pkg/mod/__init__.py::Class.method")
    imports = import_graph(FrozenList(), tree=tree)
    graph = Graph.of(
        imports,
        symbols=FrozenList((method,)),
        edges=FrozenList(),
    )
    assert select(
        _named("pkg.mod", "Class.method"), tree=tree, graph=graph
    ) == FrozenOrderedSet((method,))


def _closure_keys(seed: Selection) -> FrozenList[Key]:
    snapshot = Snapshot(
        tree=TREE,
        graph=GRAPH,
        files=FrozenOrderedDict(),
        pins=PINS,
    )
    reads = FrozenList(
        Read(selection=Closure(step=step), aspect=Aspect.BODY)
        for step in (
            Dependencies(of=seed),
            Uses(of=seed, within=EVERYTHING, kinds=CALLS),
        )
    )
    return FrozenList(read_digests(reads, snapshot=snapshot).values())


def test_a_closure_from_a_name_keys_like_the_closure_from_its_symbol() -> None:
    assert _closure_keys(_named("a", "run")) == _closure_keys(One(symbol=RUN))


def test_a_name_that_resolves_nowhere_is_reported() -> None:
    missing = _named("lib.c", "absent")
    selection = Union(parts=FrozenList((One(symbol=RUN), missing)))
    assert _selected(missing) == FrozenList()
    assert unknown_names(selection, graph=GRAPH) == FrozenList((
        UnknownName(name=missing),
    ))
    assert not unknown_names(_named("a", "run"), graph=GRAPH)


def test_defines_selects_the_symbols_of_the_files() -> None:
    assert _selected(Defines(of=Exactly(file=_file("lib/c.py")))) == FrozenList((
        LEAF,
        MODEL,
    ))


def test_defined_in_selects_the_files_of_the_symbols() -> None:
    assert _selected(
        DefinedIn(
            of=Union(parts=FrozenList((One(symbol=RUN), One(symbol=LEAF))))
        )
    ) == FrozenList((_file("lib/c.py"), _file("src/a.py")))


def test_uses_takes_one_step() -> None:
    assert _selected(
        Uses(of=One(symbol=RUN), within=EVERYTHING, kinds=CALLS)
    ) == FrozenList((HELPER,))


def test_a_closure_of_uses_follows_edges_of_the_kinds_transitively() -> None:
    assert _selected(
        Closure(step=Uses(of=One(symbol=RUN), within=EVERYTHING, kinds=CALLS))
    ) == (FrozenList((LEAF, HELPER)))
    assert _selected(
        Closure(
            step=Uses(
                of=One(symbol=RUN), within=EVERYTHING, kinds=CALLS_AND_TYPES
            )
        )
    ) == (FrozenList((LEAF, MODEL, HELPER)))


def test_a_closure_of_uses_stays_inside_within() -> None:
    within = Defines(of=Under(directory=tracked_directory(TREE, "src")))
    assert _selected(
        Closure(step=Uses(of=One(symbol=TEST_RUN), within=within, kinds=CALLS))
    ) == (FrozenList((RUN, HELPER)))


def test_a_closure_of_uses_stays_inside_a_directory_of_another_tree() -> None:
    other = file_tree(FrozenList((repo_path("src/a.py"),)))
    within = Defines(of=Under(directory=tracked_directory(other, "src")))
    assert _selected(
        Closure(step=Uses(of=One(symbol=TEST_RUN), within=within, kinds=CALLS))
    ) == (FrozenList((RUN,)))


def test_used_by_takes_one_step() -> None:
    assert _selected(
        UsedBy(of=One(symbol=LEAF), within=EVERYTHING, kinds=CALLS)
    ) == FrozenList((HELPER,))


def test_a_closure_of_used_by_follows_edges_backwards() -> None:
    assert _selected(
        Closure(
            step=UsedBy(of=One(symbol=LEAF), within=EVERYTHING, kinds=CALLS)
        )
    ) == (FrozenList((RUN, HELPER, TEST_RUN)))
    assert _selected(
        Closure(
            step=UsedBy(of=One(symbol=MODEL), within=EVERYTHING, kinds=CALLS)
        )
    ) == (FrozenList())


def _generated_graph(edges: Iterable[Edge]) -> Graph:
    imports = import_graph(FrozenList(), tree=TREE)
    return Graph.of(
        imports,
        symbols=SYMBOLS,
        edges=FrozenList(edges),
    )


SYMBOLS: Final = FrozenList((RUN, HELPER, LEAF, MODEL, TEST_RUN))
type SymbolStep = Uses | UsedBy
STEPS: Final[OrderedSequence[type[SymbolStep]]] = FrozenList((Uses, UsedBy))
RANDOM_EDGE: Final = strategies.builds(
    _edge,
    strategies.sampled_from(SYMBOLS),
    strategies.sampled_from(SYMBOLS),
    strategies.sampled_from(EdgeKind),
)
RANDOM_GRAPHS: Final = strategies.lists(RANDOM_EDGE).map(_generated_graph)


def _of_symbols(symbols: OrderedSet[Node]) -> Selection:
    return Union(
        parts=FrozenList(One(symbol=found) for found in symbols_of(symbols))
    )


def _repeated(
    reached: OrderedSet[Node],
    step: type[SymbolStep],
    graph: Graph,
) -> FrozenOrderedSet[Node]:
    grown = select(
        Union(
            parts=FrozenList((
                _of_symbols(reached),
                step(
                    of=_of_symbols(reached),
                    within=EVERYTHING,
                    kinds=CALLS_AND_TYPES,
                ),
            ))
        ),
        tree=TREE,
        graph=graph,
    )
    if grown == FrozenOrderedSet(reached):
        return grown
    return _repeated(grown, step, graph)


_SEQUENCES: Final = strategies.lists(
    strategies.sampled_from(SYMBOLS), min_size=1
)


@given(
    RANDOM_GRAPHS,
    _SEQUENCES,
    strategies.sampled_from(STEPS),
)
def test_a_closure_repeats_its_step_to_a_fixed_point(
    graph: Graph,
    seeds: Iterable[Symbol],
    step: type[SymbolStep],
) -> None:
    once = step(
        of=Union(parts=FrozenList(One(symbol=seed) for seed in seeds)),
        within=EVERYTHING,
        kinds=CALLS_AND_TYPES,
    )
    assert select(Closure(step=once), tree=TREE, graph=graph) == _repeated(
        select(once, tree=TREE, graph=graph), step, graph
    )


FILES: Final = FrozenList(
    node for node in TREE.nodes.values() if isinstance(node, File)
)
SECOND_IMPORTS: Final = import_graph(FrozenList(), tree=TREE)
DEFINED: Final = Graph.of(
    SECOND_IMPORTS,
    symbols=FrozenList(
        found
        for file in FILES
        for found in extract(file.path, source=b"").values()
    ),
    edges=FrozenList(),
)


SECOND_SEQUENCES: Final = strategies.lists(strategies.sampled_from(FILES))


@given(SECOND_SEQUENCES)
def test_defined_in_defines_gives_back_the_files(
    chosen: Iterable[File],
) -> None:
    files = Union(parts=FrozenList(Exactly(file=file) for file in chosen))
    assert select(
        DefinedIn(of=Defines(of=files)), tree=TREE, graph=DEFINED
    ) == select(files, tree=TREE, graph=DEFINED)


def _ids(nodes: OrderedSet[Node]) -> OrderedSequence[SymbolId]:
    return FrozenList(found.id for found in symbols_of(nodes))


def test_a_refreshed_repo_selects_what_its_functions_call(
    tmp_path: Path,
) -> None:
    found = recorded_repo(calls_files(), tmp_path / "graph.db")
    tree = found.tree
    graph = found.graph_of()
    uses = Uses(
        of=Defines(of=Exactly(file=tracked_file(tree, "a.py"))),
        within=all_symbols(tree),
        kinds=CALLS,
    )
    used = select(uses, tree=tree, graph=graph)
    assert _ids(used) == FrozenList((symbol("b.py::helper"),))
    assert files_of(select(DefinedIn(of=uses), tree=tree, graph=graph)) == (
        FrozenOrderedSet((tracked_file(tree, "b.py"),))
    )


def _unparsed(selection: Selection, *errors: str) -> Unparsed | None:
    new_errors = FrozenOrderedSet(map(repo_path, errors))
    return unparsed_in(
        selection,
        errors=new_errors,
        tree=TREE,
        graph=GRAPH,
    )


def test_a_selection_reaching_a_file_with_a_syntax_error_is_unparsed() -> None:
    unparsed = Unparsed(path=repo_path("lib/c.py"))
    selections = (
        One(symbol=LEAF),
        Exactly(file=_file("lib/c.py")),
        Closure(
            step=Uses(kinds=ALL_KINDS, of=One(symbol=RUN), within=EVERYTHING)
        ),
    )
    assert FrozenList(
        _unparsed(selection, "lib/c.py") for selection in selections
    ) == FrozenList((unparsed,) * 3)


def test_a_selection_away_from_the_syntax_errors_is_parsed() -> None:
    selections = (
        One(symbol=RUN),
        Uses(kinds=ALL_KINDS, of=One(symbol=RUN), within=EVERYTHING),
        Closure(
            step=UsedBy(
                kinds=ALL_KINDS, of=One(symbol=HELPER), within=EVERYTHING
            )
        ),
    )
    assert FrozenList(
        _unparsed(selection, "lib/c.py") for selection in selections
    ) == FrozenList((None,) * 3)
