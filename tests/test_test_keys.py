from collections.abc import Callable
from typing import Final
lazy from collections.abc import Iterable

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core import units
from librarian.core.declarations import AlwaysRuns, Declarations, Limit
from librarian.core.declared_reads import Reach
from librarian.core.edges import Edge, EdgeKind
from librarian.core.explanations import ChangedKey, UnavailableKey, UnitPair
from librarian.core.fixtures import fixture_edges, fixture_sites
from librarian.core.graph import import_rows
from librarian.core.hermetic import FixedInput, InputEffect, RunnerProfile
from librarian.core.holds import Aspect, Commit, ReadFact
from librarian.core.imports import (
    Ecosystem,
    FileImport,
    ThirdParty,
    UsedBy,
    imported_paths,
)
from librarian.core.keys import Invocation, Key, Snapshot, Version
from librarian.core.lockfiles import Configs, Environment
from librarian.core.mutants import (
    Killed,
    MutantKeys,
    Survived,
    TimedOut,
    kept,
    keyed_mutants,
    noting,
)
from librarian.core.outcomes import Finding, NonDeterministic, Observed, Passed
from librarian.core.packages import NO_PACKAGES, PackageName
from librarian.core.probes import ImportProbes, Presence, Probe
from librarian.core.reaches import ReadAnalysis, candidates, keying
from librarian.core.selection import (
    Exactly,
    Graph,
    Settings,
    Unparsed,
    import_graph,
)
from librarian.core.settings import ROOT_KEY
from librarian.core.symbols import extract
from librarian.core.tree import FileTree, file_tree
from librarian.core.units import (
    Change,
    Check,
    Composed,
    InFile,
    Interface,
    Mutant,
    Mutation,
    NamedTest,
    Recorded,
    RuleCode,
    RuleGroup,
    RuleId,
    RuleTool,
    TestCase,
    Tool,
    ToolName,
    Unit,
    Unsupported,
)
from librarian.shell.interfaces.library import Keys, MapRun, verification_map
from tests.fakes import FakeApplication
from tests.support import (
    PINS,
    entry,
    repo_path,
    source_of,
    symbol,
    toml_settings,
    tracked_file,
    unit_keys,
    written,
)
lazy from librarian.core.mutants import Fate, Kept
lazy from librarian.core.outcomes import Noted
lazy from librarian.core.reaches import UnitKey

PYPROJECT: Final = "pyproject.toml"
CALC: Final = "pkg/calc.py"
CONFTEST: Final = "tests/conftest.py"
TESTS_INIT: Final = "tests/__init__.py"
TESTS: Final = "tests/test_calc.py"
PACKAGE_INIT: Final = "pkg/__init__.py"
READY: Final = "pkg/ready.py"
EFFECTS: Final = "pkg/effects.py"
CALC_TEXT: Final = """import json
import pkg.effects
from os import path
from pkg.ready import N_READY


type Size = int
type Label = str


class Base:
    kind = "base"

    def name(self):
        return "base"


class Box(Base):
    def size(self) -> Size:
        return 1


@cache
def double(value):
    return json.dumps(value * 2)


def triple(value):
    return value * 3
"""
TESTS_TEXT: Final = """from pkg.calc import Box, double


@pytest.mark.parametrize("value", [1, 2])
def test_double(value):
    assert double(value) == str(value * 2)


def test_box():
    assert Box().size() == 1
"""
PYPROJECT_TEXT: Final = '[tool.pytest.ini_options]\naddopts = "-q"\n\n[tool.ruff]\nline-length = 80\n'
UV_LOCK: Final = "uv.lock"
UV_LOCK_TEXT: Final = """\
[[package]]
name = "pyyaml"
version = "6.0"
dependencies = [{ name = "libyaml" }]

[package.optional-dependencies]
fast = [{ name = "cffi" }]

[[package]]
name = "libyaml"
version = "0.2"

[[package]]
name = "cffi"
version = "2.0"

[[package]]
name = "pytest"
version = "9.0"
dependencies = [{ name = "pluggy" }]

[[package]]
name = "pluggy"
version = "1.0"

[[package]]
name = "hypothesis"
version = "6.0"

[[package]]
name = "ruff"
version = "0.1"
"""
SETUP_CONFTEST: Final = "test/sub/conftest.py"
SETUP_TESTS: Final = "test/sub/test_setup.py"
SETUP_MODULE: Final = "test/sub/test_module.py"
OUTSIDE: Final = "test/test_outside.py"
SETUP_CONFTEST_TEXT: Final = """import pytest


@pytest.fixture(autouse=True)
def isolated():
    return 1


@pytest.fixture(name="ledger")
def ledger_fixture():
    return []


@pytest.fixture
def audited():
    return 2


def pytest_collection_modifyitems(items):
    return None
"""
SETUP_TESTS_TEXT: Final = """import pytest


def test_plain():
    assert True


def test_ledger(ledger):
    assert ledger == []


@pytest.mark.usefixtures("audited")
def test_audited():
    assert True


class TestGrouped:
    @pytest.fixture(autouse=True)
    def grouped(self):
        return 3

    def test_member(self):
        assert True


@pytest.mark.usefixtures("audited")
class TestMarked:
    def test_marked(self):
        assert True
"""
SETUP_MODULE_TEXT: Final = """import pytest

pytestmark = [pytest.mark.usefixtures("audited")]

@pytest.fixture(autouse=True)
def local():
    return 4


def test_local():
    assert True
"""
LEDGER: Final = f"{SETUP_TESTS}::test_ledger"
AUDITED: Final = f"{SETUP_TESTS}::test_audited"
MEMBER: Final = f"{SETUP_TESTS}::TestGrouped.test_member"
MARKED: Final = f"{SETUP_TESTS}::TestMarked.test_marked"
LOCAL: Final = f"{SETUP_MODULE}::test_local"
UNDER_SETUP: Final = (
    f"{SETUP_TESTS}::test_plain",
    LEDGER,
    AUDITED,
    MEMBER,
    MARKED,
    LOCAL,
)
SETUP_TESTED: Final = (*UNDER_SETUP, f"{OUTSIDE}::test_outside")
TEXTS: Final[FrozenOrderedDict[str, str]] = FrozenOrderedDict((
    (PYPROJECT, PYPROJECT_TEXT),
    (UV_LOCK, UV_LOCK_TEXT),
    (PACKAGE_INIT, ""),
    (READY, "def ready():\n    return 1\n\n\nN_READY = ready()\n"),
    (EFFECTS, 'print("registered")\n'),
    (CALC, CALC_TEXT),
    ("other.py", "def unrelated():\n    return 0\n"),
    (CONFTEST, "import pytest\n\nSEED = 1\n"),
    (TESTS_INIT, "MARK = 1\n"),
    (TESTS, TESTS_TEXT),
    (SETUP_CONFTEST, SETUP_CONFTEST_TEXT),
    (SETUP_TESTS, SETUP_TESTS_TEXT),
    (SETUP_MODULE, SETUP_MODULE_TEXT),
    (OUTSIDE, "def test_outside():\n    assert True\n"),
))
TESTED: Final = ("test_double", "test_box")
DOUBLED: Final = Change(replaced="value * 2", replacement="value / 2")
TRIPLED: Final = Change(replaced="value * 3", replacement="value / 3")
BOX_EDITED: Final = TESTS_TEXT.replace("size() == 1", "size() != 2")
DOUBLE_EDITED: Final = TESTS_TEXT.replace("== str(", "!= str(")
SURVIVED: Final = Survived(
    finding=Finding(
        path=repo_path(CALC), span=None, rule="mutation", message="survived"
    )
)


