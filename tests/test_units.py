from dataclasses import replace
from pathlib import Path
from typing import Final
lazy from collections.abc import Callable, Iterable

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.result import raised
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core import execution, tree, units, verification
from librarian.core.declarations import AlwaysRuns, Limit
from librarian.core.digests import Digest
from librarian.core.edges import Edge, EdgeKind, Site
from librarian.core.explanations import ChangedKey, UnchangedKey
from librarian.core.hermetic import (
    FixedInput,
    InputEffect,
    Isolation,
    MissingProfile,
    ProfileInputUnavailable,
    ProfileUnavailable,
    PytestProfile,
    RequiresExecution,
    RunnerProfile,
    VersionedInput,
)
from librarian.core.holds import Aspect, Commit, ReadFact
from librarian.core.indexers import detected, indexer_pins
from librarian.core.keys import (
    Indexed,
    Invocation,
    Key,
    Part,
    Snapshot,
    Version,
)
from librarian.core.lockfiles import Configs
from librarian.core.outcomes import (
    Evidence,
    Failed,
    Finding,
    NonDeterministic,
    Observed,
    Passed,
)
from librarian.core.python_bindings import ModuleName
from librarian.core.selection import (
    Exactly,
    Graph,
    Named,
    Settings,
    UnknownName,
    Unparsed,
    import_graph,
)
from librarian.core.settings import KeyPath, config_settings, key_path
from librarian.core.symbols import extract
from librarian.core.tree import (
    NotADirectory,
    Untracked,
    file_tree,
)
from librarian.core.units import (
    Change,
    Check,
    Composed,
    InFile,
    InPart,
    Interface,
    Local,
    Mutant,
    Mutation,
    Recorded,
    RuleCode,
    RuleFile,
    RuleGroup,
    RuleId,
    RuleTool,
    Tool,
    ToolName,
    Unit,
    Unsupported,
    Whole,
)
from librarian.shell.interfaces.library import Keys
from librarian.shell.interfaces.verification import Checks, Driver, Reply
from librarian.shell.manifests import read_config
from librarian.shell.pytest_audit import PytestAudit, PytestRun
from librarian.shell.pytest_audit_trail import (
    READ_TRAIL,
    Case,
    CaseResult,
    ReadTrail,
)
from tests.fakes import FakeApplication, FakeOpener, FakeOutcomes
from tests.support import (
    PINS,
    entry,
    repo_path,
    symbol,
    tracked_file,
    written,
)
lazy from librarian.core.reaches import UnitKey
lazy from librarian.core.units import Reach, Rule, Subject

DOUBLED: Final = Change(replaced="1", replacement="2")
ROOT: Final = Path("/repo")
PYPROJECT: Final = "pyproject.toml"
LONG: Final = "rules/long.yml"
PRINTS: Final = "rules/print.yml"
RULES: Final = LONG, PRINTS
SUBJECTS: Final = "a.py", "b.py"
CODE: Final = "checks.py"
TEST_HELPER: Final = "tests/test_helper.py"
TEST_OTHER: Final = "tests/test_other.py"
LIB: Final = "lib.py"
MID: Final = "mid.py"
APP: Final = "app.py"
INTERFACED: Final = LIB, MID, APP
LIB_TEXT: Final = (
    "def f(x: int) -> int:\n    return x\n\n\nclass Shape:\n    pass\n"
)
MID_TEXT: Final = "def wrap(x: int = f(0)) -> int:\n    return x\n"
RULE: Final = b"def rule():\n    return helper()\n\n\ndef helper():\n    return 1\n\n\ndef other():\n    return 2\n"
HELPER_TESTS: Final = """def test_helper():
    assert helper() == 1


def test_plain():
    assert True
"""
TEXTS: Final[FrozenOrderedDict[str, str]] = FrozenOrderedDict((
    (
        PYPROJECT,
        "[tool.ruff]\nline-length = 80\n\n[tool.mypy]\nstrict = true\n",
    ),
    (LONG, "id: long\n"),
    (PRINTS, "id: print\n"),
    ("a.py", "x = 1\n"),
    ("b.py", "y = 2\n"),
    ("c.py", "z = 3\n"),
    (CODE, RULE.decode()),
    (TEST_HELPER, HELPER_TESTS),
    (TEST_OTHER, "def test_other():\n    assert other() == 2\n"),
    (LIB, LIB_TEXT),
    (MID, MID_TEXT),
    (APP, "def main(s: Shape) -> int:\n    return wrap(1)\n"),
))
VERSION: Final = Version("0.40.0")
LOCAL: Final = Local()


def _edge(src: str, dst: str, *, kind: EdgeKind, site: Site) -> Edge:
    source = symbol(src)
    return Edge(
        src=source, dst=symbol(dst), kind=kind, path=source.path, site=site
    )


EDGES: Final = (
    _edge(
        "checks.py::rule",
        "checks.py::helper",
        kind=EdgeKind.CALL,
        site=Site.BODY,
    ),
    _edge("mid.py::wrap", "lib.py::f", kind=EdgeKind.CALL, site=Site.SIGNATURE),
    _edge("app.py::main", "mid.py::wrap", kind=EdgeKind.CALL, site=Site.BODY),
    _edge(
        f"{TEST_HELPER}::test_helper",
        "checks.py::helper",
        kind=EdgeKind.CALL,
        site=Site.BODY,
    ),
    _edge(
        "app.py::main", "lib.py::Shape", kind=EdgeKind.TYPE, site=Site.SIGNATURE
    ),
)
NO_EDGES: Final = FrozenList[Edge]()


def _graph(
    texts: OrderedMapping[str, str],
    *,
    edges: OrderedSequence[Edge],
) -> Graph:
    tree = file_tree(FrozenList(map(repo_path, texts)))
    found = FrozenList(
        each
        for path in (CODE, TEST_HELPER, TEST_OTHER, *INTERFACED)
        for each in extract(
            repo_path(path), source=entry(texts, path).encode()
        ).values()
    )
    return Graph.of(
        import_graph(FrozenList(), tree=tree),
        symbols=found,
        edges=FrozenList((*EDGES, *edges)),
        configs=Configs.of(
            FrozenOrderedDict((
                (
                    repo_path(PYPROJECT),
                    config_settings(
                        read_config(
                            repo_path(PYPROJECT), text=entry(texts, PYPROJECT)
                        ),
                        content=Digest(entry(texts, PYPROJECT)),
                    ),
                ),
            ))
        ),
    )


def _snapshot(
    texts: OrderedMapping[str, str],
    *,
    edges: OrderedSequence[Edge],
    syntax_errors: Iterable[str] = (),
) -> Snapshot:
    return Snapshot(
        tree=file_tree(FrozenList(map(repo_path, texts))),
        graph=_graph(texts, edges=edges),
        files=FrozenOrderedDict(
            (repo_path(path), written(text)) for path, text in texts.items()
        ),
        pins=PINS,
        syntax_errors=FrozenOrderedSet(map(repo_path, syntax_errors)),
    )


def _keys(
    *edits: tuple[str, str],
    edges: OrderedSequence[Edge] = NO_EDGES,
    outcomes: FakeOutcomes | None = None,
    syntax_errors: Iterable[str] = (),
) -> Keys:
    snapshot = _snapshot(
        FrozenOrderedDict((*TEXTS.items(), *edits)),
        edges=edges,
        syntax_errors=syntax_errors,
    )
    found = Keys.at(
        ROOT,
        open_application=FakeOpener(
            application=FakeApplication(
                snapshot=snapshot,
                outcomes=outcomes if outcomes is not None else FakeOutcomes(),
            )
        ),
    )
    assert isinstance(found, Keys)
    return found


def _ruff(keys: Keys) -> Settings:
    under = key_path("tool.ruff")
    assert isinstance(under, KeyPath)
    return Settings(
        of=Exactly(file=tracked_file(keys.tree, PYPROJECT)), under=under
    )


def _check(
    keys: Keys,
    rule: Rule,
    *,
    version: Version = VERSION,
    reach: Reach = LOCAL,
) -> Check:
    return Check(
        tool=Tool(name=ToolName("ast-grep"), version=version),
        rule=rule,
        config=FrozenList((_ruff(keys),)),
        reach=reach,
        invocation=Invocation(arguments=FrozenList(("ast-grep", "scan"))),
    )


def _file_rule(keys: Keys, path: str) -> RuleFile:
    return RuleFile(file=tracked_file(keys.tree, path))


def _in(keys: Keys, path: str) -> InFile:
    return InFile(file=tracked_file(keys.tree, path))


