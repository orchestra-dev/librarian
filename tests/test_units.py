from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core import units, verification
from librarian.core.declarations import AlwaysRuns, Declarations, Limit
from librarian.core.edges import Edge, EdgeKind, Site
from librarian.core.explanations import ChangedKey, UnchangedKey
from librarian.core.hermetic import (
    FixedInput,
    InputEffect,
    Isolation,
    MissingProfile,
    ProcessProfile,
    ProfileInputUnavailable,
    ProfileUnavailable,
    RequiresExecution,
    RunnerProfile,
    process_limitation,
)
from librarian.core.holds import Aspect, Commit, ReadFact
from librarian.core.keys import Invocation, Key, Part, Snapshot, Version
from librarian.core.outcomes import Evidence, NonDeterministic, Observed, Passed
from librarian.core.python_bindings import ModuleName
from librarian.core.selection import Named, Settings, UnknownName, Unparsed
from librarian.core.settings import KeyPath, key_path
from librarian.core.tree import NotADirectory, Untracked, file_tree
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
    RuleCode,
    RuleGroup,
    RuleId,
    RuleTool,
    Tool,
    ToolName,
    Unit,
    Unsupported,
    Whole,
)
from librarian.core.verification import FileScan, RuleSelection, Target
from librarian.shell.interfaces.library import Keys
from tests import unit_plans
from tests.fakes import FakeOutcomes
from tests.support import entry, repo_path, symbol, tracked_file
from tests.unit_plans import (
    APP,
    CHECK_NAME,
    CHECK_PART,
    CODE,
    HELPER_TESTS,
    INTERFACED,
    LIB,
    LIB_TEXT,
    LOCAL,
    LONG,
    MID,
    MID_TEXT,
    NO_EDGES,
    PRINTS,
    PYPROJECT,
    RULE,
    SUBJECTS,
    TEST_HELPER,
    TEST_OTHER,
    TEXTS,
    VERSION,
)
lazy from librarian.core.reaches import UnitKey
lazy from librarian.core.units import Subject

DOUBLED: Final = Change(replaced="1", replacement="2")


RULES: Final = LONG, PRINTS


def _in(keys: Keys, path_text: str) -> InFile:
    return InFile(file=tracked_file(keys.tree, path_text))


def _units(keys: Keys) -> OrderedSequence[Unit]:
    return FrozenList.of(
        Unit(
            check=unit_plans.check(keys, unit_plans.file_rule(keys, rule)),
            subject=_in(keys, path),
        )
        for rule in RULES
        for path in SUBJECTS
    )


def _keyed(keys: Keys) -> FrozenList[UnitKey]:
    return FrozenList.of(keys.analysis.static_unit_keys(_units(keys)).values())


def _one(
    keys: Keys,
    *,
    version: Version = VERSION,
    rule: str = LONG,
    subject: str = "a.py",
) -> UnitKey:
    unit = Unit(
        check=unit_plans.check(
            keys, unit_plans.file_rule(keys, rule), version=version
        ),
        subject=_in(keys, subject),
    )
    return entry(keys.analysis.static_unit_keys((unit,)), unit)


def test_a_local_unit_keys_alike_over_unchanged_files() -> None:
    assert _one(unit_plans.open_keys()) == _one(unit_plans.open_keys())


def test_rechecking_the_same_reads_reuses_digests_but_keys_the_current_tool() -> (
    None
):
    keys = unit_plans.open_keys()
    sample, *_ = _units(keys)
    before = keys.reads.key((sample,))
    fresh = keys.refreshed()
    assert isinstance(fresh, Keys)
    tool = amend(sample.check.tool, to(Tool, version=Version("next")))
    changed = amend(
        sample, to(Unit, check=amend(sample.check, to(Check, tool=tool)))
    )
    after = fresh.reads.key((changed,))
    assert after.digests is before.digests
    assert entry(after.keys, changed) != entry(before.keys, sample)
    assert FrozenList.of(after.keys) == (changed,)


def test_a_new_file_digest_cannot_reuse_read_analysis_on_the_same_graph() -> (
    None
):
    keys = unit_plans.open_keys()
    before = _one(keys)
    edited = unit_plans.open_keys(("a.py", "x = 2\n"))
    after = amend(keys.session, to(Snapshot, files=edited.session.files))
    changed = amend(keys, to(Keys, session=after))
    assert _one(changed) == _one(edited) != before
    assert _one(keys) == before


def test_a_local_unit_key_follows_its_rule_file() -> None:
    assert _one(
        unit_plans.open_keys((LONG, "id: long\nseverity: error\n"))
    ) != _one(unit_plans.open_keys())


def test_a_local_unit_key_follows_its_subject_file() -> None:
    assert _one(unit_plans.open_keys(("a.py", "x = 2\n"))) != _one(
        unit_plans.open_keys()
    )


def test_a_local_unit_key_follows_the_tool_version() -> None:
    keys = unit_plans.open_keys()
    assert _one(keys, version=Version("0.41.0")) != _one(keys)


def test_a_local_unit_key_follows_a_setting_its_check_reads() -> None:
    longer = "[tool.ruff]\nline-length = 100\n\n[tool.mypy]\nstrict = true\n"
    assert _one(unit_plans.open_keys((PYPROJECT, longer))) != _one(
        unit_plans.open_keys()
    )


def test_a_local_unit_key_stays_when_a_setting_it_does_not_read_changes() -> (
    None
):
    looser = "[tool.ruff]\nline-length = 80\n\n[tool.mypy]\nstrict = false\n"
    assert _one(unit_plans.open_keys((PYPROJECT, looser))) == _one(
        unit_plans.open_keys()
    )


def test_a_local_unit_key_stays_when_another_file_changes() -> None:
    edited = unit_plans.open_keys(
        ("c.py", "z = 4\n"), ("b.py", "y = 3\n"), (PRINTS, "id: p\n")
    )
    assert _one(edited) == _one(unit_plans.open_keys())


def test_a_unit_gets_its_finding_back_until_its_subject_changes() -> None:
    outcomes = FakeOutcomes()
    keys = unit_plans.open_keys(outcomes=outcomes)
    key = _one(keys)
    assert isinstance(key, str)
    keys.observe_all(FrozenOrderedDict((key, unit_plans.failed())))
    unrelated = unit_plans.open_keys(("c.py", "z = 4\n"), outcomes=outcomes)
    assert _one(unrelated) == key
    assert entry(unrelated.outcomes((key,)), key) == unit_plans.failed()
    edited = unit_plans.open_keys(("a.py", "x = 2\n"), outcomes=outcomes)
    rekeyed = _one(edited)
    assert isinstance(rekeyed, str)
    assert rekeyed != key
    assert edited.outcomes((rekeyed,)) == FrozenOrderedDict((rekeyed, None))