def _edge(src: str, dst: str, *, kind: EdgeKind) -> Edge:
    source = symbol(src)
    return Edge(src=source, dst=symbol(dst), kind=kind, path=source.path)


EDGES: Final = (
    _edge(f"{TESTS}::test_double", f"{CALC}::double", kind=EdgeKind.CALL),
    _edge(f"{TESTS}::test_box", f"{CALC}::Box", kind=EdgeKind.CALL),
    _edge(f"{TESTS}::test_box", f"{CALC}::Box.size", kind=EdgeKind.CALL),
    _edge(f"{CALC}::Box", f"{CALC}::Base", kind=EdgeKind.IMPLEMENTS),
    _edge(f"{CALC}::Box.size", f"{CALC}::Size", kind=EdgeKind.TYPE),
    _edge(f"{CONFTEST}::SEED", f"{CALC}::triple", kind=EdgeKind.CALL),
    _edge(f"{READY}::N_READY", f"{READY}::ready", kind=EdgeKind.CALL),
)
IMPORTS: Final = FrozenList((
    FileImport(owner=symbol(f"{TESTS}::<toplevel>"), target=CALC),
    FileImport(owner=symbol(f"{CALC}::<toplevel>"), target=READY),
    FileImport(owner=symbol(f"{CALC}::<toplevel>"), target=EFFECTS),
))


def _fixture_uses(
    texts: OrderedMapping[str, str],
    *,
    tree: FileTree,
) -> OrderedSequence[Edge]:
    sources = (
        source_of(path, source=text.encode())
        for path, text in texts.items()
        if path.endswith(".py")
    )
    sites = FrozenList(map(fixture_sites, sources))
    return fixture_edges(
        FrozenList(request for site in sites for request in site.requests),
        fixtures=FrozenList(
            fixture for site in sites for fixture in site.fixtures
        ),
        tree=tree,
    )


def _snapshot(
    *edits: tuple[str, str],
    imports: OrderedSequence[FileImport] = IMPORTS,
) -> Snapshot:
    texts = FrozenOrderedDict((*TEXTS.items(), *edits))
    items = FrozenList(map(repo_path, texts))
    tree = file_tree(items)
    found = FrozenList(
        each
        for path, text in texts.items()
        if path.endswith(".py")
        for each in extract(repo_path(path), source=text.encode()).values()
    )
    configs = Configs.of(
        FrozenOrderedDict(
            (
                repo_path(path),
                toml_settings(entry(texts, path)),
            )
            for path in (PYPROJECT, UV_LOCK)
        ),
        imports=FrozenOrderedDict((
            (
                repo_path(CALC),
                FrozenOrderedDict((
                    (
                        ThirdParty(ecosystem=Ecosystem.PYTHON, name="yaml"),
                        UsedBy(
                            symbols=FrozenOrderedSet((
                                symbol(f"{CALC}::double"),
                            ))
                        ),
                    ),
                )),
            ),
        )),
        environment=Environment(
            listing=FrozenList(("site-packages",)),
            modules=FrozenOrderedDict((
                ("yaml", FrozenOrderedSet((PackageName("pyyaml"),))),
            )),
            plugins=FrozenOrderedSet((PackageName("hypothesis"),)),
        ),
    )
    graph = Graph.of(
        import_graph(imports, tree=tree),
        symbols=found,
        edges=FrozenList((*EDGES, *_fixture_uses(texts, tree=tree))),
        configs=configs,
    )
    return Snapshot(
        tree=tree,
        graph=graph,
        files=FrozenOrderedDict(
            (repo_path(path), written(text)) for path, text in texts.items()
        ),
        pins=PINS,
    )


def _tool(name: str) -> Check:
    return Check(
        tool=Tool(name=ToolName(name), version=Version("1.0.0")),
        rule=RuleTool(id=RuleId(name)),
        config=FrozenList(),
        reach=Recorded(),
    )


PYTEST: Final = _tool("pytest")
MUTMUT: Final = amend(_tool("mutmut"), to(Check, reach=Composed(by=PYTEST)))


def _test(snapshot: Snapshot, name: str) -> Unit:
    test = entry(snapshot.graph.by_id, symbol(f"{TESTS}::{name}"))
    return Unit(check=PYTEST, subject=units.TestCase(test=test, case=None))


def _test_keys(snapshot: Snapshot) -> OrderedMapping[str, UnitKey]:
    wanted = FrozenOrderedDict((name, _test(snapshot, name)) for name in TESTED)
    items_values = FrozenList(wanted.values())
    found = unit_keys(items_values, snapshot=snapshot)
    return FrozenOrderedDict(
        (name, entry(found, unit)) for name, unit in wanted.items()
    )


def _rekeyed(*edits: tuple[str, str]) -> OrderedSequence[str]:
    before, after = _test_keys(_snapshot()), _test_keys(_snapshot(*edits))
    return FrozenList(
        name for name in TESTED if entry(before, name) != entry(after, name)
    )


def _calc(old: str, new: str) -> tuple[str, str]:
    assert old in CALC_TEXT
    return CALC, CALC_TEXT.replace(old, new)


def test_overlapping_test_closures_have_the_same_keys_together_and_alone() -> (
    None
):
    snapshot = _snapshot()
    tests = FrozenList(_test(snapshot, name) for name in TESTED)
    assert unit_keys(tests, snapshot=snapshot) == FrozenOrderedDict(
        pair
        for test in tests
        for pair in unit_keys((test,), snapshot=snapshot).items()
    )


def test_test_functions_key_alike_over_unchanged_files() -> None:
    keys = _test_keys(_snapshot())
    assert all(isinstance(key, str) for key in keys.values())
    assert keys == _test_keys(_snapshot())


def test_parameter_cases_share_the_function_key() -> None:
    snapshot = _snapshot()
    unit = _test(snapshot, "test_double")
    assert isinstance(unit.subject, units.TestCase)
    cases = FrozenList(
        amend(
            unit, to(Unit, subject=amend(unit.subject, to(TestCase, case=case)))
        )
        for case in (None, "one", "two")
    )
    keys = unit_keys(cases, snapshot=snapshot)
    assert FrozenOrderedSet(keys.values()) == FrozenOrderedSet((
        entry(keys, unit),
    ))