def _units(keys: Keys) -> OrderedSequence[Unit]:
    return FrozenList(
        Unit(
            check=_check(keys, _file_rule(keys, rule)), subject=_in(keys, path)
        )
        for rule in RULES
        for path in SUBJECTS
    )


def _keyed(keys: Keys) -> FrozenList[UnitKey]:
    return FrozenList(keys.analysis.static_unit_keys(_units(keys)).values())


def _one(
    keys: Keys,
    *,
    version: Version = VERSION,
    rule: str = LONG,
    subject: str = "a.py",
) -> UnitKey:
    unit = Unit(
        check=_check(keys, _file_rule(keys, rule), version=version),
        subject=_in(keys, subject),
    )
    return entry(keys.analysis.static_unit_keys((unit,)), unit)


def test_a_local_unit_keys_alike_over_unchanged_files() -> None:
    assert _one(_keys()) == _one(_keys())


def test_a_local_unit_key_follows_its_rule_file() -> None:
    assert _one(_keys((LONG, "id: long\nseverity: error\n"))) != _one(_keys())


def test_a_local_unit_key_follows_its_subject_file() -> None:
    assert _one(_keys(("a.py", "x = 2\n"))) != _one(_keys())


def test_a_local_unit_key_follows_the_tool_version() -> None:
    keys = _keys()
    assert _one(keys, version=Version("0.41.0")) != _one(keys)


def test_a_local_unit_key_follows_a_setting_its_check_reads() -> None:
    longer = "[tool.ruff]\nline-length = 100\n\n[tool.mypy]\nstrict = true\n"
    assert _one(_keys((PYPROJECT, longer))) != _one(_keys())


def test_a_local_unit_key_stays_when_a_setting_it_does_not_read_changes() -> (
    None
):
    looser = "[tool.ruff]\nline-length = 80\n\n[tool.mypy]\nstrict = false\n"
    assert _one(_keys((PYPROJECT, looser))) == _one(_keys())


def test_a_local_unit_key_stays_when_another_file_changes() -> None:
    edited = _keys(
        ("c.py", "z = 4\n"), ("b.py", "y = 3\n"), (PRINTS, "id: p\n")
    )
    assert _one(edited) == _one(_keys())


def _failed() -> Observed:
    return Observed(
        outcome=Failed(
            first=Finding(
                path=repo_path("a.py"),
                span=None,
                rule="long",
                message="line too long",
            ),
            rest=FrozenList(),
        ),
        commit=Commit("checked"),
    )


def test_a_unit_gets_its_finding_back_until_its_subject_changes() -> None:
    outcomes = FakeOutcomes()
    keys = _keys(outcomes=outcomes)
    key = _one(keys)
    assert isinstance(key, str)
    keys.observe_all(FrozenOrderedDict(((key, _failed()),)))
    unrelated = _keys(("c.py", "z = 4\n"), outcomes=outcomes)
    assert _one(unrelated) == key
    assert entry(unrelated.outcomes((key,)), key) == _failed()
    edited = _keys(("a.py", "x = 2\n"), outcomes=outcomes)
    rekeyed = _one(edited)
    assert isinstance(rekeyed, str)
    assert rekeyed != key
    assert edited.outcomes((rekeyed,)) == FrozenOrderedDict(((rekeyed, None),))


def test_units_of_one_rule_on_one_file_key_apart_from_the_others() -> None:
    keyed = _keyed(_keys())
    assert len(FrozenOrderedSet(keyed)) == len(keyed)


def test_editing_one_rule_file_changes_only_that_rules_unit_keys() -> None:
    keys = _keys()
    before = keys.analysis.static_unit_keys(_units(keys))
    after = _keys((
        LONG,
        "id: long\nseverity: error\n",
    )).analysis.static_unit_keys(_units(keys))
    assert FrozenOrderedSet(
        (unit.check.rule, unit.subject)
        for unit, key in before.items()
        if after.get(unit) != key
    ) == FrozenOrderedSet(
        (_file_rule(keys, LONG), _in(keys, path)) for path in SUBJECTS
    )


def _coded(keys: Keys) -> UnitKey:
    rule = entry(keys.session.graph.by_id, symbol("checks.py::rule"))
    unit = Unit(
        check=_check(keys, RuleCode(symbol=rule)), subject=_in(keys, "a.py")
    )
    return entry(keys.analysis.static_unit_keys((unit,)), unit)


def _code(helper: str, other: str) -> str:
    return RULE.decode().replace("return 1", helper).replace("return 2", other)


def test_a_code_rule_unit_key_follows_what_the_rule_calls() -> None:
    edited = _keys((CODE, _code("return 9", "return 2")))
    assert _coded(edited) != _coded(_keys())


def test_a_code_rule_unit_key_stays_when_code_it_does_not_call_changes() -> (
    None
):
    edited = _keys((CODE, _code("return 1", "return 9")))
    assert _coded(edited) == _coded(_keys())


def _grouped(keys: Keys, *, tool: str = "lint") -> UnitKey:
    code = entry(keys.session.graph.by_id, symbol("checks.py::rule"))
    rule = RuleGroup(
        rules=FrozenList((
            RuleTool(id=RuleId(tool)),
            _file_rule(keys, LONG),
            RuleCode(symbol=code),
        )),
    )
    unit = Unit(check=_check(keys, rule), subject=_in(keys, "a.py"))
    return entry(keys.analysis.static_unit_keys((unit,)), unit)


def test_a_grouped_rule_keys_on_its_tool_rule_file_and_code_dependencies() -> (
    None
):
    baseline = _grouped(_keys())
    assert _grouped(_keys(), tool="format") != baseline
    assert _grouped(_keys((LONG, "id: long\nseverity: error\n"))) != baseline
    assert _grouped(_keys((CODE, _code("return 9", "return 2")))) != baseline
    assert _grouped(_keys((CODE, _code("return 1", "return 9")))) == baseline


def _tooled(keys: Keys, rule: str) -> UnitKey:
    unit = Unit(
        check=_check(keys, RuleTool(id=RuleId(rule))), subject=_in(keys, "a.py")
    )
    return entry(keys.analysis.static_unit_keys((unit,)), unit)


def test_rules_inside_one_tool_key_apart() -> None:
    keys = _keys()
    assert _tooled(keys, "E501") != _tooled(keys, "F401")


def test_a_tool_rule_unit_key_stays_when_rule_files_change() -> None:
    edited = _keys((LONG, "id: other\n"), (CODE, _code("return 9", "")))
    assert _tooled(edited, "E501") == _tooled(_keys(), "E501")


def _spanning(keys: Keys, subject: Subject) -> UnitKey:
    unit = Unit(check=_check(keys, _file_rule(keys, LONG)), subject=subject)
    return entry(keys.analysis.static_unit_keys((unit,)), unit)


def _in_part(keys: Keys, path: str) -> UnitKey:
    return _spanning(keys, InPart(part=Part(path=repo_path(path))))


def test_a_local_part_unit_key_follows_a_file_under_its_part() -> None:
    edited = _keys((TEST_OTHER, "def test_other():\n    assert True\n"))
    before = _in_part(_keys(), "tests")
    assert isinstance(before, str)
    assert _in_part(edited, "tests") != before


def test_a_local_part_unit_key_stays_when_a_file_outside_it_changes() -> None:
    edited = _keys(("c.py", "z = 4\n"))
    assert _in_part(edited, "tests") == _in_part(_keys(), "tests")


def test_a_local_part_unit_on_an_untracked_path_keys_as_untracked() -> None:
    assert _in_part(_keys(), "nowhere") == Untracked(path=repo_path("nowhere"))


def test_a_local_part_unit_on_a_file_keys_as_not_a_directory() -> None:
    assert _in_part(_keys(), "a.py") == NotADirectory(path=repo_path("a.py"))


def test_a_local_whole_unit_key_follows_any_tracked_file() -> None:
    before = _spanning(_keys(), Whole())
    assert isinstance(before, str)
    assert _spanning(_keys(("c.py", "z = 4\n")), Whole()) != before
    assert _spanning(_keys((TEST_OTHER, "x = 0\n")), Whole()) != before


def test_a_local_whole_unit_keys_alike_over_unchanged_files() -> None:
    assert _spanning(_keys(), Whole()) == _spanning(_keys(), Whole())


def test_a_unit_whose_config_names_no_symbol_keys_as_the_unknown_name() -> None:
    keys = _keys()
    missing = Named(
        module=ModuleName("nowhere"), qualname=symbol("a.py::f").qualname
    )
    under = key_path("tool.ruff")
    assert isinstance(under, KeyPath)
    check = replace(
        _check(keys, _file_rule(keys, LONG)),
        config=FrozenList((Settings(of=missing, under=under),)),
    )
    unit = Unit(check=check, subject=_in(keys, "a.py"))
    found = keys.analysis.static_unit_keys((unit,))
    assert entry(found, unit) == UnknownName(name=missing)


