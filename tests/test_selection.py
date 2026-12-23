from typing import Final
lazy from collections.abc import Iterable

from hypothesis import given, strategies
from std.collections import FrozenList
lazy from std.collections import OrderedSequence

from librarian.core.imports import FileImport
from librarian.core.selection import (
    Closure,
    Exactly,
    Graph,
    ImportedBy,
    ImportGraph,
    Imports,
    Minus,
    OfLanguage,
    OfRole,
    Selection,
    Under,
    Union,
    files_of,
    import_graph,
    package_inits,
    probed_inits,
    select,
)
from librarian.core.tree import (
    Directory,
    File,
    FileTree,
    Language,
    Role,
    file_tree,
)
from tests.support import repo_path, symbol, tracked_directory, tracked_file

TRACKED: Final = FrozenList((
    "README.md",
    "lib/d.py",
    "src/a.py",
    "src/b.py",
    "src/c.py",
    "src/e.py",
    "src/x.rs",
    "tests/helpers.py",
    "tests/test_a.py",
    "tests/test_helpers.py",
    "tests/test_other.py",
))
IMPORTS: Final = FrozenList((
    FileImport(owner=symbol("src/a.py::<toplevel>"), target="src/b.py"),
    FileImport(owner=symbol("src/b.py::<toplevel>"), target="src/c.py"),
    FileImport(owner=symbol("src/c.py::<toplevel>"), target="lib/d.py"),
    FileImport(owner=symbol("lib/d.py::<toplevel>"), target="src/e.py"),
    FileImport(owner=symbol("tests/test_a.py::<toplevel>"), target="src/a.py"),
    FileImport(owner=symbol("tests/helpers.py::<toplevel>"), target="src/b.py"),
    FileImport(
        owner=symbol("tests/test_helpers.py::<toplevel>"),
        target="tests/helpers.py",
    ),
    FileImport(
        owner=symbol("tests/test_other.py::<toplevel>"), target="lib/d.py"
    ),
))
TREE: Final = file_tree(FrozenList(repo_path(text) for text in TRACKED))
GRAPH: Final = import_graph(IMPORTS, tree=TREE)
ROOT_DIRECTORY: Final = TREE.root
SOURCE: Final = tracked_directory(TREE, "src")


def _file(text: str) -> File:
    return tracked_file(TREE, text)


def _exactly(text: str) -> Exactly:
    return Exactly(file=_file(text))


def _files(*texts: str) -> OrderedSequence[File]:
    return FrozenList(_file(text) for text in texts)


def _selected(
    selection: Selection,
    tree: FileTree = TREE,
    graph: ImportGraph = GRAPH,
) -> FrozenList[File]:
    new_graph = Graph.of(graph, symbols=FrozenList(), edges=FrozenList())
    input_files_of = files_of(
        select(
            selection,
            tree=tree,
            graph=new_graph,
        )
    )
    return FrozenList(input_files_of)


def test_under_selects_every_file_below_the_directory() -> None:
    assert _selected(Under(directory=SOURCE)) == _files(
        "src/a.py", "src/b.py", "src/c.py", "src/e.py", "src/x.rs"
    )


def test_exactly_selects_the_one_file() -> None:
    assert _selected(_exactly("src/b.py")) == _files("src/b.py")


def test_of_language_keeps_the_files_in_that_language() -> None:
    assert _selected(
        OfLanguage(of=Under(directory=ROOT_DIRECTORY), language=Language.RUST)
    ) == _files("src/x.rs")


def test_of_role_keeps_the_files_in_that_role() -> None:
    assert _selected(
        OfRole(of=Under(directory=ROOT_DIRECTORY), role=Role.DOC)
    ) == _files("README.md")


def test_imports_takes_one_step() -> None:
    assert _selected(
        Imports(of=_exactly("src/a.py"), within=Under(directory=ROOT_DIRECTORY))
    ) == _files("src/b.py")


def test_a_closure_of_imports_follows_imports_transitively() -> None:
    assert _selected(
        Closure(
            step=Imports(
                of=_exactly("src/a.py"), within=Under(directory=ROOT_DIRECTORY)
            )
        )
    ) == _files("lib/d.py", "src/b.py", "src/c.py", "src/e.py")


def test_a_closure_stays_inside_within() -> None:
    assert _selected(
        Closure(
            step=Imports(
                of=_exactly("src/a.py"), within=Under(directory=SOURCE)
            )
        )
    ) == _files("src/b.py", "src/c.py")


def test_imported_by_takes_one_step() -> None:
    assert _selected(
        ImportedBy(
            of=_exactly("src/b.py"), within=Under(directory=ROOT_DIRECTORY)
        )
    ) == _files("src/a.py", "tests/helpers.py")