def _broken(path_text: str) -> OrderedMapping[str, UnitKey]:
    errors = FrozenOrderedSet((repo_path(path_text),))
    revised_snapshot = amend(_snapshot(), to(Snapshot, syntax_errors=errors))
    return _test_keys(revised_snapshot)


def test_a_syntax_error_in_a_tests_closure_leaves_it_unparsed() -> None:
    assert _broken(CALC) == FrozenOrderedDict(
        (name, Unparsed(path=repo_path(CALC))) for name in TESTED
    )


def test_a_syntax_error_outside_every_closure_keeps_the_keys() -> None:
    assert _broken("other.py") == _test_keys(_snapshot())


def test_a_syntax_error_in_an_imported_module_leaves_it_unparsed() -> None:
    assert _broken(READY) == FrozenOrderedDict(
        (name, Unparsed(path=repo_path(READY))) for name in TESTED
    )


def test_a_raise_in_an_imported_package_init_rekeys_its_importers() -> None:
    assert _rekeyed((PACKAGE_INIT, "raise RuntimeError\n")) == TESTED


def test_a_failing_assignment_rekeys_the_tests_that_import_it() -> None:
    edited = entry(TEXTS, READY).replace("ready()\n", "1 / 0\n")
    assert _rekeyed((READY, edited)) == TESTED


def test_a_division_by_zero_in_an_unused_assignment_rekeys_importers() -> None:
    safe = _snapshot((READY, "N_READY = 1 / 1\n"))
    broken = _snapshot((READY, "N_READY = 1 / 0\n"))
    before, after = _test_keys(safe), _test_keys(broken)
    assert all(entry(before, name) != entry(after, name) for name in TESTED)


def test_a_function_called_to_initialize_a_constant_runs_on_import() -> None:
    edited = entry(TEXTS, READY).replace("return 1", "raise ValueError")
    assert _rekeyed((READY, edited)) == TESTED


def test_a_literal_added_to_a_reached_module_rekeys_nothing() -> None:
    added = 'LIMIT = ["a", "b", "c"]\n\n\ntype Size'
    assert _rekeyed(_calc("type Size", added)) == ()


def test_a_lazy_import_added_to_a_reached_module_rekeys_nothing() -> None:
    added = "import json\nlazy import sys\n"
    assert _rekeyed(_calc("import json\n", added)) == ()


def _imported(
    *added: FileImport,
    edits: Iterable[tuple[str, str]] = (),
) -> OrderedSequence[str]:
    before = _test_keys(_snapshot(*edits))
    snapshot = _snapshot(*edits, imports=FrozenList((*IMPORTS, *added)))
    after = _test_keys(snapshot)
    return FrozenList(
        name for name in TESTED if entry(before, name) != entry(after, name)
    )


def test_importing_a_module_the_tests_already_run_rekeys_nothing() -> None:
    assert (
        _imported(
            FileImport(owner=symbol(f"{TESTS}::<toplevel>"), target=READY)
        )
        == ()
    )


def test_importing_a_module_with_an_empty_top_level_rekeys_nothing() -> None:
    assert (
        _imported(
            FileImport(owner=symbol(f"{CALC}::<toplevel>"), target="other.py")
        )
        == ()
    )


def test_importing_a_module_with_loose_code_rekeys_its_importers() -> None:
    loose = ("other.py", 'def unrelated():\n    return 0\n\n\nprint("on")\n')
    imported = FileImport(
        owner=symbol(f"{CALC}::<toplevel>"), target="other.py"
    )
    assert _imported(imported, edits=(loose,)) == TESTED


def test_a_file_shadowing_an_import_of_reached_code_rekeys_its_tests() -> None:
    assert _rekeyed(("pkg/calc/__init__.py", "")) == TESTED


def _opened(snapshot: Snapshot) -> Keys:
    opened = Keys.opened(FakeApplication(snapshot=snapshot))
    assert isinstance(opened, Keys)
    return opened


def test_refreshed_keys_recheck_absent_imports_with_reused_definitions() -> (
    None
):
    original = _snapshot()
    keys = _opened(original)
    tests = FrozenList(_test(original, name) for name in TESTED)
    before = keys.analysis.static_unit_keys(tests)
    shadowed = _snapshot(("pkg/calc/__init__.py", ""))
    branched = amend(
        keys, to(Keys, application=FakeApplication(snapshot=shadowed))
    )
    refreshed = branched.refreshed()
    assert isinstance(refreshed, Keys)
    after = refreshed.analysis.static_unit_keys(tests)
    assert after == _opened(shadowed).analysis.static_unit_keys(tests)
    assert all(entry(after, test) != key for test, key in before.items())
    assert keys.analysis.static_unit_keys(tests) == before


def test_a_shadowing_file_was_an_absent_import_probe() -> None:
    before = _snapshot()
    after = _snapshot(("pkg/calc/__init__.py", ""))
    unit = _test(before, "test_double")
    [comparison] = _opened(before).analysis.compare(
        _opened(after), units=(unit,)
    )
    assert comparison.key_change == ChangedKey()
    assert comparison.changes is not None
    shadow = repo_path("pkg/calc/__init__.py")
    changed = entry(comparison.changes.lookups, shadow)
    assert changed.before is Presence.ABSENT
    assert changed.after is Presence.FILE
    assert comparison.before is not None
    assert comparison.before.support is not None
    assert any(
        isinstance(lookup, ImportProbes)
        and evidence.paths.get(shadow) is Presence.ABSENT
        for lookup, evidence in comparison.before.support.lookups.items()
    )


def test_a_removed_definition_remains_visible_in_the_old_check_support() -> (
    None
):
    before = _snapshot()
    changed_tests = TESTS_TEXT.replace("def test_double(", "def former_test(")
    after = _snapshot((TESTS, changed_tests))
    original = _test(before, "test_double")
    removed = UnitPair(before=original, after=None)
    [comparison] = _opened(before).analysis.compare(
        _opened(after), units=(removed,)
    )
    assert comparison.key_change == UnavailableKey()
    assert comparison.after is None
    assert comparison.changes is not None
    own = ReadFact(target=symbol(f"{TESTS}::test_double"), aspect=Aspect.BODY)
    changed = entry(comparison.changes.reads, own)
    assert changed.before
    assert changed.after is None


def test_a_name_added_to_a_used_import_rekeys_nothing() -> None:
    assert _rekeyed(_calc("import json\n", "import json, sys\n")) == ()


def test_a_used_name_bound_to_another_module_rekeys_its_users() -> None:
    renamed = _calc("import json\n", "import ujson as json\n")
    assert _rekeyed(renamed) == ("test_double",)


def test_a_module_imported_for_its_side_effects_rekeys_its_importers() -> None:
    assert _rekeyed((EFFECTS, "raise ImportError\n")) == TESTED