def _pytest(keys: Keys) -> Check:
    return replace(
        _check(keys, RuleTool(id=RuleId("pytest"))),
        tool=Tool(name=ToolName("pytest"), version=Version("9.0.0")),
        invocation=Invocation(arguments=FrozenList(("pytest",))),
        reach=Recorded(),
    )


def _mutant(
    keys: Keys,
    *,
    mutated: str = "helper",
    occurrence: int = 0,
) -> Unit:
    found = entry(keys.session.graph.by_id, symbol(f"checks.py::{mutated}"))
    return Unit(
        check=replace(
            _check(keys, RuleTool(id=RuleId("mutmut"))),
            tool=Tool(name=ToolName("mutmut"), version=Version("3.0.0")),
            invocation=Invocation(arguments=FrozenList(("mutmut", "run"))),
            reach=Composed(by=_pytest(keys)),
        ),
        subject=Mutant(
            symbol=found,
            mutation=Mutation(change=DOUBLED, occurrence=occurrence),
        ),
    )


def _mutated(*edits: tuple[str, str]) -> UnitKey:
    keys = _keys(*edits)
    unit = _mutant(keys)
    return entry(keys.analysis.static_unit_keys((unit,)), unit)


def test_a_mutant_keys_alike_over_unchanged_files() -> None:
    found = _mutated()
    assert isinstance(found, str)
    assert found == _mutated()


def test_a_mutant_key_follows_its_symbols_body() -> None:
    assert _mutated((CODE, _code("return 9", "return 2"))) != _mutated()


def test_a_mutant_key_follows_a_test_whose_closure_reaches_its_symbol() -> None:
    edited = HELPER_TESTS.replace("== 1", "!= 2")
    assert _mutated((TEST_HELPER, edited)) != _mutated()


def test_a_mutant_key_stays_when_a_test_that_cannot_reach_it_changes() -> None:
    edited = _mutated(
        (TEST_OTHER, "def test_other():\n    assert other() == 3\n"),
        (CODE, _code("return 1", "return 9")),
    )
    assert edited == _mutated()


def test_mutations_of_one_symbol_key_apart() -> None:
    keys = _keys()
    units = FrozenList((_mutant(keys), _mutant(keys, occurrence=1)))
    found = keys.analysis.static_unit_keys(units)
    assert len(FrozenOrderedSet(found.values())) == len(units)


def _composed_by(keys: Keys, by: Check) -> Unit:
    mutant = _mutant(keys)
    return replace(mutant, check=replace(mutant.check, reach=Composed(by=by)))


def _profile_keys(*edits: tuple[str, str]) -> Keys:
    keys = _keys(*edits)
    plan = detected(FrozenList(TEXTS), project="profiles")
    snapshot = replace(
        keys.session,
        pins=replace(
            PINS,
            index=Indexed.by(plan.commands),
            indexers=indexer_pins(plan.commands),
        ),
        indexed_sources=FrozenOrderedSet(
            repo_path(path) for path in TEXTS if path.endswith(".py")
        ),
    )
    return replace(keys, session=snapshot, index_plan=plan)


def _runner_profile() -> RunnerProfile:
    return RunnerProfile(
        recipe=repo_path(LONG),
        inputs=FrozenOrderedDict(
            (
                effect,
                VersionedInput(files=FrozenOrderedSet((repo_path(PRINTS),)))
                if effect is InputEffect.ENVIRONMENT
                else FixedInput(),
            )
            for effect in InputEffect
        ),
    )


def test_a_static_key_without_a_profile_cannot_reuse_a_result() -> None:
    keys = _profile_keys()
    unit = next(iter(_units(keys)))
    static = entry(keys.analysis.static_unit_keys((unit,)), unit)
    assert isinstance(static, str)
    keys.observe_all(FrozenOrderedDict(((static, _failed()),)))
    assert entry(keys.unit_keys((unit,)), unit) == AlwaysRuns(
        execution=MissingProfile()
    )


def test_a_runner_profile_keys_the_tracked_inputs_it_enforces() -> None:
    keys = _profile_keys()
    base = next(iter(_units(keys)))
    profile = _runner_profile()
    unit = replace(base, check=replace(base.check, execution=profile))
    before = entry(keys.unit_keys((unit,), enforced=(profile,)), unit)
    changed = _profile_keys((PRINTS, "id: a-different-value\n"))
    assert isinstance(before, str)
    assert (
        entry(changed.unit_keys((unit,), enforced=(profile,)), unit) != before
    )


def test_a_runner_reports_an_unavailable_profile_even_with_a_matching_result() -> (
    None
):
    keys = _profile_keys()
    base = next(iter(_units(keys)))
    profile = _runner_profile()
    unit = replace(base, check=replace(base.check, execution=profile))
    key = entry(keys.unit_keys((unit,), enforced=(profile,)), unit)
    assert isinstance(key, str)
    keys.observe_all(FrozenOrderedDict(((key, _failed()),)))
    blocked = AlwaysRuns(execution=ProfileUnavailable(recipe=profile.recipe))
    assert entry(keys.unit_keys((unit,)), unit) == blocked
    explained = entry(keys.analysis.explain((unit,)), unit)
    assert explained.key == key
    assert explained.outcome == _failed()
    assert explained.execution == blocked
    assert explained.rejection is None
    (same,) = keys.analysis.compare(
        keys, units=(unit,), enforced=iter((profile,))
    )
    assert same.before is not None
    assert same.before.execution is None
    assert same.after == same.before
    assert same.key_change == UnchangedKey()


def test_a_runner_cannot_bound_an_input_with_an_untracked_path() -> None:
    keys = _profile_keys()
    base = next(iter(_units(keys)))
    path = repo_path("missing.py")
    profile = replace(_runner_profile(), recipe=path)
    unit = replace(base, check=replace(base.check, execution=profile))
    assert entry(
        keys.unit_keys((unit,), enforced=(profile,)), unit
    ) == AlwaysRuns(execution=ProfileInputUnavailable(path=path))


def test_an_omitted_runner_input_requires_execution() -> None:
    keys = _profile_keys()
    base = next(iter(_units(keys)))
    profile = replace(_runner_profile(), inputs=FrozenOrderedDict())
    unit = replace(base, check=replace(base.check, execution=profile))
    assert entry(keys.unit_keys((unit,)), unit) == AlwaysRuns(
        execution=RequiresExecution(inputs=FrozenOrderedSet(InputEffect))
    )


def test_pytest_limitations_force_the_composed_check_to_execute() -> None:
    keys = _profile_keys()
    check = replace(_pytest(keys), execution=PytestProfile())
    base = _composed_by(keys, check)
    profile = _runner_profile()
    unit = replace(base, check=replace(base.check, execution=profile))
    blocked = entry(keys.unit_keys((unit,), enforced=(profile,)), unit)
    assert isinstance(blocked, AlwaysRuns)
    assert isinstance(blocked.execution, RequiresExecution)
    assert InputEffect.CLOCK in blocked.execution.inputs
    assert InputEffect.ENVIRONMENT not in blocked.execution.inputs
    assert (
        entry(
            keys.analysis.explain((unit,), enforced=(profile,)), unit
        ).execution
        == blocked
    )
    assert (
        entry(keys.mutant_keys((unit,), enforced=(profile,)), unit) == blocked
    )


def test_a_composed_check_keys_its_covering_profiles_versioned_inputs() -> None:
    keys = _profile_keys()
    profile = _runner_profile()
    check = replace(_pytest(keys), execution=profile)
    base = _composed_by(keys, check)
    outer = replace(
        profile,
        inputs=FrozenOrderedDict(
            (effect, FixedInput()) for effect in InputEffect
        ),
    )
    unit = replace(base, check=replace(base.check, execution=outer))
    changed = _profile_keys((PRINTS, "id: new\n"))
    before = entry(keys.unit_keys((unit,), enforced=(profile, outer)), unit)
    after = entry(changed.unit_keys((unit,), enforced=(profile, outer)), unit)
    assert isinstance(before, str)
    assert isinstance(after, str)
    assert before != after


def test_a_change_to_pytest_isolation_changes_its_static_key() -> None:
    keys = _keys()
    base = next(iter(_units(keys)))
    first = replace(base, check=replace(base.check, execution=PytestProfile()))
    second = replace(
        base,
        check=replace(
            base.check, execution=PytestProfile(isolation=Isolation.NAMESPACES)
        ),
    )
    keyed = keys.analysis.static_unit_keys((first, second))
    assert entry(keyed, first) != entry(keyed, second)