def test_a_closure_of_imported_by_follows_importers_transitively() -> None:
    assert _selected(
        Closure(
            step=ImportedBy(
                of=_exactly("src/b.py"), within=Under(directory=ROOT_DIRECTORY)
            )
        )
    ) == _files(
        "src/a.py",
        "tests/helpers.py",
        "tests/test_a.py",
        "tests/test_helpers.py",
    )


def test_tests_that_reach_a_file_are_its_test_importers() -> None:
    assert _selected(
        OfRole(
            of=Closure(
                step=ImportedBy(
                    of=_exactly("src/c.py"),
                    within=Under(directory=ROOT_DIRECTORY),
                )
            ),
            role=Role.TEST,
        )
    ) == _files("tests/helpers.py", "tests/test_a.py", "tests/test_helpers.py")


def test_union_selects_the_files_of_every_part() -> None:
    assert _selected(
        Union(parts=FrozenList((_exactly("src/b.py"), _exactly("README.md"))))
    ) == _files("README.md", "src/b.py")


def test_minus_drops_the_files_of_without() -> None:
    assert _selected(
        Minus(
            base=Under(directory=SOURCE),
            without=OfLanguage(
                of=Under(directory=SOURCE), language=Language.PYTHON
            ),
        )
    ) == _files("src/x.rs")


def test_an_import_cycle_ends_the_walk() -> None:
    graph = import_graph(
        FrozenList((
            FileImport(owner=symbol("src/a.py::<toplevel>"), target="src/b.py"),
            FileImport(owner=symbol("src/b.py::<toplevel>"), target="src/a.py"),
        )),
        tree=TREE,
    )
    assert _selected(
        Closure(
            step=Imports(
                of=_exactly("src/a.py"), within=Under(directory=ROOT_DIRECTORY)
            )
        ),
        graph=graph,
    ) == _files("src/a.py", "src/b.py")


def test_the_graph_skips_imports_of_paths_that_do_not_parse() -> None:
    kept = FileImport(owner=symbol("src/a.py::<toplevel>"), target="src/b.py")
    assert import_graph(
        FrozenList((
            FileImport(
                owner=symbol("src/a.py::<toplevel>"), target="../outside.py"
            ),
            kept,
        )),
        tree=TREE,
    ) == import_graph(FrozenList((kept,)), tree=TREE)


def test_a_file_outside_the_tree_is_not_selected() -> None:
    tree = file_tree(FrozenList((repo_path("src/b.py"),)))
    assert _selected(_exactly("src/a.py"), tree=tree) == FrozenList()


def _nodes(
    tree: FileTree,
) -> tuple[OrderedSequence[Directory], OrderedSequence[File]]:
    nodes = FrozenList(tree.nodes.values())
    return (
        FrozenList(node for node in nodes if isinstance(node, Directory)),
        FrozenList(node for node in nodes if isinstance(node, File)),
    )


def _leaves() -> strategies.SearchStrategy[Selection]:
    directories, files = _nodes(TREE)
    under_directory = strategies.builds(
        Under, directory=strategies.sampled_from(directories)
    )
    exact_file = strategies.builds(Exactly, file=strategies.sampled_from(files))
    return strategies.one_of(
        under_directory,
        exact_file,
    )


def _branches(
    parts: strategies.SearchStrategy[Selection],
) -> strategies.SearchStrategy[Selection]:
    by_language = strategies.builds(
        OfLanguage, of=parts, language=strategies.sampled_from(Language)
    )
    by_role = strategies.builds(
        OfRole, of=parts, role=strategies.sampled_from(Role)
    )
    dependencies = strategies.builds(
        Closure, step=strategies.builds(Imports, of=parts, within=parts)
    )
    dependents = strategies.builds(
        Closure, step=strategies.builds(ImportedBy, of=parts, within=parts)
    )
    unions = strategies.builds(
        Union, parts=strategies.lists(parts, max_size=3).map(FrozenList)
    )
    return strategies.one_of(
        by_language,
        by_role,
        strategies.builds(Imports, of=parts, within=parts),
        strategies.builds(ImportedBy, of=parts, within=parts),
        dependencies,
        dependents,
        unions,
        strategies.builds(Minus, base=parts, without=parts),
    )


SELECTIONS: Final = strategies.recursive(_leaves(), _branches, max_leaves=6)


@given(SELECTIONS)
def test_a_selection_minus_itself_is_empty(selection: Selection) -> None:
    assert _selected(Minus(base=selection, without=selection)) == FrozenList()