def _side_effect_keys(
    source: str,
    edited: tuple[str, str],
) -> OrderedMapping[str, UnitKey]:
    path, _ = edited
    parsed_source = source_of(TESTS, source=source.encode())
    items_imported_paths = FrozenList(imported_paths(parsed_source))
    imports = import_rows(
        items_imported_paths,
        names=FrozenList(),
        files=FrozenList((*TEXTS, path)),
        packages=NO_PACKAGES,
    )
    snapshot = _snapshot(
        (TESTS, source),
        edited,
        imports=FrozenList((*IMPORTS, *imports.files)),
    )
    return _test_keys(snapshot)


def _affected_by_import(source: str) -> OrderedSequence[str]:
    path = "pkg/local_effects.py"
    before = _side_effect_keys(source, (path, "print('before')\n"))
    after = _side_effect_keys(source, (path, "raise ImportError\n"))
    return FrozenList(
        name for name in TESTED if entry(before, name) != entry(after, name)
    )


def test_a_whole_module_import_inside_a_function_rekeys_only_its_owner() -> (
    None
):
    source = TESTS_TEXT.replace(
        "    assert double", "    import pkg.local_effects\n    assert double"
    )
    assert _affected_by_import(source) == ("test_double",)


LAZY_IMPORT: Final = "lazy from pkg.local_effects import run as act\n"


def test_a_lazy_import_rekeys_only_the_test_that_uses_its_alias() -> None:
    source = LAZY_IMPORT + TESTS_TEXT.replace(
        "    assert double", "    act()\n    assert double"
    )
    assert _affected_by_import(source) == ("test_double",)


def test_a_lazy_module_import_rekeys_only_the_test_that_reads_it() -> None:
    source = "lazy import pkg.local_effects as effects\n" + TESTS_TEXT.replace(
        "    assert Box", "    effects.run()\n    assert Box"
    )
    assert _affected_by_import(source) == ("test_box",)


def test_a_lazy_import_declaration_alone_runs_nothing() -> None:
    assert _affected_by_import(LAZY_IMPORT + TESTS_TEXT) == ()


def test_a_parameter_shadows_a_lazy_name_without_reading_it() -> None:
    setup = "def f(act):\n    return act()\n"
    assert _affected_by_import(LAZY_IMPORT + setup + TESTS_TEXT) == ()


def test_a_deferred_annotation_does_not_load_an_unused_import() -> None:
    setup = "def f(value: act) -> act:\n    return value\n"
    assert _affected_by_import(LAZY_IMPORT + setup + TESTS_TEXT) == ()


def test_explicit_import_keeps_the_module_eager_alongside_a_lazy_name() -> None:
    setup = "import pkg.local_effects\n"
    assert _affected_by_import(LAZY_IMPORT + setup + TESTS_TEXT) == TESTED


def test_a_sibling_in_a_lazy_from_import_does_not_load_the_other_module() -> (
    None
):
    setup = "lazy from pkg import local_effects, calc\n"
    source = TESTS_TEXT.replace("assert double", "assert calc.double")
    assert _affected_by_import(setup + source) == ()


def test_a_lazy_import_used_in_a_default_runs_while_defining_the_function() -> (
    None
):
    setup = "def f(value=act()):\n    pass\n"
    assert _affected_by_import(LAZY_IMPORT + setup + TESTS_TEXT) == TESTED


def test_a_lazy_decorator_runs_while_defining_the_function() -> None:
    setup = "@act\ndef f():\n    pass\n"
    assert _affected_by_import(LAZY_IMPORT + setup + TESTS_TEXT) == TESTED


def test_a_lazy_import_read_in_a_class_body_runs_at_definition() -> None:
    setup = "class Setup:\n    value = act()\n"
    assert _affected_by_import(LAZY_IMPORT + setup + TESTS_TEXT) == TESTED


def test_a_lazy_import_read_in_an_unused_method_stays_dormant() -> None:
    setup = "class Setup:\n    def later(self):\n        act()\n"
    assert _affected_by_import(LAZY_IMPORT + setup + TESTS_TEXT) == ()


def test_imports_in_a_class_body_run_when_the_module_defines_the_class() -> (
    None
):
    setup = "class Setup:\n    import pkg.local_effects\n\n"
    assert _affected_by_import(setup + TESTS_TEXT) == TESTED


def test_defining_a_class_does_not_run_its_methods_imports() -> None:
    setup = "class Setup:\n    def later(self):\n        import pkg.local_effects\n\n"
    assert _affected_by_import(setup + TESTS_TEXT) == ()


def test_a_body_edit_rekeys_the_tests_whose_closure_reaches_it() -> None:
    assert _rekeyed(_calc("value * 2", "value * 4")) == ("test_double",)


def test_a_member_of_a_reached_class_rekeys_its_tests() -> None:
    assert _rekeyed(_calc('return "base"', 'return "root"')) == ("test_box",)


def test_a_binding_a_reached_function_uses_rekeys_its_tests() -> None:
    assert _rekeyed(_calc("import json\n", "")) == ("test_double",)


def test_an_unrelated_import_in_a_reached_module_rekeys_nothing() -> None:
    assert _rekeyed(_calc("import json\n", "import json\nimport sys\n")) == ()


def test_a_parametrize_list_rekeys_its_test() -> None:
    edited = TESTS_TEXT.replace("[1, 2]", "[1, 3]")
    assert _rekeyed((TESTS, edited)) == ("test_double",)


def test_a_decorator_on_a_reached_function_rekeys_its_tests() -> None:
    assert _rekeyed(_calc("@cache\n", "@lru_cache\n")) == ("test_double",)


def test_a_type_alias_rekeys_the_tests_that_use_it() -> None:
    assert _rekeyed(_calc("Size = int", "Size = float")) == ("test_box",)


def test_another_alias_in_the_same_module_rekeys_nothing() -> None:
    assert _rekeyed(_calc("Label = str", "Label = bytes")) == ()


def test_a_module_no_test_reaches_rekeys_nothing() -> None:
    assert _rekeyed(("other.py", "def unrelated():\n    return 1\n")) == ()


def test_what_a_conftest_reaches_rekeys_every_test_under_it() -> None:
    assert _rekeyed(_calc("value * 3", "value * 6")) == TESTED


def test_a_conftest_on_the_tests_path_rekeys_every_test_under_it() -> None:
    assert _rekeyed((CONFTEST, "import pytest\n\nSEED = 2\n")) == TESTED


def test_an_enclosing_package_init_rekeys_every_test_under_it() -> None:
    assert _rekeyed((TESTS_INIT, "MARK = 2\n")) == TESTED


def test_the_pytest_config_rekeys_every_test() -> None:
    edited = entry(TEXTS, PYPROJECT).replace('"-q"', '"-x"')
    assert _rekeyed((PYPROJECT, edited)) == TESTED


def test_a_setting_pytest_does_not_read_rekeys_no_test() -> None:
    edited = entry(TEXTS, PYPROJECT).replace("80", "100")
    assert _rekeyed((PYPROJECT, edited)) == ()