def test_units_of_one_rule_on_one_file_key_apart_from_the_others() -> None:
    keyed = _keyed(unit_plans.open_keys())
    assert len(FrozenOrderedSet.of(keyed)) == len(keyed)


def test_editing_one_rule_file_changes_only_that_rules_unit_keys() -> None:
    keys = unit_plans.open_keys()
    before = keys.analysis.static_unit_keys(_units(keys))
    after = unit_plans.open_keys((
        LONG,
        "id: long\nseverity: error\n",
    )).analysis.static_unit_keys(_units(keys))
    assert FrozenOrderedSet.of(
        (unit.check.rule, unit.subject)
        for unit, key in before.items()
        if after.get(unit) != key
    ) == FrozenOrderedSet.of(
        (unit_plans.file_rule(keys, LONG), _in(keys, path)) for path in SUBJECTS
    )


def _coded(keys: Keys) -> UnitKey:
    rule = entry(keys.session.graph.by_id, symbol("checks.py::rule"))
    unit = Unit(
        check=unit_plans.check(keys, RuleCode(symbol=rule)),
        subject=_in(keys, "a.py"),
    )
    return entry(keys.analysis.static_unit_keys((unit,)), unit)


def _code(helper: str, other: str) -> str:
    return RULE.decode().replace("return 1", helper).replace("return 2", other)


def test_a_code_rule_unit_key_follows_what_the_rule_calls() -> None:
    edited = unit_plans.open_keys((CODE, _code("return 9", "return 2")))
    assert _coded(edited) != _coded(unit_plans.open_keys())


def test_a_code_rule_unit_key_stays_when_code_it_does_not_call_changes() -> (
    None
):
    edited = unit_plans.open_keys((CODE, _code("return 1", "return 9")))
    assert _coded(edited) == _coded(unit_plans.open_keys())


def _grouped(keys: Keys, *, tool: str = "lint") -> UnitKey:
    code = entry(keys.session.graph.by_id, symbol("checks.py::rule"))
    rule = RuleGroup(
        rules=FrozenList(
            RuleTool(id=RuleId(tool)),
            unit_plans.file_rule(keys, LONG),
            RuleCode(symbol=code),
        ),
    )
    unit = Unit(check=unit_plans.check(keys, rule), subject=_in(keys, "a.py"))
    return entry(keys.analysis.static_unit_keys((unit,)), unit)


def test_a_grouped_rule_keys_on_its_tool_rule_file_and_code_dependencies() -> (
    None
):
    baseline = _grouped(unit_plans.open_keys())
    assert _grouped(unit_plans.open_keys(), tool="format") != baseline
    assert (
        _grouped(unit_plans.open_keys((LONG, "id: long\nseverity: error\n")))
        != baseline
    )
    assert (
        _grouped(unit_plans.open_keys((CODE, _code("return 9", "return 2"))))
        != baseline
    )
    assert (
        _grouped(unit_plans.open_keys((CODE, _code("return 1", "return 9"))))
        == baseline
    )


def _tooled(keys: Keys, rule: str) -> UnitKey:
    unit = Unit(
        check=unit_plans.check(keys, RuleTool(id=RuleId(rule))),
        subject=_in(keys, "a.py"),
    )
    return entry(keys.analysis.static_unit_keys((unit,)), unit)


def test_rules_inside_one_tool_key_apart() -> None:
    keys = unit_plans.open_keys()
    assert _tooled(keys, "E501") != _tooled(keys, "F401")


def test_a_tool_rule_unit_key_stays_when_rule_files_change() -> None:
    edited = unit_plans.open_keys(
        (LONG, "id: other\n"), (CODE, _code("return 9", ""))
    )
    assert _tooled(edited, "E501") == _tooled(unit_plans.open_keys(), "E501")


def _spanning(keys: Keys, subject: Subject) -> UnitKey:
    unit = Unit(
        check=unit_plans.check(keys, unit_plans.file_rule(keys, LONG)),
        subject=subject,
    )
    return entry(keys.analysis.static_unit_keys((unit,)), unit)


def _in_part(keys: Keys, path_text: str) -> UnitKey:
    return _spanning(keys, InPart(part=Part(path=repo_path(path_text))))


def test_a_local_part_unit_key_follows_a_file_under_its_part() -> None:
    edited = unit_plans.open_keys((
        TEST_OTHER,
        "def test_other():\n    assert True\n",
    ))
    before = _in_part(unit_plans.open_keys(), "tests")
    assert isinstance(before, str)
    assert _in_part(edited, "tests") != before


def test_a_local_part_unit_key_stays_when_a_file_outside_it_changes() -> None:
    edited = unit_plans.open_keys(("c.py", "z = 4\n"))
    assert _in_part(edited, "tests") == _in_part(
        unit_plans.open_keys(), "tests"
    )


def test_a_local_part_unit_on_an_untracked_path_keys_as_untracked() -> None:
    assert _in_part(unit_plans.open_keys(), "nowhere") == Untracked(
        path=repo_path("nowhere")
    )


def test_a_local_part_unit_on_a_file_keys_as_not_a_directory() -> None:
    assert _in_part(unit_plans.open_keys(), "a.py") == NotADirectory(
        path=repo_path("a.py")
    )


def test_a_local_whole_unit_key_follows_any_tracked_file() -> None:
    before = _spanning(unit_plans.open_keys(), Whole())
    assert isinstance(before, str)
    assert (
        _spanning(unit_plans.open_keys(("c.py", "z = 4\n")), Whole()) != before
    )
    assert (
        _spanning(unit_plans.open_keys((TEST_OTHER, "x = 0\n")), Whole())
        != before
    )


def test_a_local_whole_unit_keys_alike_over_unchanged_files() -> None:
    assert _spanning(unit_plans.open_keys(), Whole()) == _spanning(
        unit_plans.open_keys(), Whole()
    )


def test_a_unit_whose_config_names_no_symbol_keys_as_the_unknown_name() -> None:
    keys = unit_plans.open_keys()
    missing = Named(
        module=ModuleName("nowhere"), qualname=symbol("a.py::f").qualname
    )
    under = key_path("tool.ruff")
    assert isinstance(under, KeyPath)
    input_check = unit_plans.check(keys, unit_plans.file_rule(keys, LONG))
    check = amend(
        input_check,
        to(
            Check,
            config=FrozenList(Settings(of=missing, under=under)),
        ),
    )
    unit = Unit(check=check, subject=_in(keys, "a.py"))
    found = keys.analysis.static_unit_keys((unit,))
    assert entry(found, unit) == UnknownName(name=missing)