def test_a_mutant_whose_covering_test_is_unsupported_comes_back_so() -> None:
    keys = _keys()
    by = replace(_pytest(keys), reach=LOCAL)
    unit = _composed_by(keys, by)
    test = entry(
        keys.session.graph.by_id, symbol(f"{TEST_HELPER}::test_helper")
    )
    assert entry(keys.analysis.static_unit_keys((unit,)), unit) == Unsupported(
        reach=LOCAL, subject=units.TestCase(test=test, case=None)
    )


def test_a_mutant_whose_covering_test_names_no_symbol_keys_as_it() -> None:
    keys = _keys()
    missing = Named(
        module=ModuleName("nowhere"), qualname=symbol("a.py::f").qualname
    )
    under = key_path("tool.ruff")
    assert isinstance(under, KeyPath)
    by = replace(
        _pytest(keys), config=FrozenList((Settings(of=missing, under=under),))
    )
    unit = _composed_by(keys, by)
    assert entry(keys.analysis.static_unit_keys((unit,)), unit) == UnknownName(
        name=missing
    )


def test_a_composed_unit_on_a_file_comes_back_unsupported() -> None:
    keys = _keys()
    check = replace(
        _check(keys, RuleTool(id=RuleId("mutmut"))),
        reach=Composed(by=_pytest(keys)),
    )
    unit = Unit(check=check, subject=_in(keys, "a.py"))
    assert keys.analysis.static_unit_keys((unit,)) == FrozenOrderedDict((
        (unit, Unsupported(reach=check.reach, subject=unit.subject)),
    ))


def _interfaced(keys: Keys) -> OrderedMapping[str, UnitKey]:
    check = _check(keys, _file_rule(keys, LONG), reach=Interface())
    wanted = FrozenOrderedDict(
        (path, Unit(check=check, subject=_in(keys, path)))
        for path in INTERFACED
    )
    keyed = keys.analysis.static_unit_keys(wanted.values())
    return FrozenOrderedDict(
        (path, entry(keyed, unit)) for path, unit in wanted.items()
    )


def test_units_reading_a_file_with_a_syntax_error_are_unparsed() -> None:
    keys = _keys(syntax_errors=(LIB,))
    unparsed = Unparsed(path=repo_path(LIB))
    assert _interfaced(keys) == FrozenOrderedDict(
        (path, unparsed) for path in INTERFACED
    )
    assert _spanning(keys, _in(keys, LIB)) == unparsed
    assert isinstance(_spanning(keys, _in(keys, "a.py")), str)


def test_a_syntax_error_outside_a_units_support_leaves_its_key() -> None:
    clean = _interfaced(_keys())
    broken = _interfaced(_keys(syntax_errors=(APP,)))
    assert broken == FrozenOrderedDict(clean.items()) | FrozenOrderedDict((
        (APP, Unparsed(path=repo_path(APP))),
    ))


def _changed(
    *edits: tuple[str, str],
    edges: OrderedSequence[Edge] = NO_EDGES,
) -> OrderedSet[str]:
    before = _interfaced(_keys())
    after = _interfaced(_keys(*edits, edges=edges))
    return FrozenOrderedSet(
        path for path in INTERFACED if entry(after, path) != entry(before, path)
    )


def test_a_body_edit_changes_the_interface_keys_of_its_own_file_only() -> None:
    edited = LIB_TEXT.replace("return x", "return x + 1")
    assert _changed((LIB, edited)) == FrozenOrderedSet((LIB,))


def test_a_call_added_in_a_body_changes_the_interface_keys_of_its_file() -> (
    None
):
    edited = MID_TEXT.replace("return x", "return x + helper()")
    call = _edge(
        "mid.py::wrap", "checks.py::helper", kind=EdgeKind.CALL, site=Site.BODY
    )
    assert _changed(
        (MID, edited), edges=FrozenList((call,))
    ) == FrozenOrderedSet((MID,))


def test_a_signature_edit_changes_the_interface_keys_of_its_importers() -> None:
    edited = LIB_TEXT.replace("x: int)", "x: int, y: int = 0)")
    assert _changed((LIB, edited)) == FrozenOrderedSet(INTERFACED)


def test_the_comparison_names_the_signature_read_by_the_importer() -> None:
    before = _keys()
    body = _keys((LIB, LIB_TEXT.replace("return x", "return x + 1")))
    signature = _keys((LIB, LIB_TEXT.replace("x: int)", "x: int, y: int = 0)")))
    unit = Unit(
        check=_check(before, _file_rule(before, LONG), reach=Interface()),
        subject=_in(before, APP),
    )
    (unchanged,) = before.analysis.compare(body, units=(unit,))
    assert unchanged.key_change == UnchangedKey()
    assert unchanged.changes is not None
    assert not unchanged.changes.reads

    (changed,) = before.analysis.compare(signature, units=(unit,))
    assert changed.key_change == ChangedKey()
    assert changed.changes is not None
    fact = ReadFact(target=symbol("lib.py::f"), aspect=Aspect.SIGNATURE)
    read = entry(changed.changes.reads, fact)
    assert read.before
    assert read.after
    assert read.before != read.after


def test_a_new_class_member_changes_the_interface_keys_of_its_users() -> None:
    edited = LIB_TEXT.replace(
        "pass", "def area(self) -> int:\n        return 0"
    )
    assert _changed((LIB, edited)) == FrozenOrderedSet((LIB, APP))


def test_an_interface_unit_without_a_file_comes_back_unsupported() -> None:
    keys = _keys()
    subject: Subject = Whole()
    check = _check(keys, _file_rule(keys, LONG), reach=Interface())
    unit = Unit(check=check, subject=subject)
    assert keys.analysis.static_unit_keys((unit,)) == FrozenOrderedDict((
        (unit, Unsupported(reach=Interface(), subject=subject)),
    ))


def test_a_removed_file_cannot_receive_a_new_local_check_key() -> None:
    keys = _profile_keys()
    unit = next(iter(_units(keys)))
    profile = _runner_profile()
    check = replace(unit.check, execution=profile)
    subject = replace(unit, check=check)
    assert isinstance(subject.subject, InFile)
    absent = subject.subject.file.path
    remaining = FrozenOrderedDict(
        (path, digest)
        for path, digest in keys.session.files.items()
        if path != absent
    )
    snapshot = replace(
        keys.session, files=remaining, tree=file_tree(FrozenList(remaining))
    )
    after = replace(keys, session=snapshot)
    assert isinstance(
        entry(keys.unit_keys((subject,), enforced=(profile,)), subject), str
    )
    assert entry(
        after.unit_keys((subject,), enforced=(profile,)), subject
    ) == Untracked(path=absent)


def test_a_removed_definition_in_an_indexed_file_cannot_be_reused() -> None:
    before = _profile_keys()
    profile = _runner_profile()
    test = entry(
        before.session.graph.by_id, symbol(f"{TEST_HELPER}::test_plain")
    )
    unit = Unit(
        check=replace(_pytest(before), execution=profile),
        subject=units.TestCase(test=test, case=None),
    )
    after = _profile_keys((
        TEST_HELPER,
        HELPER_TESTS.replace("test_plain", "former"),
    ))
    assert isinstance(
        entry(before.unit_keys((unit,), enforced=(profile,)), unit), str
    )
    (comparison,) = before.analysis.compare(
        after, units=(unit,), enforced=(profile,)
    )
    assert comparison.after is not None
    assert isinstance(comparison.after.key, AlwaysRuns)
    assert comparison.after.support is None
    assert (
        entry(after.unit_keys((unit,), enforced=(profile,)), unit)
        == comparison.after.key
    )


def test_a_removed_rule_or_mutation_target_cannot_be_keyed() -> None:
    before = _profile_keys()
    helper = entry(before.session.graph.by_id, symbol("checks.py::helper"))
    rule = RuleGroup(
        rules=FrozenList((_file_rule(before, LONG), RuleCode(symbol=helper)))
    )
    local = Unit(check=_check(before, rule), subject=_in(before, "a.py"))
    mutant = _mutant(before)
    after = _profile_keys((CODE, RULE.decode().replace("helper", "moved")))
    cases = FrozenList((local, mutant))
    assert all(
        isinstance(key, str)
        for key in before.analysis.static_unit_keys(cases).values()
    )
    blocked = AlwaysRuns(limits=FrozenOrderedSet((Limit.MISSING_DEFINITION,)))
    assert after.analysis.static_unit_keys(cases) == FrozenOrderedDict(
        (unit, blocked) for unit in cases
    )
    assert (
        Limit.MISSING_DEFINITION
        in after.analysis.language_capability(local).limits
    )