def _setup_keys(snapshot: Snapshot) -> OrderedMapping[str, UnitKey]:
    wanted = FrozenOrderedDict(
        (
            name,
            Unit(
                check=PYTEST,
                subject=units.TestCase(
                    test=entry(snapshot.graph.by_id, symbol(name)), case=None
                ),
            ),
        )
        for name in SETUP_TESTED
    )
    items_values = FrozenList(wanted.values())
    found = unit_keys(items_values, snapshot=snapshot)
    return FrozenOrderedDict(
        (name, entry(found, unit)) for name, unit in wanted.items()
    )


def _setup_rekeyed(path_text: str, old: str, new: str) -> OrderedSequence[str]:
    text = entry(TEXTS, path_text)
    assert old in text
    before = _setup_keys(_snapshot())
    after = _setup_keys(_snapshot((path_text, text.replace(old, new))))
    return FrozenList(
        name
        for name in SETUP_TESTED
        if entry(before, name) != entry(after, name)
    )


def test_an_autouse_conftest_fixture_rekeys_every_test_under_it() -> None:
    edited = _setup_rekeyed(SETUP_CONFTEST, "return 1", "return 5")
    assert edited == UNDER_SETUP


def test_an_autouse_module_fixture_rekeys_the_tests_of_its_module() -> None:
    assert _setup_rekeyed(SETUP_MODULE, "return 4", "return 5") == (LOCAL,)


def test_an_autouse_class_fixture_rekeys_the_tests_of_its_class() -> None:
    assert _setup_rekeyed(SETUP_TESTS, "return 3", "return 5") == (MEMBER,)


def test_a_fixture_is_requested_by_its_declared_name() -> None:
    edited = _setup_rekeyed(SETUP_CONFTEST, "return []", "return [1]")
    assert edited == (LEDGER,)


def test_a_usefixtures_mark_rekeys_the_tests_it_marks() -> None:
    edited = _setup_rekeyed(SETUP_CONFTEST, "return 2", "return 5")
    assert edited == (AUDITED, MARKED, LOCAL)


def test_a_conftest_hook_rekeys_every_test_under_it() -> None:
    edited = _setup_rekeyed(SETUP_CONFTEST, "return None", "raise ValueError")
    assert edited == UNDER_SETUP


def _setup_changed(
    source: str,
    *extra: tuple[str, str],
    path_text: str,
) -> OrderedSequence[str]:
    before = _setup_keys(_snapshot(*extra, (path_text, source)))
    after = _setup_keys(
        _snapshot(
            *extra, (path_text, source.replace("return 42", "raise ValueError"))
        )
    )
    return FrozenList(
        name
        for name in SETUP_TESTED
        if entry(before, name) != entry(after, name)
    )


def test_a_test_module_hook_only_rekeys_tests_in_its_module() -> None:
    source = (
        SETUP_MODULE_TEXT
        + "\n\ndef pytest_generate_tests(metafunc):\n    return 42\n"
    )
    assert _setup_changed(source, path_text=SETUP_MODULE) == (LOCAL,)


def test_a_registered_plugin_hook_rekeys_the_tests_below_its_conftest() -> None:
    source = "def pytest_collection_modifyitems(items):\n    return 42\n"
    registered = SETUP_CONFTEST_TEXT + '\npytest_plugins = ("support.hooks",)\n'
    plugin = "src/support/hooks.py"
    assert _setup_changed(source, path_text=plugin) == ()
    assert (
        _setup_changed(
            source,
            (SETUP_CONFTEST, registered),
            path_text=plugin,
        )
        == UNDER_SETUP
    )


def test_an_inherited_autouse_fixture_only_rekeys_the_subclass() -> None:
    grouped = """class Base:
    @pytest.fixture(autouse=True)
    def shared(self):
        return 42


class Middle(Base):
    pass


class TestGrouped(Middle):"""
    source = SETUP_TESTS_TEXT.replace("class TestGrouped:", grouped)
    assert _setup_changed(source, path_text=SETUP_TESTS) == (MEMBER,)
    static = source.replace(
        "def test_member(self)", "@staticmethod\n    def test_member()"
    )
    assert _setup_changed(static, path_text=SETUP_TESTS) == (MEMBER,)


def test_a_mark_on_a_base_class_requests_a_fixture_for_its_subclass() -> None:
    grouped = """@pytest.fixture
def audit():
    return 42


@pytest.mark.usefixtures("audit")
class Base:
    pass


class TestGrouped(Base):"""
    source = SETUP_TESTS_TEXT.replace("class TestGrouped:", grouped)
    assert _setup_changed(source, path_text=SETUP_TESTS) == (MEMBER,)


def test_a_class_fixture_does_not_shadow_a_module_fixture_outside_the_class() -> (
    None
):
    shared = """@pytest.fixture
def selected():
    return 42


class TestGrouped:
    @pytest.fixture
    def selected(self):
        return 1
"""
    source = (
        SETUP_TESTS_TEXT
        .replace("class TestGrouped:", shared)
        .replace("test_ledger(ledger)", "test_ledger(ledger, selected)")
        .replace("test_member(self)", "test_member(self, selected)")
    )
    assert _setup_changed(source, path_text=SETUP_TESTS) == (LEDGER,)
    flipped = source.replace("return 42", "return 0").replace(
        "return 1", "return 42"
    )
    assert _setup_changed(flipped, path_text=SETUP_TESTS) == (MEMBER,)


def _setup_added(path_text: str) -> OrderedSequence[str]:
    assert path_text not in TEXTS
    before = _setup_keys(_snapshot())
    after = _setup_keys(_snapshot((path_text, "")))
    return FrozenList(
        name
        for name in SETUP_TESTED
        if entry(before, name) != entry(after, name)
    )


def test_a_tests_reads_probe_the_setup_files_it_found_absent() -> None:
    snapshot = _snapshot()
    unit = Unit(
        check=PYTEST,
        subject=units.TestCase(
            test=entry(snapshot.graph.by_id, symbol(LEDGER)), case=None
        ),
    )
    analysis = ReadAnalysis(snapshot)
    plan = analysis.plan(FrozenOrderedSet((unit,)))
    reads = entry(plan.found, unit)
    assert isinstance(reads, FrozenList)
    probed = FrozenOrderedSet(
        str(path)
        for read in reads
        if isinstance(read, Probe)
        for path in read.paths
    )
    assert "test/conftest.py" in probed
    assert "test/pytest.ini" in probed
    assert "test/sub/uv.lock" in probed
    assert "test/poetry.lock" in probed
    assert "Cargo.lock" in probed
    assert "test/sub/package-lock.json" in probed
    assert "test/sub/__init__.py" in probed
    assert "test/__init__.py" not in probed


def test_an_added_lockfile_rekeys_only_the_tests_that_probed_it() -> None:
    assert _setup_added("test/sub/uv.lock") == UNDER_SETUP
    assert _setup_added("test/sub/elsewhere/uv.lock") == ()


def test_an_added_conftest_rekeys_the_tests_whose_reads_probed_it() -> None:
    assert _setup_added("test/conftest.py") == SETUP_TESTED
    assert _setup_added("test/sub/deeper/conftest.py") == ()