def _mutant(
    keys: Keys,
    *,
    mutated: str = "helper",
    occurrence: int = 0,
) -> Unit:
    found = entry(keys.session.graph.by_id, symbol(f"checks.py::{mutated}"))
    return Unit(
        check=amend(
            unit_plans.check(keys, RuleTool(id=RuleId("mutmut"))),
            to(
                Check,
                tool=Tool(name=ToolName("mutmut"), version=Version("3.0.0")),
                invocation=Invocation(arguments=FrozenList("mutmut", "run")),
                reach=Composed(by=unit_plans.pytest_check(keys)),
            ),
        ),
        subject=Mutant(
            symbol=found,
            mutation=Mutation(change=DOUBLED, occurrence=occurrence),
        ),
    )


def _mutated(*edits: tuple[str, str]) -> UnitKey:
    keys = unit_plans.open_keys(*edits)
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
    keys = unit_plans.open_keys()
    units = FrozenList(_mutant(keys), _mutant(keys, occurrence=1))
    found = keys.analysis.static_unit_keys(units)
    unique_values = FrozenOrderedSet.of(found.values())
    assert len(unique_values) == len(units)


def _composed_by(keys: Keys, by: Check) -> Unit:
    mutant = _mutant(keys)
    return amend(
        mutant,
        to(Unit, check=amend(mutant.check, to(Check, reach=Composed(by=by)))),
    )


def test_a_static_key_without_a_profile_cannot_reuse_a_result() -> None:
    keys = unit_plans.profile_keys()
    iterator_units = iter(_units(keys))
    unit = next(iterator_units)
    static = entry(keys.analysis.static_unit_keys((unit,)), unit)
    assert isinstance(static, str)
    keys.observe_all(FrozenOrderedDict((static, unit_plans.failed())))
    assert entry(keys.unit_keys((unit,)), unit) == AlwaysRuns(
        execution=MissingProfile()
    )


def test_a_runner_profile_keys_the_tracked_inputs_it_enforces() -> None:
    keys = unit_plans.profile_keys()
    iterator_units = iter(_units(keys))
    base = next(iterator_units)
    profile = unit_plans.runner_profile()
    unit = amend(
        base, to(Unit, check=amend(base.check, to(Check, execution=profile)))
    )
    before = entry(keys.unit_keys((unit,), enforced=(profile,)), unit)
    changed = unit_plans.profile_keys((PRINTS, "id: a-different-value\n"))
    assert isinstance(before, str)
    assert (
        entry(changed.unit_keys((unit,), enforced=(profile,)), unit) != before
    )


def test_a_runner_reports_an_unavailable_profile_even_with_a_matching_result() -> (
    None
):
    keys = unit_plans.profile_keys()
    iterator_units = iter(_units(keys))
    base = next(iterator_units)
    profile = unit_plans.runner_profile()
    unit = amend(
        base, to(Unit, check=amend(base.check, to(Check, execution=profile)))
    )
    key = entry(keys.unit_keys((unit,), enforced=(profile,)), unit)
    assert isinstance(key, str)
    keys.observe_all(FrozenOrderedDict((key, unit_plans.failed())))
    blocked = AlwaysRuns(execution=ProfileUnavailable(recipe=profile.recipe))
    assert entry(keys.unit_keys((unit,)), unit) == blocked
    explained = entry(keys.analysis.explain((unit,)), unit)
    assert explained.key == key
    assert explained.outcome == unit_plans.failed()
    assert explained.execution == blocked
    assert explained.rejection is None
    [same] = keys.analysis.compare(
        keys, units=(unit,), enforced=iter((profile,))
    )
    assert same.before is not None
    assert same.before.execution is None
    assert same.after == same.before
    assert same.key_change == UnchangedKey()


def test_a_runner_cannot_bound_an_input_with_an_untracked_path() -> None:
    keys = unit_plans.profile_keys()
    iterator_units = iter(_units(keys))
    base = next(iterator_units)
    path = repo_path("missing.py")
    profile = amend(unit_plans.runner_profile(), to(RunnerProfile, recipe=path))
    unit = amend(
        base, to(Unit, check=amend(base.check, to(Check, execution=profile)))
    )
    assert entry(
        keys.unit_keys((unit,), enforced=(profile,)), unit
    ) == AlwaysRuns(execution=ProfileInputUnavailable(path=path))


def test_an_omitted_runner_input_requires_execution() -> None:
    keys = unit_plans.profile_keys()
    iterator_units = iter(_units(keys))
    base = next(iterator_units)
    profile = amend(
        unit_plans.runner_profile(),
        to(RunnerProfile, inputs=FrozenOrderedDict()),
    )
    unit = amend(
        base, to(Unit, check=amend(base.check, to(Check, execution=profile)))
    )
    assert entry(keys.unit_keys((unit,)), unit) == AlwaysRuns(
        execution=RequiresExecution(inputs=FrozenOrderedSet.of(InputEffect))
    )


def test_a_process_requires_execution_even_when_the_requested_isolation_succeeds() -> (
    None
):
    keys = unit_plans.profile_keys()
    iterator_units = iter(_units(keys))
    base = next(iterator_units)
    for isolation in Isolation:
        profile = ProcessProfile(isolation=isolation)
        unit = amend(
            base,
            to(Unit, check=amend(base.check, to(Check, execution=profile))),
        )
        reason = process_limitation(profile, isolation=isolation)
        assert reason.unavailable is None
        assert InputEffect.CLOCK in reason.inputs
        assert InputEffect.NATIVE_INPUTS in reason.inputs
        assert entry(keys.unit_keys((unit,)), unit) == AlwaysRuns(
            execution=reason
        )
    requested = ProcessProfile(isolation=Isolation.NAMESPACES)
    assert process_limitation(
        requested, isolation=Isolation.HOST
    ) == RequiresExecution(
        inputs=FrozenOrderedSet.of(InputEffect),
        unavailable=Isolation.NAMESPACES,
    )


