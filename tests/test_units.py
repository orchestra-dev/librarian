from dataclasses import replace
from pathlib import Path
from typing import Final
lazy from collections.abc import Iterable, Mapping, Sequence

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core import units
from librarian.core.digests import Digest
from librarian.core.edges import Edge, EdgeKind, Site
from librarian.core.holds import Commit
from librarian.core.keys import KeySession, Part, Version
from librarian.core.lockfiles import Configs
from librarian.core.outcomes import Failed, Finding, Observed
from librarian.core.recordings import CaseRecording, Recording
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
from librarian.core.symbols import body_of, extract
from librarian.core.tree import NotADirectory, RepoPath, Untracked, file_tree
from librarian.core.units import (
    Check,
    Composed,
    InFile,
    InPart,
    Interface,
    Local,
    Mutant,
    Recorded,
    RuleCode,
    RuleFile,
    RuleTool,
    Tool,
    ToolName,
    Unit,
    Unsupported,
    Whole,
)
from librarian.shell.interfaces.library import Keys
from librarian.shell.manifests import read_config
from tests.fakes import FakeApplication, FakeNotes, FakeOpener, FakeOutcomes
from tests.support import (
    PROVENANCE,
    entry,
    module_ran,
    recorded_on,
    regular,
    repo_path,
    symbol,
    tracked_file,
)
lazy from librarian.core.reaches import UnitKey
lazy from librarian.core.units import Reach, Rule, Subject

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
BYTECODE_READ: Final = "__pycache__/c.cpython-315.pyc"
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
    (BYTECODE_READ, "bytecode"),
    (CODE, RULE.decode()),
    (TEST_HELPER, HELPER_TESTS),
    (TEST_OTHER, "def test_other():\n    assert other() == 2\n"),
    (LIB, LIB_TEXT),
    (MID, MID_TEXT),
    (APP, "def main(s: Shape) -> int:\n    return wrap(1)\n"),
))
VERSION: Final = Version("0.40.0")
LOCAL: Final = Local()
NO_RECORDINGS: Final = FrozenOrderedDict[RepoPath, Recording]()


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
        "app.py::main", "lib.py::Shape", kind=EdgeKind.TYPE, site=Site.SIGNATURE
    ),
)
NO_EDGES: Final = FrozenList[Edge]()