CHECK_PART: Final = Part(path=tree.ROOT)
CHECK_NAME: Final = "scan"


def _scan(keys: Keys) -> verification.FileScan:
    rule = verification.RuleSelection(definition=_file_rule(keys, PRINTS))
    return verification.FileScan(
        check=_check(keys, _file_rule(keys, LONG)),
        files=FrozenOrderedSet(
            tracked_file(keys.tree, path) for path in SUBJECTS
        ),
        rules=FrozenOrderedDict((
            (RuleId("left"), rule),
            (RuleId("right"), rule),
        )),
    )


def _plan(keys: Keys, scan: verification.FileScan) -> verification.Plan:
    return keys.plan(FrozenOrderedDict(((CHECK_NAME, scan),)), part=CHECK_PART)


def _decisions(
    keys: Keys,
    plan: verification.Plan,
    purpose: verification.Purpose,
) -> FrozenList[verification.Decision]:
    return entry(keys.decisions(plan, purpose=purpose), CHECK_NAME)


def test_one_fresh_scan_needs_the_whole_invocation_but_never_a_cached_pass() -> (
    None
):
    keys = _profile_keys()
    plan = _plan(keys, _scan(keys))
    assert not plan.refusals
    (item,) = entry(plan.checks, CHECK_NAME)
    assert not FrozenList(plan.keys())
    assert isinstance(item.required, AlwaysRuns)
    assert item.required.execution == MissingProfile()
    (stamp,) = plan.expected()
    verified = verification.Verify(executions=FrozenOrderedSet((stamp,)))
    (accepted,) = _decisions(keys, plan, verified)
    assert accepted.result == Passed()
    keys.observe_all(FrozenOrderedDict(((item.fingerprint, _failed()),)))
    (new,) = _decisions(keys, plan, verification.Execute())
    assert new.result == verification.Execute()
    (unproven,) = _decisions(keys, plan, verification.Verify())
    assert unproven.result == verification.Unproven()


def test_a_fresh_scan_binds_even_rules_that_share_one_source() -> None:
    keys = _profile_keys()
    scan = _scan(keys)
    rule = entry(scan.rules, RuleId("left"))
    (stamp,) = _plan(keys, scan).expected()
    verify = verification.Verify(executions=FrozenOrderedSet((stamp,)))
    for changed in (
        replace(scan, rules=FrozenOrderedDict(((RuleId("right"), rule),))),
        replace(
            scan, rules=scan.rules | FrozenOrderedDict(((RuleId("new"), rule),))
        ),
        replace(
            scan,
            rules=scan.rules
            | FrozenOrderedDict((
                (
                    RuleId("left"),
                    replace(rule, arguments=FrozenList(("--strict",))),
                ),
            )),
        ),
        replace(
            scan, files=FrozenOrderedSet((tracked_file(keys.tree, "a.py"),))
        ),
        replace(
            scan,
            check=replace(
                scan.check,
                invocation=Invocation(arguments=FrozenList(("other",))),
            ),
        ),
    ):
        (decision,) = _decisions(keys, _plan(keys, changed), verify)
        assert decision.result == verification.Unproven()
    for path in (*SUBJECTS, LONG, PRINTS):
        changed_keys = _profile_keys((path, "changed\n"))
        (rejected,) = _decisions(
            changed_keys, _plan(changed_keys, scan), verify
        )
        assert rejected.result == verification.Unproven()


def test_scan_arguments_are_still_inputs_when_the_base_invocation_is_unstated() -> (
    None
):
    keys = _keys()
    original = _scan(keys)
    scan = replace(
        original, check=replace(original.check, invocation=units.UNSTATED)
    )
    (stamp,) = _plan(keys, scan).expected()
    rules = FrozenOrderedDict(
        (name, replace(rule, arguments=FrozenList(("--changed",))))
        for name, rule in scan.rules.items()
    )
    assert stamp not in _plan(keys, replace(scan, rules=rules)).expected()


def test_deleted_and_unparsed_scan_inputs_refuse_the_whole_plan() -> None:
    keys = _keys()
    scan = _scan(keys)
    retained = FrozenOrderedDict(
        (path, digest)
        for path, digest in keys.session.files.items()
        if path != repo_path("b.py")
    )
    for bad in (
        replace(keys, session=replace(keys.session, files=retained)),
        _keys(syntax_errors=("b.py",)),
        _keys(syntax_errors=(LONG,)),
    ):
        plan = _plan(bad, scan)
        (refusal,) = plan.refusals
        assert "b.py" in refusal.reason or LONG in refusal.reason
        assert not FrozenList(plan.expected())
        assert not FrozenList(plan.keys())
        assert not bad.decisions(plan, purpose=verification.Execute())


def _controlled_requests(
    keys: Keys,
    profile: RunnerProfile,
) -> FrozenOrderedDict[str, verification.Request]:
    scan = _scan(keys)
    controlled = replace(scan, check=replace(scan.check, execution=profile))
    return FrozenOrderedDict(((CHECK_NAME, controlled),))


def test_an_enforced_scan_can_reuse_one_rule_on_one_file() -> None:
    keys = _profile_keys()
    profile = _runner_profile()
    requests = _controlled_requests(keys, profile)
    plan = keys.plan(requests, part=CHECK_PART, enforced=(profile,))
    assert not FrozenList(plan.expected())
    assert len(FrozenOrderedSet(plan.keys())) == 4
    first, second, third, _ = plan.keys()
    passed = Observed(outcome=Passed(), commit=Commit("first"))
    keys.observe_all(
        FrozenOrderedDict((
            (first, passed),
            (second, _failed()),
            (third, passed),
        ))
    )
    keys.observe_all(FrozenOrderedDict(((third, _failed()),)))
    accepted, failed, conflict, missing = _decisions(
        keys, plan, verification.Verify()
    )
    assert accepted.result == Passed()
    assert accepted.evidence == passed
    assert failed.result == _failed().outcome
    assert isinstance(conflict.evidence, NonDeterministic)
    assert conflict.result == verification.Unproven()
    assert missing.evidence is None
    assert missing.result == verification.Unproven()
    assert FrozenList(
        decision.item.scope
        for decision in _decisions(keys, plan, verification.Execute())
        if isinstance(decision.result, verification.Execute)
    ) == ("right a.py", "right b.py")


def test_a_declared_profile_cannot_authorize_its_own_results() -> None:
    keys = _profile_keys()
    requests = _controlled_requests(keys, _runner_profile())
    plan = keys.plan(requests, part=CHECK_PART)
    assert not FrozenList(plan.keys())
    assert len(FrozenList(plan.expected())) == 1


def _pytest_requests(
    keys: Keys,
    profile: RunnerProfile,
    *,
    case: str | None = None,
) -> FrozenOrderedDict[str, verification.Request]:
    test = entry(keys.session.graph.by_id, symbol(f"{TEST_HELPER}::test_plain"))
    unit = Unit(
        check=replace(_pytest(keys), execution=profile),
        subject=units.TestCase(test=test, case=case),
    )
    request = verification.Target(
        scope=verification.ScopeName("plain"), unit=unit
    )
    return FrozenOrderedDict(((CHECK_NAME, FrozenList((request,))),))


def test_eligible_test_needs_an_audited_pass_at_the_repository_root() -> None:
    keys = _profile_keys()
    profile = _runner_profile()
    requests = _pytest_requests(keys, profile)
    plan = keys.plan(requests, part=CHECK_PART, enforced=(profile,))
    (key,) = plan.keys()
    assert FrozenList(plan.audited_keys()) == (key,)
    passed = Observed(outcome=Passed(), commit=Commit("first"))
    keys.observe_all(FrozenOrderedDict(((key, passed),)))
    (missing,) = _decisions(keys, plan, verification.Verify())
    assert missing.result == verification.Unproven()
    audited = replace(passed, evidence=Evidence.PYTEST_READS)
    keys.observe_all(FrozenOrderedDict(((key, audited),)))
    (accepted,) = _decisions(keys, plan, verification.Verify())
    assert accepted.evidence == audited
    assert accepted.result == Passed()
    nested = keys.plan(
        requests, part=Part(path=repo_path("tests")), enforced=(profile,)
    )
    assert not FrozenList(nested.keys())
    keys.application.outcomes.reject_reads((key,))
    (rejected,) = _decisions(keys, plan, verification.Execute())
    assert rejected.result == verification.Execute()


def _local_plan(
    keys: Keys,
    *,
    inputs: units.Included | units.Projection,
) -> verification.Plan:
    target = verification.Target(
        scope=verification.ScopeName("."),
        unit=Unit(
            check=_check(
                keys, _file_rule(keys, LONG), reach=Local(inputs=inputs)
            ),
            subject=Whole(),
        ),
    )
    return keys.plan(
        FrozenOrderedDict(((CHECK_NAME, FrozenList((target,))),)),
        part=CHECK_PART,
    )


