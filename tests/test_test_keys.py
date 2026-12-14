from collections.abc import Callable
from dataclasses import replace
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict

from librarian.core import units
from librarian.core.digests import Digest
from librarian.core.edges import Edge, EdgeKind
from librarian.core.holds import Commit, unit_key, unit_keys_for_tests
from librarian.core.keys import Indexed, Key, KeySession, Version
from librarian.core.lockfiles import Configs
from librarian.core.mutants import (
    Killed,
    MutantKeys,
    Survived,
    TimedOut,
    kept,
    mutations,
    noting,
)
from librarian.core.outcomes import Finding
from librarian.core.reaches import candidates, mutant_keys, unit_keys
from librarian.core.selection import Graph, import_graph
from librarian.core.settings import config_settings
from librarian.core.symbols import extract
from librarian.core.tree import file_tree
from librarian.core.units import (
    Change,
    Check,
    Composed,
    InFile,
    Mutant,
    Mutation,
    NamedTest,
    Recorded,
    RuleTool,
    Tool,
    ToolName,
    Unit,
    Unsupported,
)
from librarian.shell.manifests import read_config
from tests.support import (
    PROVENANCE,
    entry,
    regular,
    repo_path,
    symbol,
    tracked_file,
)
lazy from librarian.core.mutants import Fate, Kept
lazy from librarian.core.reaches import UnitKey

PYPROJECT: Final = "pyproject.toml"
CALC: Final = "pkg/calc.py"
CONFTEST: Final = "tests/conftest.py"
TESTS_INIT: Final = "tests/__init__.py"
TESTS: Final = "tests/test_calc.py"
CALC_TEXT: Final = """import json
from os import path


class Base:
    kind = "base"

    def name(self):
        return "base"


class Box(Base):
    def size(self):
        return 1


def double(value):
    return json.dumps(value * 2)


def triple(value):
    return value * 3
"""
TESTS_TEXT: Final = """def test_double():
    assert double(1) == "2"


def test_box():
    assert Box().size() == 1
"""
PYPROJECT_TEXT: Final = (
    '[tool.pytest.ini_options]\naddopts = "-q"\n\n'
    "[tool.ruff]\nline-length = 80\n"
)
TEXTS: Final[FrozenOrderedDict[str, str]] = FrozenOrderedDict((
    (PYPROJECT, PYPROJECT_TEXT),
    ("pkg/__init__.py", ""),
    (CALC, CALC_TEXT),
    ("other.py", "def unrelated():\n    return 0\n"),
    (CONFTEST, "import pytest\n\nSEED = 1\n"),
    (TESTS_INIT, "MARK = 1\n"),
    (TESTS, TESTS_TEXT),
))
TESTED: Final = ("test_double", "test_box")
DOUBLED: Final = Change(replaced="value * 2", replacement="value / 2")
TRIPLED: Final = Change(replaced="value * 3", replacement="value / 3")
BOX_EDITED: Final = TESTS_TEXT.replace("size() == 1", "size() != 2")
DOUBLE_EDITED: Final = TESTS_TEXT.replace('== "2"', '!= "3"')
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
    _edge(f"{CONFTEST}::SEED", f"{CALC}::triple", kind=EdgeKind.CALL),
)


def _session(*edits: tuple[str, str]) -> KeySession:
    texts = FrozenOrderedDict((*TEXTS.items(), *edits))
    tree = file_tree(FrozenList(map(repo_path, texts)))
    pyproject = repo_path(PYPROJECT)
    found = FrozenList(
        each
        for path, text in texts.items()
        if path.endswith(".py")
        for each in extract(repo_path(path), source=text.encode()).values()
    )
    graph = Graph.of(
        import_graph((), tree=tree),
        symbols=found,
        edges=EDGES,
        configs=Configs.of(
            FrozenOrderedDict((
                (
                    pyproject,
                    config_settings(
                        read_config(pyproject, text=entry(texts, PYPROJECT)),
                        content=Digest(entry(texts, PYPROJECT)),
                    ),
                ),
            ))
        ),
    )
    return KeySession(
        tree=tree,
        graph=graph,
        digests=FrozenOrderedDict(
            (repo_path(path), regular(text)) for path, text in texts.items()
        ),
        provenance=PROVENANCE,
    )