def test_process_limitations_force_the_composed_check_to_execute() -> None:
    keys = unit_plans.profile_keys()
    check = amend(
        unit_plans.pytest_check(keys), to(Check, execution=ProcessProfile())
    )
    base = _composed_by(keys, check)
    profile = unit_plans.runner_profile()
    unit = amend(
        base, to(Unit, check=amend(base.check, to(Check, execution=profile)))
    )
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
    keys = unit_plans.profile_keys()
    profile = unit_plans.runner_profile()
    check = amend(unit_plans.pytest_check(keys), to(Check, execution=profile))
    base = _composed_by(keys, check)
    outer = amend(
        profile,
        to(
            RunnerProfile,
            inputs=FrozenOrderedDict.of_pairs(
                (effect, FixedInput()) for effect in InputEffect
            ),
        ),
    )
    unit = amend(
        base, to(Unit, check=amend(base.check, to(Check, execution=outer)))
    )
    changed = unit_plans.profile_keys((PRINTS, "id: new\n"))
    before = entry(keys.unit_keys((unit,), enforced=(profile, outer)), unit)
    after = entry(changed.unit_keys((unit,), enforced=(profile, outer)), unit)
    assert isinstance(before, str)
    assert isinstance(after, str)
    assert before != after


def test_a_change_to_pytest_isolation_changes_its_static_key() -> None:
    keys = unit_plans.open_keys()
    iterator_units = iter(_units(keys))
    base = next(iterator_units)
    first = amend(
        base,
        to(
            Unit, check=amend(base.check, to(Check, execution=ProcessProfile()))
        ),
    )
    second = amend(
        base,
        to(
            Unit,
            check=amend(
                base.check,
                to(
                    Check,
                    execution=ProcessProfile(isolation=Isolation.NAMESPACES),
                ),
            ),
        ),
    )
    keyed = keys.analysis.static_unit_keys((first, second))
    assert entry(keyed, first) != entry(keyed, second)


def test_a_mutant_whose_covering_test_is_unsupported_comes_back_so() -> None:
    keys = unit_plans.open_keys()
    by = amend(unit_plans.pytest_check(keys), to(Check, reach=LOCAL))
    unit = _composed_by(keys, by)
    test = entry(
        keys.session.graph.by_id, symbol(f"{TEST_HELPER}::test_helper")
    )
    assert entry(keys.analysis.static_unit_keys((unit,)), unit) == Unsupported(
        reach=LOCAL, subject=units.TestCase(test=test, case=None)
    )


def test_a_mutant_whose_covering_test_names_no_symbol_keys_as_it() -> None:
    keys = unit_plans.open_keys()
    missing = Named(
        module=ModuleName("nowhere"), qualname=symbol("a.py::f").qualname
    )
    under = key_path("tool.ruff")
    assert isinstance(under, KeyPath)
    by = amend(
        unit_plans.pytest_check(keys),
        to(
            Check,
            config=FrozenList(Settings(of=missing, under=under)),
        ),
    )
    unit = _composed_by(keys, by)
    assert entry(keys.analysis.static_unit_keys((unit,)), unit) == UnknownName(
        name=missing
    )


def test_a_composed_unit_on_a_file_comes_back_unsupported() -> None:
    keys = unit_plans.open_keys()
    check = amend(
        unit_plans.check(keys, RuleTool(id=RuleId("mutmut"))),
        to(
            Check,
            reach=Composed(by=unit_plans.pytest_check(keys)),
        ),
    )
    unit = Unit(check=check, subject=_in(keys, "a.py"))
    assert keys.analysis.static_unit_keys((unit,)) == FrozenOrderedDict((
        unit,
        Unsupported(reach=check.reach, subject=unit.subject),
    ))


def _interfaced(keys: Keys) -> OrderedMapping[str, UnitKey]:
    check = unit_plans.check(
        keys, unit_plans.file_rule(keys, LONG), reach=Interface()
    )
    wanted = FrozenOrderedDict.of_pairs(
        (path, Unit(check=check, subject=_in(keys, path)))
        for path in INTERFACED
    )
    keyed = keys.analysis.static_unit_keys(wanted.values())
    return FrozenOrderedDict.of_pairs(
        (path, entry(keyed, unit)) for path, unit in wanted.items()
    )


def test_units_reading_a_file_with_a_syntax_error_are_unparsed() -> None:
    keys = unit_plans.open_keys(syntax_errors=(LIB,))
    unparsed = Unparsed(path=repo_path(LIB))
    assert _interfaced(keys) == FrozenOrderedDict.of_pairs(
        (path, unparsed) for path in INTERFACED
    )
    assert _spanning(keys, _in(keys, LIB)) == unparsed
    spanning = _spanning(keys, _in(keys, "a.py"))
    assert isinstance(spanning, str)


def test_a_syntax_error_outside_a_units_support_leaves_its_key() -> None:
    clean = _interfaced(unit_plans.open_keys())
    broken = _interfaced(unit_plans.open_keys(syntax_errors=(APP,)))
    assert broken == FrozenOrderedDict.of_pairs(
        clean.items()
    ) | FrozenOrderedDict((APP, Unparsed(path=repo_path(APP))))


def _changed(
    *edits: tuple[str, str],
    edges: OrderedSequence[Edge] = NO_EDGES,
) -> OrderedSet[str]:
    before = _interfaced(unit_plans.open_keys())
    after = _interfaced(unit_plans.open_keys(*edits, edges=edges))
    return FrozenOrderedSet.of(
        path for path in INTERFACED if entry(after, path) != entry(before, path)
    )


def test_a_body_edit_changes_the_interface_keys_of_its_own_file_only() -> None:
    edited = LIB_TEXT.replace("return x", "return x + 1")
    assert _changed((LIB, edited)) == FrozenOrderedSet(LIB)


def test_a_call_added_in_a_body_changes_the_interface_keys_of_its_file() -> (
    None
):
    edited = MID_TEXT.replace("return x", "return x + helper()")
    call = unit_plans.edge(
        "mid.py::wrap", "checks.py::helper", kind=EdgeKind.CALL, site=Site.BODY
    )
    assert _changed((MID, edited), edges=FrozenList(call)) == FrozenOrderedSet(
        MID
    )


def test_a_signature_edit_changes_the_interface_keys_of_its_importers() -> None:
    edited = LIB_TEXT.replace("x: int)", "x: int, y: int = 0)")
    assert _changed((LIB, edited)) == FrozenOrderedSet.of(INTERFACED)


def test_the_comparison_names_the_signature_read_by_the_importer() -> None:
    before = unit_plans.open_keys()
    body = unit_plans.open_keys((
        LIB,
        LIB_TEXT.replace("return x", "return x + 1"),
    ))
    signature = unit_plans.open_keys((
        LIB,
        LIB_TEXT.replace("x: int)", "x: int, y: int = 0)"),
    ))
    unit = Unit(
        check=unit_plans.check(
            before, unit_plans.file_rule(before, LONG), reach=Interface()
        ),
        subject=_in(before, APP),
    )
    [unchanged] = before.analysis.compare(body, units=(unit,))
    assert unchanged.key_change == UnchangedKey()
    assert unchanged.changes is not None
    assert not unchanged.changes.reads

    [changed] = before.analysis.compare(signature, units=(unit,))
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
    assert _changed((LIB, edited)) == FrozenOrderedSet(LIB, APP)