def test_declared_paths_bind_descendants_and_refuse_missing_paths() -> None:
    inputs = units.Included(
        paths=FrozenOrderedSet((repo_path("rules"), repo_path("a.py")))
    )
    before = _local_plan(_keys(), inputs=inputs)
    (stamp,) = before.expected()
    assert (
        stamp
        in _local_plan(_keys(("b.py", "changed\n")), inputs=inputs).expected()
    )
    for path in ("a.py", "rules/new.yml", PRINTS):
        assert (
            stamp
            not in _local_plan(
                _keys((path, "changed\n")), inputs=inputs
            ).expected()
        )
    missing = units.Included(
        paths=FrozenOrderedSet((repo_path("gone/folder"),))
    )
    (failed,) = _local_plan(_keys(), inputs=missing).refusals
    assert "gone/folder" in failed.reason


def test_a_projection_binds_its_digest_and_the_check_support() -> None:
    inputs = units.Projection(digest=Key("original"))
    (stamp,) = _local_plan(_keys(), inputs=inputs).expected()
    assert (
        stamp
        in _local_plan(_keys(("a.py", "ignored\n")), inputs=inputs).expected()
    )
    assert (
        stamp
        not in _local_plan(_keys((LONG, "changed\n")), inputs=inputs).expected()
    )
    assert (
        stamp
        not in _local_plan(
            _keys(), inputs=units.Projection(digest=Key("new"))
        ).expected()
    )
    assert _local_plan(
        _keys(), inputs=units.Projection(digest=Key(""))
    ).refusals


def test_a_missing_rule_definition_refuses_execution_despite_the_file_remaining() -> (
    None
):
    keys = _profile_keys()
    original = _scan(keys)
    helper = entry(keys.session.graph.by_id, symbol("checks.py::helper"))
    rule = verification.RuleSelection(definition=RuleCode(symbol=helper))
    scan = replace(
        original, rules=FrozenOrderedDict(((RuleId("helper"), rule),))
    )
    after = _profile_keys((CODE, RULE.decode().replace("helper", "moved")))
    plan = _plan(after, scan)
    (refused,) = plan.refusals
    assert "missing_definition" in refused.reason
    assert not FrozenList(plan.expected())


def test_an_ambiguous_subject_cannot_be_credited_twice() -> None:
    keys = _keys()
    item = verification.Target(
        unit=next(iter(_units(keys))), scope=verification.ScopeName("same")
    )
    plan = keys.plan(
        FrozenOrderedDict(((CHECK_NAME, FrozenList((item, item))),)),
        part=CHECK_PART,
    )
    assert plan.refusals
    assert not FrozenList(plan.expected())


def test_a_failed_profile_input_cannot_receive_a_fresh_receipt() -> None:
    keys = _profile_keys()
    profile = replace(_runner_profile(), recipe=repo_path("gone.py"))
    plan = keys.plan(
        _controlled_requests(keys, profile),
        part=CHECK_PART,
        enforced=(profile,),
    )
    assert plan.refusals
    assert not FrozenList(plan.expected())


def test_selected_files_with_no_rules_cannot_pass_an_empty_scan() -> None:
    keys = _keys()
    scan = replace(_scan(keys), rules=FrozenOrderedDict())
    plan = _plan(keys, scan)
    (missing,) = plan.refusals
    assert missing.scope == "a.py"
    assert "no rules" in missing.reason
    assert not FrozenList(plan.expected())
    assert not _plan(keys, replace(scan, files=FrozenOrderedSet())).refusals


def test_an_ordinary_unit_cannot_claim_extra_test_coverage() -> None:
    keys = _keys()
    test = entry(keys.session.graph.by_id, symbol(f"{TEST_HELPER}::test_plain"))
    covering = Unit(
        check=_pytest(keys), subject=units.TestCase(test=test, case=None)
    )
    target = verification.Target(
        scope=verification.ScopeName("subject"),
        unit=next(iter(_units(keys))),
        tests=FrozenOrderedSet((covering,)),
    )
    request = FrozenOrderedDict[str, verification.Request]((
        (CHECK_NAME, FrozenList((target,))),
    ))
    rejected = keys.plan(request, part=CHECK_PART)
    assert rejected.refusals
    assert not FrozenList(rejected.expected())
    mutant = replace(target, unit=_mutant(keys))
    accepted = keys.plan(
        FrozenOrderedDict(((CHECK_NAME, FrozenList((mutant,))),)),
        part=CHECK_PART,
    )
    assert not accepted.refusals
    assert not FrozenList(accepted.keys())
    assert FrozenList(accepted.expected())


def _always(text: str) -> Keys:
    keys = _profile_keys((TEST_HELPER, text))
    test = symbol(f"{TEST_HELPER}::test_plain")
    declarations = replace(
        keys.session.declarations, always=FrozenOrderedSet((test,))
    )
    return replace(
        keys, session=replace(keys.session, declarations=declarations)
    )


def test_a_fresh_execution_cannot_cover_an_edited_always_run_test() -> None:
    profile = _runner_profile()
    before = _always(HELPER_TESTS)
    plan = before.plan(
        _pytest_requests(before, profile), part=CHECK_PART, enforced=(profile,)
    )
    assert not FrozenList(plan.keys())
    (stamp,) = plan.expected()
    after = _always(HELPER_TESTS.replace("assert True", "assert False"))
    edited = after.plan(
        _pytest_requests(after, profile), part=CHECK_PART, enforced=(profile,)
    )
    assert not edited.refusals
    assert not FrozenList(edited.keys())
    (decision,) = _decisions(
        after,
        edited,
        verification.Verify(executions=FrozenOrderedSet((stamp,))),
    )
    assert decision.result == verification.Unproven()


def test_an_execution_is_for_the_selected_parameter_case() -> None:
    keys = _profile_keys()
    profile = _runner_profile()
    first, second = (
        keys.plan(
            _pytest_requests(keys, profile, case=case),
            part=CHECK_PART,
            enforced=(profile,),
        )
        for case in ("first", "second")
    )
    (stamp,) = first.expected()
    assert stamp not in second.expected()
    (decision,) = _decisions(
        keys, second, verification.Verify(executions=FrozenOrderedSet((stamp,)))
    )
    assert decision.result == verification.Unproven()


def test_the_audit_requirement_distinguishes_a_failure_and_a_conflict() -> None:
    keys = _profile_keys()
    profile = _runner_profile()
    plan = keys.plan(
        _pytest_requests(keys, profile), part=CHECK_PART, enforced=(profile,)
    )
    (key,) = plan.keys()
    keys.observe_all(FrozenOrderedDict(((key, _failed()),)))
    (failed,) = _decisions(keys, plan, verification.Verify())
    assert failed.evidence == _failed()
    assert failed.result == _failed().outcome
    passed = Observed(
        outcome=Passed(),
        commit=Commit("another"),
        evidence=Evidence.PYTEST_READS,
    )
    keys.observe_all(FrozenOrderedDict(((key, passed),)))
    (contradiction,) = _decisions(keys, plan, verification.Verify())
    assert isinstance(contradiction.evidence, NonDeterministic)
    assert contradiction.result == verification.Unproven()


def test_an_unparsed_profile_is_not_a_checked_input() -> None:
    clean = _profile_keys()
    keys = replace(
        clean,
        session=replace(
            clean.session, syntax_errors=FrozenOrderedSet((repo_path("b.py"),))
        ),
    )
    profile = replace(_runner_profile(), recipe=repo_path("b.py"))
    problem = keys.plan(
        _pytest_requests(keys, profile), part=CHECK_PART, enforced=(profile,)
    )
    (refusal,) = problem.refusals
    assert "b.py" in refusal.reason
    assert not FrozenList(problem.expected())
    assert not FrozenList(problem.keys())


def test_a_selected_file_cannot_expand_into_a_directory() -> None:
    keys = _keys()
    texts = FrozenOrderedDict(
        (name if name != "b.py" else "b.py/child.py", text)
        for name, text in TEXTS.items()
    )
    changed = replace(keys, session=_snapshot(texts, edges=NO_EDGES))
    plan = _plan(changed, _scan(keys))
    assert plan.refusals
    assert not FrozenList(plan.expected())


def test_a_scan_cannot_run_in_a_missing_part() -> None:
    keys = _keys()
    plan = keys.plan(
        FrozenOrderedDict(((CHECK_NAME, _scan(keys)),)),
        part=Part(path=repo_path("gone")),
    )
    assert plan.refusals
    assert not FrozenList(plan.expected())