def test_an_added_pytest_config_rekeys_the_tests_that_probed_it() -> None:
    assert _setup_added("test/sub/pytest.ini") == UNDER_SETUP
    assert _setup_added("test/sub/deeper/pytest.ini") == ()


def test_an_added_package_init_rekeys_the_tests_whose_walk_probed_it() -> None:
    assert _setup_added("test/sub/__init__.py") == UNDER_SETUP
    assert _setup_added("test/__init__.py") == (f"{OUTSIDE}::test_outside",)


def _bumped(name: str, *, version: str) -> tuple[str, str]:
    old = f'name = "{name}"\nversion = "{version}"'
    assert old in UV_LOCK_TEXT
    return UV_LOCK, UV_LOCK_TEXT.replace(old, f'{old[:-1]}.1"')


def test_a_package_reached_through_a_dependency_rekeys_its_tests() -> None:
    assert _rekeyed(_bumped("libyaml", version="0.2")) == ("test_double",)


def test_a_package_reached_through_an_extra_rekeys_its_tests() -> None:
    assert _rekeyed(_bumped("cffi", version="2.0")) == ("test_double",)


def test_a_package_the_closure_imports_rekeys_its_tests() -> None:
    assert _rekeyed(_bumped("pyyaml", version="6.0")) == ("test_double",)


def test_the_runner_and_its_dependencies_rekey_every_test() -> None:
    assert _rekeyed(_bumped("pytest", version="9.0")) == TESTED
    assert _rekeyed(_bumped("pluggy", version="1.0")) == TESTED


def test_a_pytest_plugin_rekeys_every_test() -> None:
    assert _rekeyed(_bumped("hypothesis", version="6.0")) == TESTED


def test_a_package_no_test_reaches_rekeys_no_test() -> None:
    assert _rekeyed(_bumped("ruff", version="0.1")) == ()


def _interface_key(*edits: tuple[str, str]) -> UnitKey:
    snapshot = _snapshot(*edits)
    check = amend(_tool("basedpyright"), to(Check, reach=Interface()))
    unit = Unit(
        check=check, subject=InFile(file=tracked_file(snapshot.tree, CALC))
    )
    return entry(unit_keys((unit,), snapshot=snapshot), unit)


def test_a_package_its_file_imports_rekeys_an_interface() -> None:
    assert _interface_key(_bumped("pyyaml", version="6.0")) != _interface_key()
    assert _interface_key(_bumped("libyaml", version="0.2")) != _interface_key()


def test_a_package_its_file_does_not_import_keeps_an_interface() -> None:
    assert _interface_key(_bumped("ruff", version="0.1")) == _interface_key()


def _mutant(snapshot: Snapshot, *, occurrence: int = 0) -> Unit:
    found = entry(snapshot.graph.by_id, symbol(f"{CALC}::double"))
    mutation = Mutation(change=DOUBLED, occurrence=occurrence)
    return Unit(check=MUTMUT, subject=Mutant(symbol=found, mutation=mutation))


def _mutant_key(*edits: tuple[str, str], occurrence: int = 0) -> UnitKey:
    snapshot = _snapshot(*edits)
    unit = _mutant(snapshot, occurrence=occurrence)
    return entry(unit_keys((unit,), snapshot=snapshot), unit)


def test_a_mutants_candidates_are_the_tests_whose_closure_reaches_it() -> None:
    snapshot = _snapshot()
    double = entry(snapshot.graph.by_id, symbol(f"{CALC}::double"))
    new_keying = keying(Reach(snapshot))
    found = candidates(double, keying=new_keying)
    assert found == (_test(snapshot, "test_double").subject,)


def test_what_a_conftest_reaches_has_every_test_under_it_as_candidate() -> None:
    snapshot = _snapshot()
    triple = entry(snapshot.graph.by_id, symbol(f"{CALC}::triple"))
    new_keying = keying(Reach(snapshot))
    found = candidates(triple, keying=new_keying)
    assert found == FrozenList(_test(snapshot, name).subject for name in TESTED)


def test_importers_are_candidates_for_a_function_that_initializes_a_constant() -> (
    None
):
    snapshot = _snapshot()
    ready = entry(snapshot.graph.by_id, symbol(f"{READY}::ready"))
    new_keying = keying(Reach(snapshot))
    found = candidates(ready, keying=new_keying)
    assert found == FrozenList(_test(snapshot, name).subject for name in TESTED)


def test_a_mutant_keys_alike_over_unchanged_files() -> None:
    found = _mutant_key()
    assert isinstance(found, str)
    assert found == _mutant_key()


def test_a_mutant_key_follows_its_body() -> None:
    assert _mutant_key(_calc("value * 2", "value * 4")) != _mutant_key()


def test_a_mutant_key_follows_its_mutation() -> None:
    assert _mutant_key(occurrence=1) != _mutant_key()


def test_a_mutant_key_follows_a_candidate_tests_key() -> None:
    assert _mutant_key((TESTS, DOUBLE_EDITED)) != _mutant_key()


def test_a_mutant_key_stays_when_a_test_that_cannot_reach_it_changes() -> None:
    assert _mutant_key((TESTS, BOX_EDITED)) == _mutant_key()


def _triple_unit(snapshot: Snapshot) -> Unit:
    found = entry(snapshot.graph.by_id, symbol(f"{CALC}::triple"))
    mutation = Mutation(change=TRIPLED, occurrence=0)
    return Unit(check=MUTMUT, subject=Mutant(symbol=found, mutation=mutation))


def _static_mutant(unit: Unit, *, snapshot: Snapshot) -> MutantKeys:
    analysis = ReadAnalysis(snapshot)
    keyed = analysis.key((unit,))
    keys = entry(keyed_mutants(keyed, units=(unit,), pins=snapshot.pins), unit)
    assert isinstance(keys, MutantKeys)
    return keys


def _tripled(snapshot: Snapshot) -> MutantKeys:
    return _static_mutant(_triple_unit(snapshot), snapshot=snapshot)


def _configured_mutant(*edits: tuple[str, str]) -> MutantKeys:
    snapshot = _snapshot(*edits)
    config = Settings(
        of=Exactly(file=tracked_file(snapshot.tree, PYPROJECT)),
        under=ROOT_KEY,
    )
    unit = _mutant(snapshot)
    check = amend(unit.check, to(Check, config=FrozenList((config,))))
    configured = amend(unit, to(Unit, check=check))
    return _static_mutant(configured, snapshot=snapshot)


def test_mutation_settings_rekey_exact_kills_and_survivors() -> None:
    default = _configured_mutant()
    edited = _configured_mutant((PYPROJECT, PYPROJECT_TEXT.replace("80", "90")))
    assert default.full != edited.full
    assert default.kills
    assert edited.kills
    assert not FrozenOrderedSet(default.kills.values()) & FrozenOrderedSet(
        edited.kills.values()
    )


