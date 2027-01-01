from typing import Final

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)

from librarian.core import units
from librarian.core.collection import (
    DEFAULT_COLLECTION,
    CollectionSettings,
    Miscollected,
    PytestDiscovery,
    collected_file,
)
from librarian.core.declared_reads import Reach
from librarian.core.edges import Edge, EdgeKind
from librarian.core.keys import Snapshot
from librarian.core.reaches import candidates, keying
from librarian.core.selection import Graph, import_graph
from librarian.core.symbols import extract
from librarian.core.tree import file_tree
from librarian.shell.manifests import read_collection, read_config
from tests.support import (
    PINS,
    entry,
    repo_path,
    symbol,
    tracked_file,
    written,
)

PYPROJECT: Final = "pyproject.toml"
CALC: Final = "pkg/calc.py"
CHECKS: Final = "tests/check_calc.py"
NAMED_TEST: Final = "tests/test_calc.py"
IGNORED: Final = "tests/skipped/check_skipped.py"
OUTSIDE: Final = "scripts/check_outside.py"
PYPROJECT_TEXT: Final = """[tool.pytest.ini_options]
python_files = "check_*.py"
python_classes = "Suite"
python_functions = "verify_*"
testpaths = ["tests"]
addopts = "-q --ignore=tests/skipped"
"""
CHECKS_TEXT: Final = """from pkg.calc import double


def verify_double():
    assert double(1) == 2


def test_double():
    assert double(2) == 4


class SuiteDouble:
    def verify_member(self):
        assert double(3) == 6


class TestDouble:
    def verify_skipped(self):
        assert double(4) == 8
"""
REACHING: Final = """from pkg.calc import double


def verify_it():
    assert double(1)


def test_it():
    assert double(1)
"""
TEXTS: Final[FrozenOrderedDict[str, str]] = FrozenOrderedDict(
    (PYPROJECT, PYPROJECT_TEXT),
    ("pkg/__init__.py", ""),
    (CALC, "def double(value):\n    return value * 2\n"),
    (CHECKS, CHECKS_TEXT),
    (NAMED_TEST, REACHING),
    (IGNORED, REACHING),
    (OUTSIDE, REACHING),
)
CALLERS: Final = (
    f"{CHECKS}::verify_double",
    f"{CHECKS}::test_double",
    f"{CHECKS}::SuiteDouble.verify_member",
    f"{CHECKS}::TestDouble.verify_skipped",
    *(
        f"{path}::{name}"
        for path in (NAMED_TEST, IGNORED, OUTSIDE)
        for name in ("verify_it", "test_it")
    ),
)
COLLECTED: Final = (
    f"{CHECKS}::verify_double",
    f"{CHECKS}::SuiteDouble.verify_member",
)


def _call(source: str) -> Edge:
    caller = symbol(source)
    return Edge(
        src=caller,
        dst=symbol(f"{CALC}::double"),
        kind=EdgeKind.CALL,
        path=caller.path,
    )


def _collection(text: str) -> CollectionSettings | Miscollected:
    config = read_config(repo_path(PYPROJECT), text=text)
    return read_collection(config) or DEFAULT_COLLECTION


def _snapshot(pyproject: str) -> Snapshot:
    texts = FrozenOrderedDict(*TEXTS.items(), (PYPROJECT, pyproject))
    items = FrozenList.of(map(repo_path, texts))
    tree = file_tree(items)
    found = FrozenList.of(
        each
        for path, text in texts.items()
        if path.endswith(".py")
        for each in extract(repo_path(path), source=text.encode()).values()
    )
    collection = _collection(pyproject)
    assert isinstance(collection, CollectionSettings)
    imports = import_graph(FrozenList(), tree=tree)
    edges = FrozenList.of(map(_call, CALLERS))
    return Snapshot(
        tree=tree,
        graph=Graph.of(
            imports,
            symbols=found,
            edges=edges,
        ),
        files=FrozenOrderedDict.of_pairs(
            (repo_path(path), written(text)) for path, text in texts.items()
        ),
        pins=PINS,
        collection=PytestDiscovery.at_root(collection),
    )


def _candidates(pyproject: str) -> OrderedSequence[str]:
    snapshot = _snapshot(pyproject)
    double = entry(snapshot.graph.by_id, symbol(f"{CALC}::double"))
    keys = keying(Reach(snapshot))
    return FrozenList.of(
        str(each.test.id)
        for each in candidates(double, keying=keys)
        if isinstance(each, units.TestCase)
    )


def test_a_mutants_candidates_are_the_tests_the_settings_collect() -> None:
    assert _candidates(PYPROJECT_TEXT) == COLLECTED


def test_native_pytest_settings_collect_like_ini_options() -> None:
    native = (
        "[tool.pytest]\n"
        'python_files = ["check_*.py"]\n'
        'python_classes = ["Suite"]\n'
        'python_functions = ["verify_*"]\n'
        'testpaths = ["tests/"]\n'
        'addopts = ["--ignore-glob", "tests/skip*"]\n'
    )
    assert _candidates(native) == COLLECTED


def test_without_settings_the_pytest_defaults_collect() -> None:
    assert _candidates("") == (f"{NAMED_TEST}::test_it",)
    assert _collection("") == DEFAULT_COLLECTION


def test_a_skipped_directory_holds_no_collected_file() -> None:
    paths = ("build/test_a.py", ".venv/test_b.py", "src/test_c.py")
    items = FrozenList.of(map(repo_path, paths))
    tree = file_tree(items)
    assert FrozenOrderedSet.of(
        path
        for path in paths
        if collected_file(
            tracked_file(tree, path), collection=DEFAULT_COLLECTION
        )
    ) == FrozenOrderedSet("src/test_c.py")


def test_a_pattern_with_a_directory_matches_the_path() -> None:
    collection = _collection(
        '[tool.pytest]\npython_files = ["unit/check_*.py"]\n'
    )
    assert isinstance(collection, CollectionSettings)
    items = FrozenList.of(
        map(repo_path, ("tests/unit/check_a.py", "check_b.py"))
    )
    tree = file_tree(items)
    assert FrozenOrderedSet.of(
        path
        for path in ("tests/unit/check_a.py", "check_b.py")
        if collected_file(tracked_file(tree, path), collection=collection)
    ) == FrozenOrderedSet("tests/unit/check_a.py")


def test_malformed_settings_refuse_collection() -> None:
    assert isinstance(
        _collection("[tool.pytest]\npython_files = 3\n"), Miscollected
    )
    assert _collection(
        '[tool.pytest]\naddopts = "--ignore=\'open"\n'
    ) == Miscollected(reason="No closing quotation")