def test_a_rule_scan_blocked_by_an_unstated_invocation_is_one_fresh_unit() -> (
    None
):
    keys = _profile_keys()
    profile = _runner_profile()
    scan = _scan(keys)
    missing = replace(
        scan,
        check=replace(scan.check, execution=profile, invocation=units.UNSTATED),
    )
    plan = keys.plan(
        FrozenOrderedDict(((CHECK_NAME, missing),)),
        part=CHECK_PART,
        enforced=(profile,),
    )
    assert not plan.refusals
    assert not FrozenList(plan.keys())
    (fresh,) = _decisions(keys, plan, verification.Execute())
    assert isinstance(fresh.result, verification.Execute)
    assert len(FrozenList(plan.expected())) == 1


def test_a_mutation_cannot_use_an_ordinary_unit_as_test_coverage() -> None:
    keys = _keys()
    target = verification.Target(
        scope=verification.ScopeName("mutant"),
        unit=_mutant(keys),
        tests=FrozenOrderedSet((next(iter(_units(keys))),)),
    )
    plan = keys.plan(
        FrozenOrderedDict(((CHECK_NAME, FrozenList((target,))),)),
        part=CHECK_PART,
    )
    assert plan.refusals
    assert not FrozenList(plan.expected())


def test_a_rule_scan_with_incomplete_source_coverage_reports_once() -> None:
    keys = _keys()
    profile = _runner_profile()
    requests = _controlled_requests(keys, profile)
    plan = keys.plan(requests, part=CHECK_PART, enforced=(profile,))
    (item,) = entry(plan.checks, CHECK_NAME)
    assert item.key is None
    (stamp,) = plan.expected()
    edited = _keys(("b.py", "modified"))
    after = edited.plan(requests, part=CHECK_PART, enforced=(profile,))
    assert not after.refusals
    assert stamp not in after.expected()


def _running() -> Keys:
    keys = _profile_keys()
    assert keys.index_plan is not None
    application = FakeApplication(snapshot=keys.session, plan=keys.index_plan)
    return replace(keys, application=application)


def _definitions(
    requests: OrderedMapping[str, verification.Request],
) -> OrderedMapping[str, execution.Definition[str]]:
    return FrozenOrderedDict(
        (name, execution.Definition(check=f"invoke {name}", request=request))
        for name, request in requests.items()
    )


type _Events = FrozenList[str]


def _driver(
    *,
    requests: OrderedMapping[str, verification.Request] | None,
    reply: OrderedSequence[execution.Completion] | None = None,
    audit: PytestRun | None = None,
    on_present: Callable[[], None] | None = None,
) -> Driver[str, _Events]:
    def present(
        state: _Events,
        selection: execution.Selection[str],
        /,
    ) -> _Events:
        if on_present is not None:
            on_present()
        return state + FrozenList(
            f"read {entry.item.scope}" for entry in selection.settled
        )

    def execute(
        state: _Events,
        selection: execution.Selection[str],
        /,
    ) -> Reply[_Events]:
        completed = (
            FrozenList(reply)
            if reply is not None
            else FrozenList(
                execution.Completion(scope=item.scope, outcome=Passed())
                for item in selection.pending
            )
        )
        return Reply(
            state=state
            + FrozenList((
                selection.check,
                *(str(item.scope) for item in selection.pending),
            )),
            completed=completed,
            audit=audit,
        )

    def recheck(
        state: _Events,
        keys: Keys,
        /,
    ) -> execution.Rechecked[_Events]:
        assert keys.index_plan is not None
        return execution.Rechecked(
            state=state + FrozenList(("refresh",)),
            requests=FrozenOrderedDict.of(requests)
            if requests is not None
            else None,
            commit=Commit("after"),
        )

    return Driver(present=present, execute=execute, recheck=recheck)


def _fresh_requests(keys: Keys) -> FrozenOrderedDict[str, verification.Request]:
    return FrozenOrderedDict(((CHECK_NAME, _scan(keys)),))


def test_execution_requests_one_scan_and_verification_has_no_executor() -> None:
    keys = _running()
    requests = _fresh_requests(keys)
    session = Checks(keys=keys)
    program = session.prepare(_definitions(requests), part=CHECK_PART)
    driver = _driver(requests=requests)
    for _ in range(2):
        done = session.execute(
            program, initial=FrozenList[str](), driver=driver
        )
        assert done.state == ("invoke scan", ".", "refresh")
        assert done.refresh_seconds is not None
        assert not done.refusals
        assert not done.written
        assert done.coverage == program.plan.coverage()
        assert done.coverage is not None
        proof = verification.Verify(
            executions=FrozenOrderedSet(done.coverage.executions)
        )
        (checked,) = session.verify(program, proof=proof).selections
        assert not checked.pending
        (passed,) = checked.settled
        assert passed.result == Passed()
    (unverified,) = session.verify(
        program, proof=verification.Verify()
    ).selections
    (missing,) = unverified.settled
    assert missing.result == verification.Unproven()


def test_only_requested_unchanged_outcomes_reach_the_selected_store() -> None:
    keys = _running()
    profile = _runner_profile()
    requests = _controlled_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    first, second, third, fourth = program.plan.keys()
    passed = Observed(outcome=Passed(), commit=Commit("before"))
    keys.observe_all(FrozenOrderedDict(((first, passed), (second, _failed()))))
    store = FakeOutcomes()
    done = session.execute(
        program,
        initial=FrozenList[str](),
        driver=_driver(requests=requests),
        store=store,
    )
    assert done.state == (
        "read left a.py",
        "read left b.py",
        "invoke scan",
        "right a.py",
        "right b.py",
        "refresh",
    )
    assert done.coverage is None
    assert done.written == FrozenOrderedSet((third, fourth))
    assert not any(keys.outcomes(done.written).values())
    assert all(store.noted(done.written).values())


def test_a_reply_must_cover_exactly_the_scheduled_scopes_once() -> None:
    keys = _running()
    requests = _fresh_requests(keys)
    session = Checks(keys=keys)
    program = session.prepare(_definitions(requests), part=CHECK_PART)
    ok = execution.Completion(
        scope=verification.ScopeName("."), outcome=Passed()
    )
    other = replace(ok, scope=verification.ScopeName("not-planned"))
    for items in ((), (ok, ok), (ok, other)):
        driver = _driver(requests=requests, reply=FrozenList(items))
        done = session.execute(
            program, initial=FrozenList[str](), driver=driver
        )
        assert done.refusals
        assert not done.written
        assert done.coverage is None


def test_changing_the_plan_or_failing_to_recheck_prevents_completion() -> None:
    keys = _running()
    requests = _fresh_requests(keys)
    session = Checks(keys=keys)
    program = session.prepare(_definitions(requests), part=CHECK_PART)
    changed = _controlled_requests(keys, _runner_profile())
    for after in (
        None,
        FrozenOrderedDict[str, verification.Request](),
        changed,
    ):
        done = session.execute(
            program, initial=FrozenList[str](), driver=_driver(requests=after)
        )
        assert not done.written
        assert done.coverage is None
        assert done.refusals


def test_missing_or_stale_check_bindings_call_no_driver() -> None:
    keys = _running()
    requests = _fresh_requests(keys)
    session = Checks(keys=keys)
    program = session.prepare(_definitions(requests), part=CHECK_PART)
    missing = replace(program, checks=FrozenOrderedDict())
    for current, bound in (
        (session, missing),
        (Checks(keys=_running()), program),
    ):
        done = current.execute(
            bound, initial=FrozenList[str](), driver=_driver(requests=requests)
        )
        assert done.refusals
        assert not done.state
        assert done.coverage is None
        assert current.verify(bound, proof=verification.Verify()).refusals


def test_the_generic_executor_cannot_certify_a_pytest_audit() -> None:
    keys = _running()
    profile = _runner_profile()
    requests = _pytest_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    done = session.execute(
        program, initial=FrozenList[str](), driver=_driver(requests=requests)
    )
    assert not done.written
    assert done.coverage is None
    assert any("passing audit" in issue.reason for issue in done.refusals)
    (checked,) = session.verify(program, proof=verification.Verify()).selections
    (decision,) = checked.settled
    assert decision.result == verification.Unproven()


def _trail(
    request: PytestAudit,
    *,
    result: CaseResult = CaseResult.PASSED,
) -> bytes:
    trail = ReadTrail(
        version=1,
        root=str(request.root),
        session=request.session,
        status=int(result is CaseResult.FAILED),
        cases=FrozenList((
            Case(
                test=symbol(f"{TEST_HELPER}::test_plain"),
                result=result,
            ),
        )),
        reads=FrozenList(),
        gaps=FrozenList(),
    )
    return raised(READ_TRAIL.render(trail)).encode()