def _tool(name: str) -> Check:
    return Check(
        tool=Tool(name=ToolName(name), version=Version("1.0.0")),
        rule=RuleTool(id=name),
        config=FrozenList(),
        reach=Recorded(),
    )


PYTEST: Final = _tool("pytest")
MUTMUT: Final = replace(_tool("mutmut"), reach=Composed(by=PYTEST))


def _test(session: KeySession, name: str) -> Unit:
    test = entry(session.graph.by_id, symbol(f"{TESTS}::{name}"))
    return Unit(check=PYTEST, subject=units.TestCase(test=test, case=None))


def _test_keys(session: KeySession) -> FrozenOrderedDict[str, UnitKey]:
    wanted = FrozenOrderedDict((name, _test(session, name)) for name in TESTED)
    found = unit_keys(FrozenList(wanted.values()), session=session)
    return FrozenOrderedDict(
        (name, entry(found, unit)) for name, unit in wanted.items()
    )


def _rekeyed(*edits: tuple[str, str]) -> FrozenList[str]:
    before, after = _test_keys(_session()), _test_keys(_session(*edits))
    return FrozenList(
        name for name in TESTED if entry(before, name) != entry(after, name)
    )


def _calc(old: str, new: str) -> tuple[str, str]:
    assert old in CALC_TEXT
    return CALC, CALC_TEXT.replace(old, new)


def test_overlapping_test_closures_have_the_same_keys_together_and_alone() -> (
    None
):
    session = _session()
    tests = FrozenList(_test(session, name) for name in TESTED)
    assert unit_keys(tests, session=session) == FrozenOrderedDict(
        pair
        for test in tests
        for pair in unit_keys((test,), session=session).items()
    )


def test_test_functions_key_alike_over_unchanged_files() -> None:
    keys = _test_keys(_session())
    assert all(isinstance(key, str) for key in keys.values())
    assert keys == _test_keys(_session())


def test_a_body_edit_rekeys_the_tests_whose_closure_reaches_it() -> None:
    assert _rekeyed(_calc("value * 2", "value * 4")) == ("test_double",)


def test_a_member_of_a_reached_class_rekeys_its_tests() -> None:
    assert _rekeyed(_calc('return "base"', 'return "root"')) == ("test_box",)


def test_a_binding_a_reached_function_uses_rekeys_its_tests() -> None:
    assert _rekeyed(_calc("import json\n", "")) == ("test_double",)


def test_an_unrelated_import_in_a_reached_module_rekeys_nothing() -> None:
    assert _rekeyed(_calc("import json\n", "import json\nimport sys\n")) == ()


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


def _mutant(session: KeySession, *, occurrence: int = 0) -> Unit:
    found = entry(session.graph.by_id, symbol(f"{CALC}::double"))
    mutation = Mutation(change=DOUBLED, occurrence=occurrence)
    return Unit(check=MUTMUT, subject=Mutant(symbol=found, mutation=mutation))


def _mutant_key(*edits: tuple[str, str], occurrence: int = 0) -> UnitKey:
    session = _session(*edits)
    unit = _mutant(session, occurrence=occurrence)
    return entry(unit_keys((unit,), session=session), unit)


def test_a_mutants_candidates_are_the_tests_whose_closure_reaches_it() -> None:
    session = _session()
    double = entry(session.graph.by_id, symbol(f"{CALC}::double"))
    found = candidates(double, session=session)
    assert found == (_test(session, "test_double").subject,)


def test_what_a_conftest_reaches_has_every_test_under_it_as_candidate() -> None:
    session = _session()
    triple = entry(session.graph.by_id, symbol(f"{CALC}::triple"))
    found = candidates(triple, session=session)
    assert found == FrozenList(_test(session, name).subject for name in TESTED)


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