def test_an_interface_unit_without_a_file_comes_back_unsupported() -> None:
    keys = unit_plans.open_keys()
    subject: Subject = Whole()
    check = unit_plans.check(
        keys, unit_plans.file_rule(keys, LONG), reach=Interface()
    )
    unit = Unit(check=check, subject=subject)
    assert keys.analysis.static_unit_keys((unit,)) == FrozenOrderedDict((
        unit,
        Unsupported(reach=Interface(), subject=subject),
    ))


def test_a_removed_file_cannot_receive_a_new_local_check_key() -> None:
    keys = unit_plans.profile_keys()
    iterator_units = iter(_units(keys))
    unit = next(iterator_units)
    profile = unit_plans.runner_profile()
    check = amend(unit.check, to(Check, execution=profile))
    subject = amend(unit, to(Unit, check=check))
    assert isinstance(subject.subject, InFile)
    absent = subject.subject.file.path
    remaining = FrozenOrderedDict.of_pairs(
        (path, digest)
        for path, digest in keys.session.files.items()
        if path != absent
    )
    tree = file_tree(FrozenList.of(remaining))
    snapshot = amend(keys.session, to(Snapshot, files=remaining, tree=tree))
    after = amend(keys, to(Keys, session=snapshot))
    item_unit_keys = entry(
        keys.unit_keys((subject,), enforced=(profile,)), subject
    )
    assert isinstance(item_unit_keys, str)
    assert entry(
        after.unit_keys((subject,), enforced=(profile,)), subject
    ) == Untracked(path=absent)