def test_only_a_matching_audit_can_complete_a_reusable_test(
    tmp_path: Path,
) -> None:
    keys = _running()
    profile = _runner_profile()
    requests = _pytest_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    (key,) = program.plan.keys()
    request = keys.pytest.prepare_audit(
        execution.audit_units(entry(program.plan.checks, CHECK_NAME)),
        root=tmp_path,
        directory=tmp_path,
    )
    store = FakeOutcomes()
    driver = _driver(
        requests=requests, audit=PytestRun(request=request, status=0)
    )
    _ = request.trail.write_bytes(_trail(request))
    done = session.execute(
        program, initial=FrozenList[str](), driver=driver, store=store
    )
    assert done.coverage == program.plan.coverage()
    assert done.written == FrozenOrderedSet((key,))
    assert not any(keys.outcomes(done.written).values())
    assert (
        verification.audited(entry(store.noted(done.written), key)) is not None
    )
    store.reject_reads((key,))
    rejected = session.execute(
        program, initial=FrozenList[str](), driver=driver, store=store
    )
    assert rejected.coverage is None


def test_conflicting_observations_cannot_count_as_a_completed_run() -> None:
    keys = _running()
    profile = _runner_profile()
    requests = _controlled_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    first, *_ = program.plan.keys()
    passed = Observed(outcome=Passed(), commit=Commit("before"))
    keys.observe_all(FrozenOrderedDict(((first, passed),)))
    keys.observe_all(FrozenOrderedDict(((first, _failed()),)))
    done = session.execute(
        program, initial=FrozenList[str](), driver=_driver(requests=requests)
    )
    assert done.coverage is None
    assert first in done.written
    (choice, *_) = _decisions(keys, program.plan, verification.Verify())
    assert choice.result == verification.Unproven()


def test_a_cached_part_never_opens_a_second_snapshot_or_calls_execute() -> None:
    keys = _running()
    profile = _runner_profile()
    requests = _controlled_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    passed = Observed(outcome=Passed(), commit=Commit("before"))
    planned = FrozenList(program.plan.keys())
    keys.observe_all(FrozenOrderedDict((key, passed) for key in planned))
    done = session.execute(
        program, initial=FrozenList[str](), driver=_driver(requests=None)
    )
    assert done.coverage == program.plan.coverage()
    assert done.refresh_seconds is None
    assert not done.written
    assert done.state == (
        "read left a.py",
        "read left b.py",
        "read right a.py",
        "read right b.py",
    )


def test_a_private_destination_cannot_hide_a_shared_conflict() -> None:
    keys = _running()
    profile = _runner_profile()
    requests = _controlled_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    first, *_ = program.plan.keys()
    passed = Observed(outcome=Passed(), commit=Commit("before"))
    keys.observe_all(FrozenOrderedDict(((first, passed),)))
    keys.observe_all(FrozenOrderedDict(((first, _failed()),)))
    store = FakeOutcomes()
    done = session.execute(
        program,
        initial=FrozenList[str](),
        driver=_driver(requests=requests),
        store=store,
    )
    assert done.coverage is None
    assert done.refusals
    assert any("contradictory" in issue.reason for issue in done.refusals)
    assert first not in done.written
    assert store.noted((first,)).get(first) is None


def test_a_settled_pass_must_still_agree_after_the_other_checks() -> None:
    keys = _running()
    profile = _runner_profile()
    requests = _controlled_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    first, *_ = program.plan.keys()
    passed = Observed(outcome=Passed(), commit=Commit("before"))
    keys.observe_all(FrozenOrderedDict(((first, passed),)))

    def changed() -> None:
        keys.observe_all(FrozenOrderedDict(((first, _failed()),)))

    done = session.execute(
        program,
        initial=FrozenList[str](),
        driver=_driver(requests=requests, on_present=changed),
    )
    assert done.coverage is None
    assert done.refusals


def test_a_declined_result_names_the_scope_and_the_reason() -> None:
    keys = _running()
    requests = _fresh_requests(keys)
    session = Checks(keys=keys)
    program = session.prepare(_definitions(requests), part=CHECK_PART)
    declined = execution.Completion(
        scope=verification.ScopeName("."), outcome=None
    )
    done = session.execute(
        program,
        initial=FrozenList[str](),
        driver=_driver(requests=requests, reply=FrozenList((declined,))),
    )
    assert done.coverage is None
    (refusal,) = done.refusals
    assert refusal.check == CHECK_NAME
    assert refusal.scope == declined.scope
    assert "outcome" in refusal.reason


def test_an_audit_cannot_publish_the_passing_half_of_a_contradiction(
    tmp_path: Path,
) -> None:
    keys = _running()
    profile = _runner_profile()
    original = _pytest_requests(keys, profile)
    match entry(original, CHECK_NAME):
        case [target]:
            other = replace(target, scope=verification.ScopeName("alias"))
        case _:
            raise AssertionError
    requests = FrozenOrderedDict[str, verification.Request]((
        (CHECK_NAME, FrozenList((target, other))),
    ))
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    request = keys.pytest.prepare_audit(
        execution.audit_units(entry(program.plan.checks, CHECK_NAME)),
        root=tmp_path,
        directory=tmp_path,
    )
    _ = request.trail.write_bytes(_trail(request))
    driver = _driver(
        requests=requests,
        audit=PytestRun(request=request, status=0),
        reply=FrozenList((
            execution.Completion(scope=target.scope, outcome=Passed()),
            execution.Completion(scope=other.scope, outcome=_failed().outcome),
        )),
    )
    done = session.execute(program, initial=FrozenList[str](), driver=driver)
    assert done.coverage is None
    assert not done.written
    assert not any(keys.outcomes(program.plan.keys()).values())


def _prepared_audit(
    keys: Keys,
    program: execution.Program[str],
    *,
    folder: Path,
    result: CaseResult,
) -> PytestRun:
    request = keys.pytest.prepare_audit(
        execution.audit_units(entry(program.plan.checks, CHECK_NAME)),
        root=folder,
        directory=folder,
    )
    _ = request.trail.write_bytes(_trail(request, result=result))
    return PytestRun(request=request, status=int(result is CaseResult.FAILED))


def test_a_declined_case_still_rejects_a_concurrent_pass(
    tmp_path: Path,
) -> None:
    keys = _running()
    profile = _runner_profile()
    requests = _pytest_requests(keys, profile)
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    (key,) = program.plan.keys()

    def passed_elsewhere() -> None:
        passed = Observed(
            outcome=Passed(),
            commit=Commit("other"),
            evidence=Evidence.PYTEST_READS,
        )
        keys.observe_all(FrozenOrderedDict(((key, passed),)))

    declined = execution.Completion(
        scope=verification.ScopeName("plain"), outcome=None
    )
    driver = _driver(
        requests=requests,
        audit=_prepared_audit(
            keys, program, folder=tmp_path, result=CaseResult.FAILED
        ),
        reply=FrozenList((declined,)),
        on_present=passed_elsewhere,
    )
    done = session.execute(program, initial=FrozenList[str](), driver=driver)
    assert done.coverage is None
    assert key in keys.application.outcomes.rejected_reads((key,))
    (decision,) = _decisions(keys, program.plan, verification.Verify())
    assert decision.result == verification.Unproven()


def test_an_unfinished_scan_keeps_an_independent_audited_pass(
    tmp_path: Path,
) -> None:
    keys = _running()
    profile = _runner_profile()
    requests = _pytest_requests(keys, profile) | FrozenOrderedDict[
        str, verification.Request
    ]((("another", _scan(keys)),))
    session = Checks(keys=keys)
    program = session.prepare(
        _definitions(requests), part=CHECK_PART, enforced=(profile,)
    )
    (key,) = program.plan.keys()
    driver = _driver(
        requests=requests,
        audit=_prepared_audit(
            keys, program, folder=tmp_path, result=CaseResult.PASSED
        ),
    )

    def incomplete(
        state: _Events,
        selection: execution.Selection[str],
        /,
    ) -> Reply[_Events]:
        if selection.name == "another":
            declined = execution.Completion(
                scope=verification.ScopeName("."), outcome=None
            )
            return Reply(state=state, completed=FrozenList((declined,)))
        return driver.execute(state, selection)

    done = session.execute(
        program,
        initial=FrozenList[str](),
        driver=replace(driver, execute=incomplete),
    )
    assert done.coverage is None
    assert key in done.written
    (decision,) = _decisions(keys, program.plan, verification.Verify())
    assert decision.result == Passed()