def _graph(texts: Mapping[str, str], *, edges: Sequence[Edge]) -> Graph:
    tree = file_tree(FrozenList(map(repo_path, texts)))
    found = FrozenList(
        each
        for path in (CODE, TEST_HELPER, TEST_OTHER, *INTERFACED)
        for each in extract(
            repo_path(path), source=entry(texts, path).encode()
        ).values()
    )
    return Graph.of(
        import_graph((), tree=tree),
        symbols=found,
        edges=(*EDGES, *edges),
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


def _session(
    texts: Mapping[str, str],
    *,
    edges: Sequence[Edge],
    syntax_errors: Iterable[str] = (),
) -> KeySession:
    return KeySession(
        tree=file_tree(FrozenList(map(repo_path, texts))),
        graph=_graph(texts, edges=edges),
        digests=FrozenOrderedDict(
            (repo_path(path), regular(text)) for path, text in texts.items()
        ),
        provenance=PROVENANCE,
        syntax_errors=FrozenOrderedSet(map(repo_path, syntax_errors)),
    )


def _keys(
    *edits: tuple[str, str],
    edges: Sequence[Edge] = NO_EDGES,
    recordings: Mapping[RepoPath, Recording] = NO_RECORDINGS,
    outcomes: FakeOutcomes | None = None,
    noted: Iterable[Recording] | None = None,
    syntax_errors: Iterable[str] = (),
) -> Keys:
    session = _session(
        FrozenOrderedDict((*TEXTS.items(), *edits)),
        edges=edges,
        syntax_errors=syntax_errors,
    )
    base = _session(TEXTS, edges=edges)
    stamped = FrozenOrderedDict(
        (path, recorded_on(each, session=base))
        for path, each in recordings.items()
    )
    stamped_noted = (
        FrozenList(recorded_on(each, session=base) for each in noted)
        if noted is not None
        else None
    )
    found = Keys.at(
        ROOT,
        open_application=FakeOpener(
            application=FakeApplication(
                session=session,
                recordings=stamped,
                notes=FakeNotes(
                    stamped_noted
                    if stamped_noted is not None
                    else stamped.values()
                ),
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
    keys: Keys, rule: Rule, *, version: Version = VERSION, reach: Reach = LOCAL
) -> Check:
    return Check(
        tool=Tool(name=ToolName("ast-grep"), version=version),
        rule=rule,
        config=FrozenList((_ruff(keys),)),
        reach=reach,
    )


def _file_rule(keys: Keys, path: str) -> RuleFile:
    return RuleFile(file=tracked_file(keys.tree, path))


def _in(keys: Keys, path: str) -> InFile:
    return InFile(file=tracked_file(keys.tree, path))


def _units(keys: Keys) -> FrozenList[Unit]:
    return FrozenList(
        Unit(
            check=_check(keys, _file_rule(keys, rule)), subject=_in(keys, path)
        )
        for rule in RULES
        for path in SUBJECTS
    )


def _keyed(keys: Keys) -> FrozenList[UnitKey]:
    return FrozenList(keys.unit_keys(_units(keys)).values())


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
    return entry(keys.unit_keys((unit,)), unit)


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
    keys.observe(key, observed=_failed())
    unrelated = _keys(("c.py", "z = 4\n"), outcomes=outcomes)
    assert _one(unrelated) == key
    assert unrelated.outcome(key) == _failed()
    edited = _keys(("a.py", "x = 2\n"), outcomes=outcomes)
    rekeyed = _one(edited)
    assert isinstance(rekeyed, str)
    assert rekeyed != key
    assert edited.outcome(rekeyed) is None


def test_units_of_one_rule_on_one_file_key_apart_from_the_others() -> None:
    keyed = _keyed(_keys())
    assert len(FrozenOrderedSet(keyed)) == len(keyed)


def test_editing_one_rule_file_changes_only_that_rules_unit_keys() -> None:
    keys = _keys()
    before = keys.unit_keys(_units(keys))
    after = _keys((LONG, "id: long\nseverity: error\n")).unit_keys(_units(keys))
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
    return entry(keys.unit_keys((unit,)), unit)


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


def _tooled(keys: Keys, rule: str) -> UnitKey:
    unit = Unit(
        check=_check(keys, RuleTool(id=rule)), subject=_in(keys, "a.py")
    )
    return entry(keys.unit_keys((unit,)), unit)


def test_rules_inside_one_tool_key_apart() -> None:
    keys = _keys()
    assert _tooled(keys, "E501") != _tooled(keys, "F401")


def test_a_tool_rule_unit_key_stays_when_rule_files_change() -> None:
    edited = _keys((LONG, "id: other\n"), (CODE, _code("return 9", "")))
    assert _tooled(edited, "E501") == _tooled(_keys(), "E501")


def _spanning(keys: Keys, subject: Subject) -> UnitKey:
    unit = Unit(check=_check(keys, _file_rule(keys, LONG)), subject=subject)
    return entry(keys.unit_keys((unit,)), unit)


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
    missing = Named(module="nowhere", qualname=symbol("a.py::f").qualname)
    under = key_path("tool.ruff")
    assert isinstance(under, KeyPath)
    check = replace(
        _check(keys, _file_rule(keys, LONG)),
        config=FrozenList((Settings(of=missing, under=under),)),
    )
    unit = Unit(check=check, subject=_in(keys, "a.py"))
    found = keys.unit_keys((unit,))
    assert entry(found, unit) == UnknownName(name=missing)


def _case(path: str, test: str, *ran: str, opened: str) -> CaseRecording:
    found = extract(repo_path(path), source=entry(TEXTS, path).encode())
    test_id = symbol(f"{path}::{test}")
    return CaseRecording(
        test=test_id,
        case=None,
        body=body_of(entry(found, test_id)),
        symbols=FrozenOrderedSet(symbol(f"checks.py::{each}") for each in ran),
        opened=FrozenOrderedSet((repo_path(opened),)),
        fingerprint=Digest(""),
    )


def _recording(test: str, *cases: CaseRecording) -> Recording:
    found = extract(repo_path(test), source=entry(TEXTS, test).encode())
    module = body_of(entry(found, symbol(f"{test}::<toplevel>")))
    return Recording(
        test=repo_path(test),
        content=Digest(entry(TEXTS, test)),
        commit=Commit("recorded"),
        module=module_ran(test, body=module),
        cases=FrozenList(cases),
    )


RECORDINGS: Final = FrozenOrderedDict((
    (
        repo_path(TEST_HELPER),
        _recording(
            TEST_HELPER,
            _case(TEST_HELPER, "test_helper", "helper", opened="c.py"),
            _case(TEST_HELPER, "test_plain", opened="d.py"),
        ),
    ),
    (
        repo_path(TEST_OTHER),
        _recording(
            TEST_OTHER, _case(TEST_OTHER, "test_other", "other", opened="b.py")
        ),
    ),
))


def _pytest(keys: Keys) -> Check:
    return replace(
        _check(keys, RuleTool(id="pytest")),
        tool=Tool(name=ToolName("pytest"), version=Version("9.0.0")),
        reach=Recorded(),
    )


def _mutant(
    keys: Keys, *, mutated: str = "helper", mutation: str = "x_helper__1"
) -> Unit:
    found = entry(keys.session.graph.by_id, symbol(f"checks.py::{mutated}"))
    return Unit(
        check=replace(
            _check(keys, RuleTool(id="mutmut")),
            tool=Tool(name=ToolName("mutmut"), version=Version("3.0.0")),
            reach=Composed(by=_pytest(keys)),
        ),
        subject=Mutant(symbol=found, mutation=mutation),
    )


def _mutated(
    *edits: tuple[str, str],
    recordings: Mapping[RepoPath, Recording] = RECORDINGS,
    noted: Iterable[Recording] | None = None,
) -> UnitKey:
    keys = _keys(
        *edits,
        recordings=recordings,
        noted=noted if noted is not None else RECORDINGS.values(),
    )
    unit = _mutant(keys)
    return entry(keys.unit_keys((unit,)), unit)


def test_a_mutant_keys_alike_over_unchanged_files() -> None:
    found = _mutated()
    assert isinstance(found, str)
    assert found == _mutated()


def test_a_mutant_key_follows_its_symbols_body() -> None:
    assert _mutated((CODE, _code("return 9", "return 2"))) != _mutated()


def test_a_mutant_key_follows_a_test_that_ran_its_symbol() -> None:
    assert _mutated(("c.py", "z = 4\n")) != _mutated()


def test_a_mutant_key_stays_when_a_test_that_never_ran_it_changes() -> None:
    edited = _mutated(
        ("b.py", "y = 3\n"),
        (TEST_OTHER, "def test_other():\n    assert other() == 3\n"),
        (CODE, _code("return 1", "return 9")),
    )
    assert edited == _mutated()


def test_a_clone_with_only_the_notes_keys_a_mutant_alike() -> None:
    assert _mutated(recordings=NO_RECORDINGS) == _mutated()


def test_a_local_recording_the_notes_lack_keys_as_a_fresh_clone() -> None:
    local = FrozenOrderedDict((
        (
            repo_path(TEST_HELPER),
            _recording(
                TEST_HELPER,
                _case(TEST_HELPER, "test_helper", "other", opened="b.py"),
            ),
        ),
    ))
    assert _mutated(recordings=local) == _mutated(recordings=NO_RECORDINGS)


def test_a_test_file_changed_since_its_recording_stops_covering() -> None:
    edited = HELPER_TESTS.replace("assert True", "assert not False")
    assert _mutated((TEST_HELPER, edited)) != _mutated()
    assert _mutated((TEST_HELPER, edited)) == _mutated(
        (TEST_HELPER, edited), recordings=NO_RECORDINGS
    )


def test_a_run_that_read_bytecode_stops_covering() -> None:
    read = FrozenOrderedDict((
        (
            repo_path(TEST_HELPER),
            _recording(
                TEST_HELPER,
                _case(
                    TEST_HELPER, "test_helper", "helper", opened=BYTECODE_READ
                ),
            ),
        ),
    ))
    assert _mutated(recordings=read, noted=read.values()) == _mutated(
        recordings=NO_RECORDINGS, noted=()
    )


def test_mutations_of_one_symbol_key_apart() -> None:
    keys = _keys(recordings=RECORDINGS)
    units = FrozenList((_mutant(keys), _mutant(keys, mutation="x_helper__2")))
    found = keys.unit_keys(units)
    assert len(FrozenOrderedSet(found.values())) == len(units)


def _composed_by(keys: Keys, by: Check) -> Unit:
    mutant = _mutant(keys)
    return replace(mutant, check=replace(mutant.check, reach=Composed(by=by)))


def test_a_mutant_whose_covering_test_is_unsupported_comes_back_so() -> None:
    keys = _keys(recordings=RECORDINGS)
    by = replace(_pytest(keys), reach=LOCAL)
    unit = _composed_by(keys, by)
    test = entry(
        keys.session.graph.by_id, symbol(f"{TEST_HELPER}::test_helper")
    )
    assert entry(keys.unit_keys((unit,)), unit) == Unsupported(
        reach=LOCAL, subject=units.TestCase(test=test, case=None)
    )


def test_a_mutant_whose_covering_test_names_no_symbol_keys_as_it() -> None:
    keys = _keys(recordings=RECORDINGS)
    missing = Named(module="nowhere", qualname=symbol("a.py::f").qualname)
    under = key_path("tool.ruff")
    assert isinstance(under, KeyPath)
    by = replace(
        _pytest(keys), config=FrozenList((Settings(of=missing, under=under),))
    )
    unit = _composed_by(keys, by)
    assert entry(keys.unit_keys((unit,)), unit) == UnknownName(name=missing)


def test_a_composed_unit_on_a_file_comes_back_unsupported() -> None:
    keys = _keys()
    check = replace(
        _check(keys, RuleTool(id="mutmut")), reach=Composed(by=_pytest(keys))
    )
    unit = Unit(check=check, subject=_in(keys, "a.py"))
    assert keys.unit_keys((unit,)) == FrozenOrderedDict((
        (unit, Unsupported(reach=check.reach, subject=unit.subject)),
    ))


def _interfaced(keys: Keys) -> FrozenOrderedDict[str, UnitKey]:
    check = _check(keys, _file_rule(keys, LONG), reach=Interface())
    wanted = FrozenOrderedDict(
        (path, Unit(check=check, subject=_in(keys, path)))
        for path in INTERFACED
    )
    keyed = keys.unit_keys(wanted.values())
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


def _changed(
    *edits: tuple[str, str], edges: Sequence[Edge] = NO_EDGES
) -> FrozenOrderedSet[str]:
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
    assert _changed((MID, edited), edges=(call,)) == FrozenOrderedSet((MID,))


def test_a_signature_edit_changes_the_interface_keys_of_its_importers() -> None:
    edited = LIB_TEXT.replace("x: int)", "x: int, y: int = 0)")
    assert _changed((LIB, edited)) == FrozenOrderedSet(INTERFACED)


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
    assert keys.unit_keys((unit,)) == FrozenOrderedDict((
        (unit, Unsupported(reach=Interface(), subject=subject)),
    ))