def test_a_removed_definition_in_an_indexed_file_cannot_be_reused() -> None:
    before = unit_plans.profile_keys()
    profile = unit_plans.runner_profile()
    test = entry(
        before.session.graph.by_id, symbol(f"{TEST_HELPER}::test_plain")
    )
    unit = Unit(
        check=amend(
            unit_plans.pytest_check(before), to(Check, execution=profile)
        ),
        subject=units.TestCase(test=test, case=None),
    )
    after = unit_plans.profile_keys((
        TEST_HELPER,
        HELPER_TESTS.replace("test_plain", "former"),
    ))
    item_unit_keys = entry(before.unit_keys((unit,), enforced=(profile,)), unit)
    assert isinstance(item_unit_keys, str)
    [comparison] = before.analysis.compare(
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
    before = unit_plans.profile_keys()
    helper = entry(before.session.graph.by_id, symbol("checks.py::helper"))
    rule = RuleGroup(
        rules=FrozenList(
            unit_plans.file_rule(before, LONG), RuleCode(symbol=helper)
        )
    )
    local = Unit(
        check=unit_plans.check(before, rule), subject=_in(before, "a.py")
    )
    mutant = _mutant(before)
    after = unit_plans.profile_keys((
        CODE,
        RULE.decode().replace("helper", "moved"),
    ))
    cases = FrozenList(local, mutant)
    assert all(
        isinstance(key, str)
        for key in before.analysis.static_unit_keys(cases).values()
    )
    blocked = AlwaysRuns(limits=FrozenOrderedSet(Limit.MISSING_DEFINITION))
    assert after.analysis.static_unit_keys(cases) == FrozenOrderedDict.of_pairs(
        (unit, blocked) for unit in cases
    )
    assert (
        Limit.MISSING_DEFINITION
        in after.analysis.language_capability(local).limits
    )


def _plan(keys: Keys, scan: verification.FileScan) -> verification.Plan:
    return keys.plan(FrozenOrderedDict((CHECK_NAME, scan)), part=CHECK_PART)


def test_one_fresh_scan_needs_the_whole_invocation_but_never_a_cached_pass() -> (
    None
):
    keys = unit_plans.profile_keys()
    plan = _plan(keys, unit_plans.file_scan(keys))
    assert not plan.refusals
    [item] = entry(plan.checks, CHECK_NAME)
    assert not FrozenList.of(plan.keys())
    assert isinstance(item.required, AlwaysRuns)
    assert item.required.execution == MissingProfile()
    [stamp] = plan.expected()
    verified = verification.Verify(executions=FrozenOrderedSet(stamp))
    [accepted] = unit_plans.decisions(keys, plan, verified)
    assert accepted.result == Passed()
    keys.observe_all(FrozenOrderedDict((item.fingerprint, unit_plans.failed())))
    [new] = unit_plans.decisions(keys, plan, verification.Execute())
    assert new.result == verification.Execute()
    [unproven] = unit_plans.decisions(keys, plan, verification.Verify())
    assert unproven.result == verification.Unproven()


def test_a_fresh_scan_binds_even_rules_that_share_one_source() -> None:
    keys = unit_plans.profile_keys()
    scan = unit_plans.file_scan(keys)
    rule = entry(scan.rules, RuleId("left"))
    [stamp] = _plan(keys, scan).expected()
    verify = verification.Verify(executions=FrozenOrderedSet(stamp))
    check = amend(
        scan.check,
        to(
            Check,
            invocation=Invocation(arguments=FrozenList("other")),
        ),
    )
    for changed in (
        amend(
            scan,
            to(FileScan, rules=FrozenOrderedDict((RuleId("right"), rule))),
        ),
        amend(
            scan,
            to(
                FileScan,
                rules=scan.rules | FrozenOrderedDict((RuleId("new"), rule)),
            ),
        ),
        amend(
            scan,
            to(
                FileScan,
                rules=scan.rules
                | FrozenOrderedDict((
                    RuleId("left"),
                    amend(
                        rule,
                        to(
                            RuleSelection,
                            arguments=FrozenList("--strict"),
                        ),
                    ),
                )),
            ),
        ),
        amend(
            scan,
            to(
                FileScan,
                files=FrozenOrderedSet(tracked_file(keys.tree, "a.py")),
            ),
        ),
        amend(
            scan,
            to(
                FileScan,
                check=check,
            ),
        ),
    ):
        [decision] = unit_plans.decisions(keys, _plan(keys, changed), verify)
        assert decision.result == verification.Unproven()
    for path in (*SUBJECTS, LONG, PRINTS):
        changed_keys = unit_plans.profile_keys((path, "changed\n"))
        [rejected] = unit_plans.decisions(
            changed_keys, _plan(changed_keys, scan), verify
        )
        assert rejected.result == verification.Unproven()


def test_scan_arguments_are_still_inputs_when_the_base_invocation_is_unstated() -> (
    None
):
    keys = unit_plans.open_keys()
    original = unit_plans.file_scan(keys)
    scan = amend(
        original,
        to(
            FileScan,
            check=amend(original.check, to(Check, invocation=units.UNSTATED)),
        ),
    )
    [stamp] = _plan(keys, scan).expected()
    rules = FrozenOrderedDict.of_pairs(
        (
            name,
            amend(rule, to(RuleSelection, arguments=FrozenList("--changed"))),
        )
        for name, rule in scan.rules.items()
    )
    assert (
        stamp
        not in _plan(keys, amend(scan, to(FileScan, rules=rules))).expected()
    )


def test_deleted_and_unparsed_scan_inputs_refuse_the_whole_plan() -> None:
    keys = unit_plans.open_keys()
    scan = unit_plans.file_scan(keys)
    retained = FrozenOrderedDict.of_pairs(
        (path, digest)
        for path, digest in keys.session.files.items()
        if path != repo_path("b.py")
    )
    for bad in (
        amend(
            keys,
            to(Keys, session=amend(keys.session, to(Snapshot, files=retained))),
        ),
        unit_plans.open_keys(syntax_errors=("b.py",)),
        unit_plans.open_keys(syntax_errors=(LONG,)),
    ):
        plan = _plan(bad, scan)
        [refusal] = plan.refusals
        assert "b.py" in refusal.reason or LONG in refusal.reason
        assert not FrozenList.of(plan.expected())
        assert not FrozenList.of(plan.keys())
        assert not bad.decisions(plan, purpose=verification.Execute())


def test_an_enforced_scan_can_reuse_one_rule_on_one_file() -> None:
    keys = unit_plans.profile_keys()
    profile = unit_plans.runner_profile()
    requests = unit_plans.controlled_requests(keys, profile)
    plan = keys.plan(requests, part=CHECK_PART, enforced=(profile,))
    assert not FrozenList.of(plan.expected())
    unique_keys = FrozenOrderedSet.of(plan.keys())
    assert len(unique_keys) == 4
    first, second, third, _ = plan.keys()
    passed = Observed(outcome=Passed(), commit=Commit("first"))
    keys.observe_all(
        FrozenOrderedDict(
            (first, passed), (second, unit_plans.failed()), (third, passed)
        )
    )
    keys.observe_all(FrozenOrderedDict((third, unit_plans.failed())))
    accepted, failed, conflict, missing = unit_plans.decisions(
        keys, plan, verification.Verify()
    )
    assert accepted.result == Passed()
    assert accepted.evidence == passed
    assert failed.result == unit_plans.failed().outcome
    assert isinstance(conflict.evidence, NonDeterministic)
    assert conflict.result == verification.Unproven()
    assert missing.evidence is None
    assert missing.result == verification.Unproven()
    assert FrozenList.of(
        decision.item.scope
        for decision in unit_plans.decisions(keys, plan, verification.Execute())
        if isinstance(decision.result, verification.Execute)
    ) == ("right a.py", "right b.py")


def test_an_enforced_scan_can_key_each_file_once_for_all_its_rules() -> None:
    keys = unit_plans.profile_keys()
    profile = unit_plans.runner_profile()
    [(name, scan)] = unit_plans.controlled_requests(keys, profile).items()
    assert isinstance(scan, verification.FileScan)
    by_file = amend(
        scan, to(verification.FileScan, units=verification.ScanUnits.FILE)
    )
    requests = FrozenOrderedDict((name, by_file))
    plan = keys.plan(requests, part=CHECK_PART, enforced=(profile,))
    assert not FrozenList.of(plan.expected())
    unique_keys = FrozenOrderedSet.of(plan.keys())
    assert len(unique_keys) == 2
    assert FrozenList.of(
        decision.item.scope
        for decision in unit_plans.decisions(keys, plan, verification.Execute())
    ) == ("a.py", "b.py")
    unenforced = keys.plan(requests, part=CHECK_PART)
    assert not FrozenList.of(unenforced.keys())
    items_expected = FrozenList.of(unenforced.expected())
    assert len(items_expected) == 1


def test_a_declared_profile_cannot_authorize_its_own_results() -> None:
    keys = unit_plans.profile_keys()
    profile = unit_plans.runner_profile()
    requests = unit_plans.controlled_requests(keys, profile)
    authorized = keys.plan(requests, part=CHECK_PART, enforced=(profile,))
    assert FrozenList.of(authorized.keys())
    plan = keys.plan(requests, part=CHECK_PART)
    assert not FrozenList.of(plan.keys())
    items_expected = FrozenList.of(plan.expected())
    assert len(items_expected) == 1


def test_eligible_test_needs_an_audited_pass() -> None:
    keys = unit_plans.profile_keys()
    profile = unit_plans.runner_profile()
    requests = unit_plans.pytest_requests(keys, profile)
    plan = keys.plan(requests, part=CHECK_PART, enforced=(profile,))
    [key] = plan.keys()
    assert FrozenList.of(plan.audited_keys()) == (key,)
    passed = Observed(outcome=Passed(), commit=Commit("first"))
    keys.observe_all(FrozenOrderedDict((key, passed)))
    [missing] = unit_plans.decisions(keys, plan, verification.Verify())
    assert missing.result == verification.Unproven()
    audited = amend(passed, to(Observed, evidence=Evidence.PYTEST_READS))
    keys.observe_all(FrozenOrderedDict((key, audited)))
    [accepted] = unit_plans.decisions(keys, plan, verification.Verify())
    assert accepted.evidence == audited
    assert accepted.result == Passed()
    keys.application.outcomes.reject_reads((key,))
    [rejected] = unit_plans.decisions(keys, plan, verification.Execute())
    assert rejected.result == verification.Execute()


def test_a_test_in_a_nested_part_is_keyed_and_needs_an_audited_pass() -> None:
    keys = unit_plans.profile_keys()
    profile = unit_plans.runner_profile()
    requests = unit_plans.pytest_requests(keys, profile)
    nested = keys.plan(
        requests, part=Part(path=repo_path("tests")), enforced=(profile,)
    )
    [inner] = nested.keys()
    assert FrozenList.of(nested.audited_keys()) == (inner,)


def _local_plan(
    keys: Keys,
    *,
    inputs: units.Included | units.Projection,
) -> verification.Plan:
    target = verification.Target(
        scope=verification.ScopeName("."),
        unit=Unit(
            check=unit_plans.check(
                keys,
                unit_plans.file_rule(keys, LONG),
                reach=Local(inputs=inputs),
            ),
            subject=Whole(),
        ),
    )
    return keys.plan(
        FrozenOrderedDict((CHECK_NAME, FrozenList(target))),
        part=CHECK_PART,
    )


def test_replanning_an_ordered_input_list_matches_an_independent_plan() -> None:
    keys = unit_plans.open_keys()
    paths = FrozenOrderedSet(repo_path("a.py"), repo_path("b.py"))
    before = _local_plan(keys, inputs=units.Included(paths=paths))
    reordered = units.Included(paths=FrozenOrderedSet.of(reversed(paths)))
    after = _local_plan(keys, inputs=reordered)
    independent = _local_plan(unit_plans.open_keys(), inputs=reordered)
    assert after == independent
    assert FrozenList.of(before.expected()) != FrozenList.of(after.expected())


def test_declared_paths_bind_descendants_and_refuse_missing_paths() -> None:
    inputs = units.Included(
        paths=FrozenOrderedSet(repo_path("rules"), repo_path("a.py"))
    )
    before = _local_plan(unit_plans.open_keys(), inputs=inputs)
    [stamp] = before.expected()
    assert (
        stamp
        in _local_plan(
            unit_plans.open_keys(("b.py", "changed\n")), inputs=inputs
        ).expected()
    )
    for path in ("a.py", "rules/new.yml", PRINTS):
        assert (
            stamp
            not in _local_plan(
                unit_plans.open_keys((path, "changed\n")), inputs=inputs
            ).expected()
        )
    missing = units.Included(paths=FrozenOrderedSet(repo_path("gone/folder")))
    [failed] = _local_plan(unit_plans.open_keys(), inputs=missing).refusals
    assert "gone/folder" in failed.reason


def test_a_projection_binds_its_digest_and_the_check_support() -> None:
    inputs = units.Projection(digest=Key("original"))
    [stamp] = _local_plan(unit_plans.open_keys(), inputs=inputs).expected()
    assert (
        stamp
        in _local_plan(
            unit_plans.open_keys(("a.py", "ignored\n")), inputs=inputs
        ).expected()
    )
    assert (
        stamp
        not in _local_plan(
            unit_plans.open_keys((LONG, "changed\n")), inputs=inputs
        ).expected()
    )
    assert (
        stamp
        not in _local_plan(
            unit_plans.open_keys(), inputs=units.Projection(digest=Key("new"))
        ).expected()
    )
    assert _local_plan(
        unit_plans.open_keys(), inputs=units.Projection(digest=Key(""))
    ).refusals


def test_a_missing_rule_definition_refuses_execution_despite_the_file_remaining() -> (
    None
):
    keys = unit_plans.profile_keys()
    original = unit_plans.file_scan(keys)
    helper = entry(keys.session.graph.by_id, symbol("checks.py::helper"))
    rule = verification.RuleSelection(definition=RuleCode(symbol=helper))
    scan = amend(
        original,
        to(FileScan, rules=FrozenOrderedDict((RuleId("helper"), rule))),
    )
    after = unit_plans.profile_keys((
        CODE,
        RULE.decode().replace("helper", "moved"),
    ))
    plan = _plan(after, scan)
    [refused] = plan.refusals
    assert "missing_definition" in refused.reason
    assert not FrozenList.of(plan.expected())


def test_an_ambiguous_subject_cannot_be_credited_twice() -> None:
    keys = unit_plans.open_keys()
    iterator_units = iter(_units(keys))
    item = verification.Target(
        unit=next(iterator_units), scope=verification.ScopeName("same")
    )
    plan = keys.plan(
        FrozenOrderedDict((CHECK_NAME, FrozenList(item, item))),
        part=CHECK_PART,
    )
    assert plan.refusals
    assert not FrozenList.of(plan.expected())


def test_a_failed_profile_input_cannot_receive_a_fresh_receipt() -> None:
    keys = unit_plans.profile_keys()
    profile = amend(
        unit_plans.runner_profile(),
        to(RunnerProfile, recipe=repo_path("gone.py")),
    )
    plan = keys.plan(
        unit_plans.controlled_requests(keys, profile),
        part=CHECK_PART,
        enforced=(profile,),
    )
    assert plan.refusals
    assert not FrozenList.of(plan.expected())


def test_selected_files_with_no_rules_cannot_pass_an_empty_scan() -> None:
    keys = unit_plans.open_keys()
    scan = amend(
        unit_plans.file_scan(keys), to(FileScan, rules=FrozenOrderedDict())
    )
    plan = _plan(keys, scan)
    [missing] = plan.refusals
    assert missing.scope == "a.py"
    assert "no rules" in missing.reason
    assert not FrozenList.of(plan.expected())
    revised_scan = amend(scan, to(FileScan, files=FrozenOrderedSet()))
    assert not _plan(keys, revised_scan).refusals


def test_an_ordinary_unit_cannot_claim_extra_test_coverage() -> None:
    keys = unit_plans.open_keys()
    test = entry(keys.session.graph.by_id, symbol(f"{TEST_HELPER}::test_plain"))
    covering = Unit(
        check=unit_plans.pytest_check(keys),
        subject=units.TestCase(test=test, case=None),
    )
    iterator_units = iter(_units(keys))
    target = verification.Target(
        scope=verification.ScopeName("subject"),
        unit=next(iterator_units),
        tests=FrozenOrderedSet(covering),
    )
    request = FrozenOrderedDict[str, verification.Request]((
        CHECK_NAME,
        FrozenList(target),
    ))
    rejected = keys.plan(request, part=CHECK_PART)
    assert rejected.refusals
    assert not FrozenList.of(rejected.expected())
    mutant = amend(target, to(Target, unit=_mutant(keys)))
    accepted = keys.plan(
        FrozenOrderedDict((CHECK_NAME, FrozenList(mutant))),
        part=CHECK_PART,
    )
    assert not accepted.refusals
    assert not FrozenList.of(accepted.keys())
    assert FrozenList.of(accepted.expected())


def _always(text: str) -> Keys:
    keys = unit_plans.profile_keys((TEST_HELPER, text))
    test = symbol(f"{TEST_HELPER}::test_plain")
    declarations = amend(
        keys.session.declarations,
        to(Declarations, always=FrozenOrderedSet(test)),
    )
    return amend(
        keys,
        to(
            Keys,
            session=amend(
                keys.session, to(Snapshot, declarations=declarations)
            ),
        ),
    )


def test_a_new_declaration_with_the_same_graph_rechecks_the_test() -> None:
    keys = unit_plans.profile_keys()
    profile = unit_plans.runner_profile()
    requests = unit_plans.pytest_requests(keys, profile)
    before = keys.plan(requests, part=CHECK_PART, enforced=(profile,))
    assert FrozenList.of(before.keys())
    independent = _always(HELPER_TESTS)
    after = amend(
        keys.session,
        to(Snapshot, declarations=independent.session.declarations),
    )
    changed = amend(keys, to(Keys, session=after))
    current = changed.plan(requests, part=CHECK_PART, enforced=(profile,))
    assert not FrozenList.of(current.keys())
    assert FrozenList.of(current.expected())
    assert current == independent.plan(
        requests, part=CHECK_PART, enforced=(profile,)
    )


def test_a_fresh_execution_cannot_cover_an_edited_always_run_test() -> None:
    profile = unit_plans.runner_profile()
    before = _always(HELPER_TESTS)
    plan = before.plan(
        unit_plans.pytest_requests(before, profile),
        part=CHECK_PART,
        enforced=(profile,),
    )
    assert not FrozenList.of(plan.keys())
    [stamp] = plan.expected()
    after = _always(HELPER_TESTS.replace("assert True", "assert False"))
    edited = after.plan(
        unit_plans.pytest_requests(after, profile),
        part=CHECK_PART,
        enforced=(profile,),
    )
    assert not edited.refusals
    assert not FrozenList.of(edited.keys())
    [decision] = unit_plans.decisions(
        after,
        edited,
        verification.Verify(executions=FrozenOrderedSet(stamp)),
    )
    assert decision.result == verification.Unproven()


def test_an_execution_is_for_the_selected_parameter_case() -> None:
    keys = unit_plans.profile_keys()
    profile = unit_plans.runner_profile()
    first, second = (
        keys.plan(
            unit_plans.pytest_requests(keys, profile, case=case),
            part=CHECK_PART,
            enforced=(profile,),
        )
        for case in ("first", "second")
    )
    [stamp] = first.expected()
    assert stamp not in second.expected()
    [decision] = unit_plans.decisions(
        keys, second, verification.Verify(executions=FrozenOrderedSet(stamp))
    )
    assert decision.result == verification.Unproven()


def test_the_audit_requirement_distinguishes_a_failure_and_a_conflict() -> None:
    keys = unit_plans.profile_keys()
    profile = unit_plans.runner_profile()
    plan = keys.plan(
        unit_plans.pytest_requests(keys, profile),
        part=CHECK_PART,
        enforced=(profile,),
    )
    [key] = plan.keys()
    keys.observe_all(FrozenOrderedDict((key, unit_plans.failed())))
    [failed] = unit_plans.decisions(keys, plan, verification.Verify())
    assert failed.evidence == unit_plans.failed()
    assert failed.result == unit_plans.failed().outcome
    passed = Observed(
        outcome=Passed(),
        commit=Commit("another"),
        evidence=Evidence.PYTEST_READS,
    )
    keys.observe_all(FrozenOrderedDict((key, passed)))
    [contradiction] = unit_plans.decisions(keys, plan, verification.Verify())
    assert isinstance(contradiction.evidence, NonDeterministic)
    assert contradiction.result == verification.Unproven()


def test_an_unparsed_profile_is_not_a_checked_input() -> None:
    clean = unit_plans.profile_keys()
    session = amend(
        clean.session,
        to(Snapshot, syntax_errors=FrozenOrderedSet(repo_path("b.py"))),
    )
    keys = amend(
        clean,
        to(
            Keys,
            session=session,
        ),
    )
    profile = amend(
        unit_plans.runner_profile(), to(RunnerProfile, recipe=repo_path("b.py"))
    )
    problem = keys.plan(
        unit_plans.pytest_requests(keys, profile),
        part=CHECK_PART,
        enforced=(profile,),
    )
    [refusal] = problem.refusals
    assert "b.py" in refusal.reason
    assert not FrozenList.of(problem.expected())
    assert not FrozenList.of(problem.keys())


def test_a_selected_file_cannot_expand_into_a_directory() -> None:
    keys = unit_plans.open_keys()
    texts = FrozenOrderedDict.of_pairs(
        (name if name != "b.py" else "b.py/child.py", text)
        for name, text in TEXTS.items()
    )
    changed = amend(
        keys, to(Keys, session=unit_plans.unit_snapshot(texts, edges=NO_EDGES))
    )
    plan = _plan(changed, unit_plans.file_scan(keys))
    assert plan.refusals
    assert not FrozenList.of(plan.expected())


def test_a_scan_cannot_run_in_a_missing_part() -> None:
    keys = unit_plans.open_keys()
    plan = keys.plan(
        FrozenOrderedDict((CHECK_NAME, unit_plans.file_scan(keys))),
        part=Part(path=repo_path("gone")),
    )
    assert plan.refusals
    assert not FrozenList.of(plan.expected())


def test_a_rule_scan_blocked_by_an_unstated_invocation_is_one_fresh_unit() -> (
    None
):
    keys = unit_plans.profile_keys()
    profile = unit_plans.runner_profile()
    scan = unit_plans.file_scan(keys)
    missing = amend(
        scan,
        to(
            FileScan,
            check=amend(
                scan.check,
                to(Check, execution=profile, invocation=units.UNSTATED),
            ),
        ),
    )
    plan = keys.plan(
        FrozenOrderedDict((CHECK_NAME, missing)),
        part=CHECK_PART,
        enforced=(profile,),
    )
    assert not plan.refusals
    assert not FrozenList.of(plan.keys())
    [fresh] = unit_plans.decisions(keys, plan, verification.Execute())
    assert isinstance(fresh.result, verification.Execute)
    items_expected = FrozenList.of(plan.expected())
    assert len(items_expected) == 1


def test_a_mutation_cannot_use_an_ordinary_unit_as_test_coverage() -> None:
    keys = unit_plans.open_keys()
    iterator_units = iter(_units(keys))
    target = verification.Target(
        scope=verification.ScopeName("mutant"),
        unit=_mutant(keys),
        tests=FrozenOrderedSet(next(iterator_units)),
    )
    plan = keys.plan(
        FrozenOrderedDict((CHECK_NAME, FrozenList(target))),
        part=CHECK_PART,
    )
    assert plan.refusals
    assert not FrozenList.of(plan.expected())


def test_a_rule_scan_with_incomplete_source_coverage_reports_once() -> None:
    keys = unit_plans.open_keys()
    profile = unit_plans.runner_profile()
    requests = unit_plans.controlled_requests(keys, profile)
    plan = keys.plan(requests, part=CHECK_PART, enforced=(profile,))
    [item] = entry(plan.checks, CHECK_NAME)
    assert item.key is None
    [stamp] = plan.expected()
    edited = unit_plans.open_keys(("b.py", "modified"))
    after = edited.plan(requests, part=CHECK_PART, enforced=(profile,))
    assert not after.refusals
    assert stamp not in after.expected()