def test_mutator_and_test_adapter_edits_rekey_exact_kills_and_survivors() -> (
    None
):
    def keyed(*edits: tuple[str, str]) -> MutantKeys:
        snapshot = _snapshot(*edits)
        mutator = entry(snapshot.graph.by_id, symbol("mutator.py::run"))
        tester = entry(snapshot.graph.by_id, symbol("tester.py::run"))
        test_check = amend(
            PYTEST,
            to(
                Check,
                rule=RuleGroup(
                    rules=FrozenList((
                        RuleTool(id=RuleId("pytest")),
                        RuleCode(symbol=tester),
                    ))
                ),
            ),
        )
        unit = _mutant(snapshot)
        adapted = amend(
            unit.check,
            to(
                Check,
                rule=RuleGroup(
                    rules=FrozenList((
                        RuleTool(id=RuleId("mutmut")),
                        RuleCode(symbol=mutator),
                    ))
                ),
                reach=Composed(by=test_check),
            ),
        )
        adapted_unit = amend(unit, to(Unit, check=adapted))
        return _static_mutant(adapted_unit, snapshot=snapshot)

    source = "def run():\n    return 1\n"
    changed = source.replace("1", "2")
    before = keyed(("mutator.py", source), ("tester.py", source))
    for after in (
        keyed(("mutator.py", changed), ("tester.py", source)),
        keyed(("mutator.py", source), ("tester.py", changed)),
    ):
        assert before.full != after.full
        assert before.kills
        assert after.kills
        assert not FrozenOrderedSet(before.kills.values()) & FrozenOrderedSet(
            after.kills.values()
        )


def _kept(
    fate: Callable[[Snapshot], Fate],
    *edits: tuple[str, str],
) -> Kept | None:
    before = _snapshot()
    noted = noting(
        FrozenOrderedDict(((_tripled(before), fate(before)),)),
        commit=Commit("c1"),
    )
    tripled = _tripled(_snapshot(*edits))
    new_noted = FrozenOrderedDict[Key, Noted | None](noted.items())
    return kept(
        tripled,
        noted=new_noted,
    )


def _killed(snapshot: Snapshot) -> Fate:
    return Killed(by=_test(snapshot, "test_double"))


def _survived(_: Snapshot) -> Fate:
    return SURVIVED


def _timed_out(_: Snapshot) -> Fate:
    return TimedOut()


def test_a_kill_is_kept_while_another_candidate_changes() -> None:
    kept_kill = _kept(_killed, (TESTS, BOX_EDITED))
    assert kept_kill == Killed(by=_test(_snapshot(), "test_double"))


def test_a_changed_killing_test_reruns_the_mutant() -> None:
    assert _kept(_killed, (TESTS, DOUBLE_EDITED)) is None


def test_a_survivor_is_kept_under_its_full_key() -> None:
    assert _kept(_survived) == SURVIVED


def test_a_survivor_reruns_when_any_candidate_changes() -> None:
    assert _kept(_survived, (TESTS, BOX_EDITED)) is None


def _contradictory(
    keys: MutantKeys,
    *,
    before: Snapshot,
) -> OrderedMapping[Key, Observed]:
    killed = noting(
        FrozenOrderedDict(((keys, _killed(before)),)), commit=Commit("c1")
    )
    survived = noting(
        FrozenOrderedDict(((keys, SURVIVED),)), commit=Commit("c2")
    )
    return FrozenOrderedDict((*killed.items(), *survived.items()))


def test_a_matching_survivor_and_a_killing_witness_require_a_fresh_run() -> (
    None
):
    before = _snapshot()
    keys = _tripled(before)
    both = FrozenOrderedDict[Key, Noted | None](
        _contradictory(keys, before=before).items()
    )
    assert kept(keys, noted=both) is None
    other = _tripled(_snapshot((TESTS, BOX_EDITED)))
    assert kept(other, noted=both) == _killed(before)


def test_conflicting_killing_evidence_cannot_confirm_a_survivor() -> None:
    before = _snapshot()
    keys = _tripled(before)
    both = _contradictory(keys, before=before)
    conflict = NonDeterministic(observed=FrozenList(both.values()))
    for disputed in both:
        reported = FrozenOrderedDict[Key, Noted | None](
            (key, conflict if key == disputed else observed)
            for key, observed in both.items()
        )
        assert kept(keys, noted=reported) is None


def _reject_test(keys: Keys, name: str) -> Key:
    candidate = entry(_test_keys(keys.session), name)
    assert isinstance(candidate, str)
    keys.application.outcomes.reject_reads((candidate,))
    return candidate


def _assert_rejected_kill(keys: Keys, *, killer: Key) -> None:
    unit = _triple_unit(keys.session)
    explained = entry(keys.analysis.explain((unit,)), unit)
    assert explained.mutation is not None
    assert explained.mutation.kept is None
    candidate = entry(
        explained.mutation.candidates, _test(keys.session, "test_double")
    )
    assert candidate.rejection is not None
    assert candidate.rejection.key == killer
    assert FrozenOrderedSet(explained.rejected_tests()) == FrozenOrderedSet((
        _test(keys.session, "test_box"),
        _test(keys.session, "test_double"),
    ))
    assert candidate.kill is not None
    assert candidate.kill.outcome == Observed(
        outcome=Passed(), commit=Commit("c1")
    )


def test_rejecting_an_input_invalidates_only_kills_that_needed_that_test() -> (
    None
):
    snapshot = _snapshot()
    keys = _opened(snapshot)
    mutation = _tripled(snapshot)
    unit = _triple_unit(snapshot)
    repeated = FrozenOrderedDict(((unit, mutation),))
    killed = _killed(snapshot)
    keys.observe_fates(
        FrozenOrderedDict(((mutation, killed),)), commit=Commit("c1")
    )
    _ = _reject_test(keys, "test_box")
    assert entry(keys.kept(repeated), unit) == killed
    first = entry(keys.analysis.explain((unit,)), unit)
    assert first.mutation is not None
    assert first.mutation.kept == killed
    assert FrozenList(first.rejected_tests()) == (_test(snapshot, "test_box"),)
    killer = _reject_test(keys, "test_double")
    assert _tripled(snapshot) == mutation
    _assert_rejected_kill(keys, killer=killer)
    assert keys.kept(repeated) == FrozenOrderedDict(((unit, None),))


def test_a_survivor_loses_reuse_if_any_candidate_had_an_undeclared_read() -> (
    None
):
    snapshot = _snapshot()
    keys = _opened(snapshot)
    mutation = _tripled(snapshot)
    unit = _triple_unit(snapshot)
    repeated = FrozenOrderedDict(((unit, mutation),))
    keys.observe_fates(
        FrozenOrderedDict(((mutation, SURVIVED),)), commit=Commit("c1")
    )
    assert entry(keys.kept(repeated), unit) == SURVIVED
    candidate = _reject_test(keys, "test_box")
    explained = entry(keys.analysis.explain((unit,)), unit)
    assert explained.mutation is not None
    assert explained.mutation.kept is None
    assert isinstance(explained.outcome, Observed)
    test = _test(snapshot, "test_box")
    rejected = entry(keys.analysis.explain((test,)), test)
    assert rejected.rejection is not None
    assert rejected.rejection.key == candidate
    assert FrozenList(rejected.rejected_tests()) == (test,)
    assert rejected.outcome is None
    assert keys.kept(repeated) == FrozenOrderedDict(((unit, None),))