@given(SELECTIONS, SELECTIONS)
def test_union_does_not_depend_on_the_order_of_its_parts(
    first: Selection,
    second: Selection,
) -> None:
    assert _selected(Union(parts=FrozenList((first, second)))) == _selected(
        Union(parts=FrozenList((second, first)))
    )


def _generated_imports(imports: Iterable[FileImport]) -> ImportGraph:
    return import_graph(FrozenList(imports), tree=TREE)


IMPORTABLE: Final = FrozenList(text for text in TRACKED if text.endswith(".py"))
OWNERS: Final = FrozenList(symbol(f"{path}::<toplevel>") for path in IMPORTABLE)
RANDOM_IMPORT: Final = strategies.builds(
    FileImport,
    owner=strategies.sampled_from(OWNERS),
    target=strategies.sampled_from(IMPORTABLE),
)
RANDOM_IMPORTS: Final = strategies.lists(RANDOM_IMPORT).map(_generated_imports)
type FileStep = Imports | ImportedBy
STEPS: Final[OrderedSequence[type[FileStep]]] = FrozenList((
    Imports,
    ImportedBy,
))


def _of_files(files: OrderedSequence[File]) -> Selection:
    return Union(parts=FrozenList(Exactly(file=file) for file in files))


def _repeated(
    reached: OrderedSequence[File],
    step: type[FileStep],
    graph: ImportGraph,
) -> FrozenList[File]:
    grown = _selected(
        Union(
            parts=FrozenList((
                _of_files(reached),
                step(
                    of=_of_files(reached),
                    within=Under(directory=ROOT_DIRECTORY),
                ),
            ))
        ),
        graph=graph,
    )
    if grown == FrozenList(reached):
        return grown
    return _repeated(grown, step, graph)


_SEQUENCES: Final = strategies.lists(
    strategies.sampled_from(IMPORTABLE), min_size=1
)


@given(
    RANDOM_IMPORTS,
    _SEQUENCES,
    strategies.sampled_from(STEPS),
)
def test_a_closure_repeats_its_step_to_a_fixed_point(
    graph: ImportGraph,
    seeds: Iterable[str],
    step: type[FileStep],
) -> None:
    of = _of_files(_files(*seeds))
    once = step(of=of, within=Under(directory=ROOT_DIRECTORY))
    assert _selected(Closure(step=once), graph=graph) == _repeated(
        _selected(once, graph=graph), step, graph
    )


PACKAGE_TREE: Final = file_tree(
    FrozenList(
        repo_path(text)
        for text in (
            "src/pkg/__init__.py",
            "src/pkg/sub/__init__.py",
            "src/pkg/sub/mod.py",
            "src/pkg/plain/mod.py",
            "src/pkg/plain/inner/__init__.py",
            "src/pkg/plain/inner/mod.py",
            "src/pkg/sub/mod.rs",
            "tests/t.py",
        )
    )
)


def _inits(text: str) -> OrderedSequence[str]:
    return FrozenList(
        str(path) for path in package_inits(repo_path(text), tree=PACKAGE_TREE)
    )


def test_a_python_module_brings_its_enclosing_package_inits() -> None:
    assert _inits("src/pkg/sub/mod.py") == FrozenList((
        "src/pkg/sub/__init__.py",
        "src/pkg/__init__.py",
    ))


def test_the_package_inits_stop_at_the_first_directory_without_one() -> None:
    assert _inits("src/pkg/plain/inner/mod.py") == FrozenList((
        "src/pkg/plain/inner/__init__.py",
    ))
    assert _inits("src/pkg/plain/mod.py") == FrozenList()


def _probed(text: str) -> OrderedSequence[str]:
    return FrozenList(
        str(path) for path in probed_inits(repo_path(text), tree=PACKAGE_TREE)
    )


def test_the_package_init_walk_probes_up_to_the_first_missing_init() -> None:
    assert _probed("src/pkg/sub/mod.py") == FrozenList((
        "src/pkg/sub/__init__.py",
        "src/pkg/__init__.py",
        "src/__init__.py",
    ))
    assert _probed("src/pkg/plain/inner/mod.py") == FrozenList((
        "src/pkg/plain/inner/__init__.py",
        "src/pkg/plain/__init__.py",
    ))
    assert _probed("top.py") == FrozenList()


def test_only_python_modules_bring_package_inits() -> None:
    assert _inits("src/pkg/sub/mod.rs") == FrozenList()
    assert _inits("top.py") == FrozenList()