def test_adding_a_mutation_leaves_the_other_mutations_named_alike() -> None:
    changes = (DOUBLED, Change(replaced="2", replacement="3"), DOUBLED)
    added = Change(replaced="json", replacement="None")
    assert mutations((added, *changes))[1:] == mutations(changes)


def test_a_repeated_change_is_named_by_its_occurrence() -> None:
    assert mutations((DOUBLED, DOUBLED)) == (
        Mutation(change=DOUBLED, occurrence=0),
        Mutation(change=DOUBLED, occurrence=1),
    )


def test_batched_kill_keys_match_individual_keys() -> None:
    session = _session()
    found = entry(session.graph.by_id, symbol(f"{CALC}::triple"))
    change = Change(replaced='"café"', replacement="'\\n'")
    mutation = Mutation(change=change, occurrence=1)
    unit = Unit(check=MUTMUT, subject=Mutant(symbol=found, mutation=mutation))
    reads = (Key("b"), Key("a"), Key("b"))
    provenance = replace(
        session.provenance, index=Indexed(commands=FrozenList(("python -m example",)))
    )
    assert unit_keys_for_tests(unit, reads=reads, provenance=provenance) == (
        FrozenOrderedDict(
            (read, unit_key(unit, reads=(read,), provenance=provenance))
            for read in reads
        )
    )


def _tripled(session: KeySession) -> MutantKeys:
    found = entry(session.graph.by_id, symbol(f"{CALC}::triple"))
    mutation = Mutation(change=TRIPLED, occurrence=0)
    unit = Unit(check=MUTMUT, subject=Mutant(symbol=found, mutation=mutation))
    keys = entry(mutant_keys((unit,), session=session), unit)
    assert isinstance(keys, MutantKeys)
    return keys


def _kept(
    fate: Callable[[KeySession], Fate], *edits: tuple[str, str]
) -> Kept | None:
    before = _session()
    noted = noting({_tripled(before): fate(before)}, commit=Commit("c1"))
    return kept(_tripled(_session(*edits)), noted=noted)


def _killed(session: KeySession) -> Fate:
    return Killed(by=_test(session, "test_double"))


def _survived(_: KeySession) -> Fate:
    return SURVIVED


def _timed_out(_: KeySession) -> Fate:
    return TimedOut()


def test_a_kill_is_kept_while_another_candidate_changes() -> None:
    kept_kill = _kept(_killed, (TESTS, BOX_EDITED))
    assert kept_kill == Killed(by=_test(_session(), "test_double"))


def test_a_changed_killing_test_reruns_the_mutant() -> None:
    assert _kept(_killed, (TESTS, DOUBLE_EDITED)) is None


def test_a_survivor_is_kept_under_its_full_key() -> None:
    assert _kept(_survived) == SURVIVED


def test_a_survivor_reruns_when_any_candidate_changes() -> None:
    assert _kept(_survived, (TESTS, BOX_EDITED)) is None


def test_a_timeout_is_never_kept() -> None:
    assert _kept(_timed_out) is None


def test_a_test_reach_on_a_file_comes_back_unsupported() -> None:
    session = _session()
    subject = InFile(file=tracked_file(session.tree, TESTS))
    unit = Unit(check=PYTEST, subject=subject)
    assert unit_keys((unit,), session=session) == FrozenOrderedDict((
        (unit, Unsupported(reach=Recorded(), subject=subject)),
    ))


def _named(*edits: tuple[str, str]) -> UnitKey:
    session = _session(*edits)
    file = tracked_file(session.tree, TESTS)
    unit = Unit(check=PYTEST, subject=NamedTest(file=file, name=""))
    return entry(unit_keys((unit,), session=session), unit)


def test_a_named_test_file_keys_by_what_its_definitions_reach() -> None:
    assert _named(_calc('return "base"', 'return "root"')) != _named()
    assert _named(("other.py", "def unrelated():\n    return 1\n")) == _named()