def test_one_always_run_candidate_cannot_make_an_unindexed_kill_reusable() -> (
    None
):
    initial = _snapshot()
    excluded = symbol(f"{TESTS}::test_box")
    declarations = amend(
        initial.declarations,
        to(Declarations, always=FrozenOrderedSet((excluded,))),
    )
    snapshot = amend(
        initial,
        to(
            Snapshot,
            declarations=declarations,
        ),
    )
    keys = _opened(snapshot)
    profile = RunnerProfile(
        recipe=repo_path(PYPROJECT),
        inputs=FrozenOrderedDict(
            (effect, FixedInput()) for effect in InputEffect
        ),
    )
    check = amend(
        PYTEST,
        to(
            Check,
            invocation=Invocation(arguments=FrozenList(("pytest",))),
            execution=profile,
        ),
    )
    base = _triple_unit(snapshot)
    new_check = amend(
        base.check,
        to(
            Check,
            reach=Composed(by=check),
            execution=profile,
            invocation=Invocation(arguments=FrozenList(("mutmut",))),
        ),
    )
    unit = amend(
        base,
        to(
            Unit,
            check=new_check,
        ),
    )
    details = entry(keys.analysis.explain((unit,), enforced=(profile,)), unit)
    assert details.key == AlwaysRuns(test=excluded)
    assert details.mutation is not None
    assert len(details.mutation.candidates) == 2
    decision = entry(keys.mutant_keys((unit,), enforced=(profile,)), unit)
    assert isinstance(decision, AlwaysRuns)
    assert Limit.SOURCE_COVERAGE in decision.limits
    assert details.execution == decision


def test_a_mutation_explanation_requires_all_candidate_keys_for_a_survivor() -> (
    None
):
    snapshot = _snapshot()
    before = _opened(snapshot)
    after = amend(before, to(Keys, session=_snapshot((TESTS, BOX_EDITED))))
    unit = _triple_unit(snapshot)
    mutant = _tripled(snapshot)
    survivor = Commit("survived")
    before.observe_fates(
        FrozenOrderedDict(((mutant, SURVIVED),)), commit=survivor
    )

    [changed] = before.analysis.compare(after, units=(unit,))
    assert changed.key_change == ChangedKey()
    assert changed.before is not None
    assert changed.after is not None
    assert changed.before.mutation is not None
    assert changed.after.mutation is not None
    assert changed.before.mutation.kept == SURVIVED
    assert changed.after.mutation.kept is None
    assert changed.after.outcome is None
    assert changed.changes is not None
    edited = ReadFact(target=symbol(f"{TESTS}::test_box"), aspect=Aspect.BODY)
    assert edited in changed.changes.reads
    assert FrozenOrderedSet(
        changed.after.mutation.candidates
    ) == FrozenOrderedSet(_test(after.session, name) for name in TESTED)


def test_a_mutation_explanation_traces_a_kill_to_the_matching_test() -> None:
    snapshot = _snapshot()
    before = _opened(snapshot)
    after = amend(before, to(Keys, session=_snapshot((TESTS, BOX_EDITED))))
    unit = _triple_unit(snapshot)
    mutant = _tripled(snapshot)
    killer = _test(snapshot, "test_double")
    killed = Killed(by=killer)
    origin = Commit("killed")
    before.observe_fates(FrozenOrderedDict(((mutant, killed),)), commit=origin)
    explained = entry(after.analysis.explain((unit,)), unit)
    assert explained.key == entry(
        after.analysis.static_unit_keys((unit,)), unit
    )
    assert explained.mutation is not None
    assert explained.mutation.kept == killed
    kill = entry(explained.mutation.candidates, killer).kill
    assert kill is not None
    assert kill.outcome == Observed(outcome=Passed(), commit=origin)


def test_a_timeout_is_never_kept() -> None:
    assert _kept(_timed_out) is None


def test_a_test_reach_on_a_file_comes_back_unsupported() -> None:
    snapshot = _snapshot()
    subject = InFile(file=tracked_file(snapshot.tree, TESTS))
    unit = Unit(check=PYTEST, subject=subject)
    assert unit_keys((unit,), snapshot=snapshot) == FrozenOrderedDict((
        (unit, Unsupported(reach=Recorded(), subject=subject)),
    ))


def _named(*edits: tuple[str, str]) -> UnitKey:
    snapshot = _snapshot(*edits)
    file = tracked_file(snapshot.tree, TESTS)
    unit = Unit(check=PYTEST, subject=NamedTest(file=file, name=""))
    return entry(unit_keys((unit,), snapshot=snapshot), unit)


def test_a_named_test_file_keys_by_what_its_definitions_reach() -> None:
    assert _named(_calc('return "base"', 'return "root"')) != _named()
    assert _named(("other.py", "def unrelated():\n    return 1\n")) == _named()


def test_map_names_the_killing_test_and_keeps_execution_limits() -> None:
    snapshot = _snapshot()
    before = _opened(snapshot)
    unit = _triple_unit(snapshot)
    mutant = _tripled(snapshot)
    before.observe_fates(
        FrozenOrderedDict(((mutant, _killed(snapshot)),)), commit=Commit("kill")
    )
    after = amend(before, to(Keys, session=_snapshot((TESTS, BOX_EDITED))))
    run = MapRun(base="before", units=FrozenList((unit,)))
    [found] = verification_map(before, after, run=run).checks
    assert found.reason.startswith("Run check")
    assert "execution profile" in found.reason
    assert "test_double" in found.reason
    assert found.origin == "kill"
    assert "test_double" in found.previous_result
    _ = _reject_test(after, "test_double")
    [rejected] = verification_map(before, after, run=run).checks
    assert not rejected.origin
    assert "rejected" in rejected.reason


def test_map_distinguishes_a_surviving_mutation_from_a_new_candidate_set() -> (
    None
):
    snapshot = _snapshot()
    before = _opened(snapshot)
    unit = _triple_unit(snapshot)
    before.observe_fates(
        FrozenOrderedDict(((_tripled(snapshot), SURVIVED),)),
        commit=Commit("survived"),
    )
    run = MapRun(base="before", units=FrozenList((unit,)))
    [same] = verification_map(before, before, run=run).checks
    assert "survived" in same.reason
    assert same.origin == "survived"
    after = amend(before, to(Keys, session=_snapshot((TESTS, BOX_EDITED))))
    [changed] = verification_map(before, after, run=run).checks
    assert "survived" in changed.previous_result
    assert "survived" not in changed.reason
    assert not changed.origin