def test_an_import_links_the_imported_module_and_its_packages() -> None:
    graph = import_graph(
        FrozenList((
            FileImport(
                owner=symbol("tests/t.py::<toplevel>"),
                target="src/pkg/sub/mod.py",
            ),
        )),
        tree=PACKAGE_TREE,
    )
    assert _selected(
        Imports(
            of=Exactly(file=tracked_file(PACKAGE_TREE, "tests/t.py")),
            within=Under(directory=PACKAGE_TREE.root),
        ),
        tree=PACKAGE_TREE,
        graph=graph,
    ) == FrozenList(
        tracked_file(PACKAGE_TREE, text)
        for text in (
            "src/pkg/__init__.py",
            "src/pkg/sub/__init__.py",
            "src/pkg/sub/mod.py",
        )
    )


def test_a_package_init_does_not_import_itself() -> None:
    graph = import_graph(
        FrozenList((
            FileImport(
                owner=symbol("src/pkg/sub/__init__.py::<toplevel>"),
                target="src/pkg/sub/mod.py",
            ),
        )),
        tree=PACKAGE_TREE,
    )
    assert FrozenList(
        str(path)
        for path in graph.imported(repo_path("src/pkg/sub/__init__.py"))
    ) == FrozenList(("src/pkg/sub/mod.py", "src/pkg/__init__.py"))


OWN_PACKAGE_TREE: Final = file_tree(
    FrozenList(
        repo_path(text)
        for text in (
            "tests/__init__.py",
            "tests/test_x.py",
            "tests/unit/__init__.py",
            "tests/unit/test_y.py",
        )
    )
)


def _own_packages(text: str) -> OrderedSequence[str]:
    graph = import_graph(FrozenList(), tree=OWN_PACKAGE_TREE)
    return FrozenList(
        str(file.path)
        for file in _selected(
            Imports(
                of=Exactly(file=tracked_file(OWN_PACKAGE_TREE, text)),
                within=Under(directory=OWN_PACKAGE_TREE.root),
            ),
            tree=OWN_PACKAGE_TREE,
            graph=graph,
        )
    )


def test_a_module_imports_its_own_package_init() -> None:
    assert _own_packages("tests/test_x.py") == FrozenList((
        "tests/__init__.py",
    ))


def test_a_nested_module_imports_every_enclosing_package_init() -> None:
    assert _own_packages("tests/unit/test_y.py") == FrozenList((
        "tests/__init__.py",
        "tests/unit/__init__.py",
    ))


def test_a_package_init_imports_only_the_packages_above_it() -> None:
    assert _own_packages("tests/unit/__init__.py") == FrozenList((
        "tests/__init__.py",
    ))
    assert _own_packages("tests/__init__.py") == FrozenList()


CONFTEST_TREE: Final = file_tree(
    FrozenList(
        repo_path(text)
        for text in (
            "src/m.py",
            "tests/conftest.py",
            "tests/a/conftest.py",
            "tests/a/test_x.py",
            "tests/b/conftest.py",
        )
    )
)


def _linked(graph: ImportGraph, text: str) -> OrderedSequence[str]:
    return FrozenList(str(path) for path in graph.imported(repo_path(text)))


def test_a_test_imports_the_conftests_above_it() -> None:
    graph = import_graph(FrozenList(), tree=CONFTEST_TREE)
    assert _linked(graph, "tests/a/test_x.py") == FrozenList((
        "tests/conftest.py",
        "tests/a/conftest.py",
    ))


def test_a_conftest_imports_the_conftests_above_but_not_itself() -> None:
    graph = import_graph(FrozenList(), tree=CONFTEST_TREE)
    assert _linked(graph, "tests/a/conftest.py") == FrozenList((
        "tests/conftest.py",
    ))
    assert _linked(graph, "tests/conftest.py") == FrozenList()


def test_a_source_file_imports_no_conftest() -> None:
    graph = import_graph(FrozenList(), tree=CONFTEST_TREE)
    assert _linked(graph, "src/m.py") == FrozenList()


def test_a_test_reaches_what_its_conftest_imports() -> None:
    graph = import_graph(
        FrozenList((
            FileImport(
                owner=symbol("tests/conftest.py::<toplevel>"), target="src/m.py"
            ),
        )),
        tree=CONFTEST_TREE,
    )
    assert tracked_file(CONFTEST_TREE, "tests/a/test_x.py") in _selected(
        OfRole(
            of=Closure(
                step=ImportedBy(
                    of=Exactly(file=tracked_file(CONFTEST_TREE, "src/m.py")),
                    within=Under(directory=CONFTEST_TREE.root),
                )
            ),
            role=Role.TEST,
        ),
        CONFTEST_TREE,
        graph,
    )
