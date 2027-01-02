from pathlib import Path
from typing import Final
lazy from collections.abc import Iterable

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.consumers import related
from std.record import amend, to
lazy from std.collections import OrderedMapping

from librarian.core import symbols, units
from librarian.core.agents import AgentName
from librarian.core.codebase import CoverageEvidence
from librarian.core.codemap import summary
from librarian.core.dependency_graph import DependencyKind
from librarian.core.digests import Digest
from librarian.core.edges import ALL_KINDS, Edge, EdgeKind
from librarian.core.explanations import UnchangedKey, UnitPair
from librarian.core.holds import (
    Agent,
    Aspect,
    Claim,
    Commit,
    Read,
    Stated,
    fingerprint,
)
from librarian.core.imports import FileImport
from librarian.core.keys import KEY_FORMAT, Key, Part, Snapshot, Version
from librarian.core.lockfiles import Configs
from librarian.core.mutants import Killed, MutantKeys
from librarian.core.outcomes import (
    Failed,
    Finding,
    NonDeterministic,
    Observed,
    Passed,
)
from librarian.core.recordings import Recording
from librarian.core.resync import IndexPolicy, Since, Synced, SyncedFilePath
from librarian.core.selection import (
    ByPath,
    Closure,
    Exactly,
    Graph,
    ImportedBy,
    Imports,
    Locked,
    OfRole,
    One,
    Settings,
    Under,
    Union,
    Uses,
    import_graph,
)
from librarian.core.settings import KeyPath, key_path
from librarian.core.symbols import extract
from librarian.core.tree import (
    Directory,
    Fault,
    InvalidPath,
    InvalidSegment,
    NotADirectory,
    RepoPath,
    Role,
    Untracked,
    file_tree,
    parse_path,
    parse_paths,
)
from librarian.core.units import (
    Change,
    Check,
    InFile,
    Local,
    Mutation,
    Recorded,
    RuleId,
    RuleTool,
    Tool,
    ToolName,
    Unit,
    Unsupported,
    Whole,
)
from librarian.shell.interfaces.library import (
    Keys,
    MapRun,
    dependencies,
    mutations,
    verification_map,
)
from tests.calls import call
from tests.fakes import UNTRACKED, FakeApplication, FakeOpener
from tests.support import (
    PINS,
    entry,
    function_named,
    module_ran,
    ran_case,
    regular,
    repo_path,
    symbol,
    toml_settings,
    tracked_file,
)
lazy from librarian.core.selection import Selection
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.tree import File

ROOT: Final = Path("/repo")
FILES: Final = (("a.py", "1a"), ("b.py", "2b"), ("tests/test_a.py", "3c"))


AGENT: Final = Agent(name=AgentName("lint"))


def _snapshot() -> Snapshot:
    paths = parse_paths(FrozenList(path for path, _ in FILES))
    assert not isinstance(paths, InvalidPath)
    tree = file_tree(paths)
    imports = import_graph(
        FrozenList((
            FileImport(owner=symbol("a.py::<toplevel>"), target="b.py"),
            FileImport(
                owner=symbol("tests/test_a.py::<toplevel>"), target="a.py"
            ),
        )),
        tree=tree,
    )
    digests = FrozenOrderedDict(
        (repo_path(path), regular(digest)) for path, digest in FILES
    )
    return Snapshot(
        tree=tree,
        graph=Graph.of(imports, symbols=FrozenList(), edges=FrozenList()),
        files=digests,
        pins=PINS,
    )


def _opened(application: FakeApplication) -> Keys:
    found = Keys.at(ROOT, open_application=FakeOpener(application=application))
    assert isinstance(found, Keys)
    return found


def test_the_library_projects_the_session_without_running_a_check() -> None:
    application = FakeApplication(snapshot=_snapshot())
    keys = _opened(application)
    calls = application.log.calls
    graph = dependencies(keys, ())
    assert application.log.calls == calls
    assert graph.context == keys.session.pins
    assert FrozenOrderedSet(
        (edge.consumer, edge.kind)
        for edge in graph.consumers(repo_path("b.py"))
    ) == FrozenOrderedSet((
        (symbol("a.py::<toplevel>"), DependencyKind.IMPORT),
    ))


def _keys() -> Keys:
    return _opened(FakeApplication(snapshot=_snapshot()))


def _exactly(keys: Keys, *texts: str) -> Union:
    return Union(
        parts=FrozenList(
            Exactly(file=tracked_file(keys.tree, text)) for text in texts
        )
    )


def _module(keys: Keys) -> Selection:
    seed = _exactly(keys, "a.py")
    return Union(
        parts=FrozenList((
            seed,
            Closure(
                step=Imports(of=seed, within=Under(directory=keys.tree.root))
            ),
        ))
    )


def _reaching(keys: Keys) -> Selection:
    module = _module(keys)
    tests = OfRole(
        of=Closure(
            step=ImportedBy(of=module, within=Under(directory=keys.tree.root))
        ),
        role=Role.TEST,
    )
    return Union(parts=FrozenList((module, tests)))


def _body(selection: Selection) -> FrozenList[Read]:
    return FrozenList((Read(selection=selection, aspect=Aspect.BODY),))


def _read_key(keys: Keys, reads: Iterable[Read]) -> Key:
    claim = Claim(
        holder=AGENT,
        writes=FrozenList(),
        reads=FrozenList(reads),
        intent=Stated(text="check"),
    )
    return fingerprint(claim, snapshot=keys.session)


def _key(keys: Keys, selection: Selection) -> Key:
    return _read_key(keys, _body(selection))


def test_keys_outside_a_repository_is_none() -> None:
    assert Keys.at(ROOT, open_application=FakeOpener(application=None)) is None


def test_keys_on_an_untracked_tree_are_refused() -> None:
    assert (
        Keys.at(
            ROOT, open_application=FakeOpener(application=FakeApplication())
        )
        == UNTRACKED
    )


def test_keys_name_the_key_format_they_were_made_under() -> None:
    assert _keys().key_format == KEY_FORMAT


def test_a_module_reads_what_it_imports() -> None:
    keys = _keys()
    assert _key(keys, _module(keys)) == _key(
        keys, _exactly(keys, "a.py", "b.py")
    )


def test_tests_that_reach_add_the_tests_importing_the_module() -> None:
    keys = _keys()
    assert _key(keys, _reaching(keys)) == _key(
        keys, Under(directory=keys.tree.root)
    )


def _under(
    keys: Keys,
    text: str,
) -> Under | InvalidPath | Untracked | NotADirectory:
    match parse_path(text):
        case RepoPath() as path:
            found = keys.tree.directory(path)
            return (
                Under(directory=found)
                if isinstance(found, Directory)
                else found
            )
        case invalid:
            return invalid


def test_a_caller_selects_a_directory_it_names_as_text() -> None:
    keys = _keys()
    under = _under(keys, "tests")
    assert isinstance(under, Under)
    assert _key(keys, under) == _key(keys, _exactly(keys, "tests/test_a.py"))


def test_a_bad_directory_name_comes_back_as_a_value() -> None:
    assert _under(_keys(), "tests/..") == InvalidPath(
        text="tests/..", segment=InvalidSegment(text="..", fault=Fault.PARENT)
    )


OPENING: Final = FrozenList((
    call("build_index", IndexPolicy.BUILD_IF_NEEDED),
    call("refresh"),
    call("synced"),
    call("keys", None),
))


def test_keys_at_builds_a_missing_index_then_refreshes_the_graph() -> None:
    application = FakeApplication(snapshot=_snapshot())
    opener = FakeOpener(application=application)
    _ = Keys.at(ROOT, open_application=opener)
    [opened] = opener.opened
    start, _ = opened.arguments
    assert start == ROOT
    assert application.log.calls == OPENING


def test_an_unspecified_environment_uses_the_same_default_as_an_omitted_one() -> (
    None
):
    opener = FakeOpener(application=None)
    _ = Keys.at(ROOT, open_application=opener)
    _ = Keys.at(ROOT, environment=None, open_application=opener)
    default, unspecified = opener.opened
    _, inherited = default.arguments
    assert inherited is not None
    assert unspecified == default


def test_keys_at_uses_an_explicit_empty_environment() -> None:
    opener = FakeOpener(application=None)
    _ = Keys.at(
        ROOT, environment=FrozenOrderedDict[str, str](), open_application=opener
    )
    [opened] = opener.opened
    assert opened.arguments == (ROOT, FrozenOrderedDict())


def test_many_keys_refresh_the_graph_once() -> None:
    application = FakeApplication(snapshot=_snapshot())
    keys = _opened(application)
    selection = _reaching(keys)
    for _ in range(3):
        _ = _key(keys, selection)
    assert application.log.calls == OPENING


def _synced(digest: str) -> Synced:
    return Synced(
        index=None,
        parser=Digest("parser"),
        files=FrozenOrderedDict((
            (SyncedFilePath("a.py"), Digest(digest)),
            (SyncedFilePath("b.py"), Digest("2b")),
        )),
    )


def test_refreshed_resyncs_the_files_changed_since_the_session_opened() -> None:
    application = FakeApplication(snapshot=_snapshot(), stored=_synced("1a"))
    keys = _opened(application)
    edited = amend(application, to(FakeApplication, stored=_synced("9z")))
    refreshed = Keys(
        session=keys.session, synced=keys.synced, application=edited
    ).refreshed()
    assert application.log.calls == FrozenList((
        *OPENING,
        call("build_index", IndexPolicy.BUILD_IF_NEEDED),
        call("refresh"),
        call("synced"),
        call(
            "keys",
            Since(
                session=keys.session,
                changed=FrozenOrderedSet((repo_path("a.py"),)),
            ),
        ),
    ))
    assert isinstance(refreshed, Keys)
    assert refreshed.session == keys.session
    assert refreshed.application is edited
    assert refreshed.synced == _synced("9z")


def test_refreshed_reopens_when_the_graph_holds_other_files() -> None:
    application = FakeApplication(snapshot=_snapshot(), stored=_synced("1a"))
    keys = _opened(application)
    grown = amend(
        keys.synced,
        to(
            Synced,
            files=FrozenOrderedDict((
                *_synced("1a").files.items(),
                (SyncedFilePath("c.py"), Digest("3c")),
            )),
        ),
    )
    _ = Keys(
        session=keys.session,
        synced=keys.synced,
        application=amend(application, to(FakeApplication, stored=grown)),
    ).refreshed()
    assert application.log.calls == FrozenList((*OPENING, *OPENING))


SOURCE: Final = b"import b\n\n\ndef f():\n    return b\n"


def _defined() -> Snapshot:
    snapshot = _snapshot()
    found = FrozenList(extract(repo_path("a.py"), source=SOURCE).values())
    graph = amend(
        snapshot.graph,
        to(
            Graph,
            defines=((repo_path("a.py"), symbol) for symbol in found)
            ^ related(),
        ),
    )
    return amend(snapshot, to(Snapshot, graph=graph))


def _subjects(snapshot: Snapshot, file: File) -> FrozenList[Symbol]:
    found = snapshot.symbols_in(file)
    assert not isinstance(found, Untracked)
    return found


def test_the_symbols_in_a_file_include_its_module_body() -> None:
    snapshot = _defined()
    assert FrozenList(
        str(found.id)
        for found in _subjects(snapshot, tracked_file(snapshot.tree, "a.py"))
    ) == FrozenList(("a.py::f", "a.py::<toplevel>"))


def test_a_file_without_symbols_is_one_whole_file_subject() -> None:
    snapshot = _defined()
    assert snapshot.symbols_in(
        tracked_file(snapshot.tree, "b.py")
    ) == FrozenList((
        symbols.File(path=repo_path("b.py"), content=Digest("2b")),
    ))


def test_the_owner_of_a_line_is_the_innermost_subject_holding_it() -> None:
    snapshot = _defined()
    file = tracked_file(snapshot.tree, "a.py")
    subjects = FrozenOrderedDict(
        (found.id, found) for found in _subjects(snapshot, file)
    )
    assert snapshot.owner(file, line=5) == entry(subjects, symbol("a.py::f"))
    assert snapshot.owner(file, line=1) == entry(
        subjects, symbol("a.py::<toplevel>")
    )


def test_a_file_the_session_has_no_content_for_is_untracked() -> None:
    snapshot = _defined()
    file = tracked_file(snapshot.tree, "b.py")
    gone = amend(snapshot, to(Snapshot, files=FrozenOrderedDict()))
    assert gone.symbols_in(file) == Untracked(path=file.path)
    assert gone.owner(file, line=1) == Untracked(path=file.path)


def _configured(ignored: str) -> Keys:
    texts = FrozenOrderedDict((
        (
            "pyproject.toml",
            f'[tool.ruff.lint.per-file-ignores]\n"a.py" = ["{ignored}"]\n',
        ),
        ("uv.lock", '[[package]]\nname = "b"\nversion = "1"\n'),
    ))
    items = FrozenList(map(repo_path, (*texts, "a.py", "b.py")))
    tree = file_tree(items)
    snapshot = _defined()
    imports = import_graph(FrozenList(), tree=tree)
    configs = Configs.of(
        FrozenOrderedDict(
            (
                repo_path(path),
                toml_settings(text),
            )
            for path, text in texts.items()
        )
    )
    graph = Graph.of(
        imports,
        symbols=FrozenList(snapshot.graph.symbols),
        edges=FrozenList(),
        configs=configs,
    )
    digests = FrozenOrderedDict((
        *snapshot.files.items(),
        *((repo_path(path), regular(text)) for path, text in texts.items()),
    ))
    return _opened(
        FakeApplication(
            snapshot=Snapshot(tree=tree, graph=graph, files=digests, pins=PINS)
        )
    )


def _claim_reads(keys: Keys) -> FrozenOrderedDict[str, Read]:
    file = tracked_file(keys.tree, "a.py")
    subject = keys.owner(file, line=5)
    assert not isinstance(subject, Untracked)
    own = One(symbol=subject)
    ruff_path = key_path("tool.ruff")
    ignores_path = key_path("tool.ruff.lint.per-file-ignores")
    assert isinstance(ruff_path, KeyPath)
    assert isinstance(ignores_path, KeyPath)
    pyproject = Exactly(file=tracked_file(keys.tree, "pyproject.toml"))
    ruff = Settings(of=pyproject, under=ruff_path)
    ignores = Settings(of=pyproject, under=ignores_path)
    return FrozenOrderedDict((
        ("body", Read(selection=own, aspect=Aspect.BODY)),
        (
            "signatures",
            Read(
                selection=Uses(
                    kinds=ALL_KINDS, of=own, within=keys.codebase.all_symbols
                ),
                aspect=Aspect.SIGNATURE,
            ),
        ),
        ("settings", Read(selection=ruff, aspect=Aspect.BODY)),
        (
            "by path",
            Read(
                selection=ByPath(of=ignores, files=Exactly(file=file)),
                aspect=Aspect.BODY,
            ),
        ),
        ("locked", Read(selection=Locked(of=own), aspect=Aspect.BODY)),
    ))


def _claim_keys(keys: Keys) -> OrderedMapping[str, Key]:
    return FrozenOrderedDict(
        (name, _read_key(keys, (read,)))
        for name, read in _claim_reads(keys).items()
    )


def test_every_check_claim_is_built_and_keyed_from_the_library() -> None:
    before = _claim_keys(_configured("F401"))
    after = _claim_keys(_configured("E501"))
    assert FrozenOrderedSet(
        name for name, was in before.items() if after.get(name) != was
    ) == FrozenOrderedSet(("settings", "by path"))


def test_outcomes_include_every_requested_key() -> None:
    keys = _keys()
    passed = Observed(outcome=Passed(), commit=Commit("c1"))
    first, second, missing = Key("5e" * 32), Key("6f" * 32), Key("ca" * 32)
    keys.observe_all(FrozenOrderedDict(((first, passed), (second, passed))))
    assert keys.outcomes((second, missing, first)) == FrozenOrderedDict((
        (second, passed),
        (missing, None),
        (first, passed),
    ))


def _lint(keys: Keys) -> Unit:
    return Unit(
        check=Check(
            tool=Tool(name=ToolName("ruff"), version=Version("1")),
            rule=RuleTool(id=RuleId("ruff")),
            config=FrozenList(),
            reach=Local(),
        ),
        subject=InFile(file=tracked_file(keys.tree, "a.py")),
    )


def test_an_explanation_recovers_the_original_observation_after_a_revert() -> (
    None
):
    snapshot = _snapshot()
    application = FakeApplication(snapshot=snapshot)
    before = _opened(application)
    path = repo_path("a.py")
    edited = amend(
        snapshot,
        to(
            Snapshot,
            files=snapshot.files | FrozenOrderedDict(((path, regular("ac")),)),
        ),
    )
    after = _opened(amend(application, to(FakeApplication, snapshot=edited)))
    unit = _lint(before)
    key = entry(before.analysis.static_unit_keys((unit,)), unit)
    assert isinstance(key, str)
    noted = Observed(outcome=Passed(), commit=Commit("original"))
    before.observe_all(FrozenOrderedDict(((key, noted),)))

    [restored] = after.analysis.compare(before, units=(unit,))
    assert restored.before is not None
    assert restored.after is not None
    assert restored.before.outcome is None
    assert restored.after.outcome == noted
    assert restored.after.key == key
    assert application.log.calls == FrozenList((*OPENING, *OPENING))


def test_observations_are_independent_of_the_key_comparison() -> None:
    keys = _keys()
    unit = _lint(keys)
    key = entry(keys.analysis.static_unit_keys((unit,)), unit)
    assert isinstance(key, str)
    failed = Failed(
        first=Finding(
            path=repo_path("a.py"), span=None, rule="lint", message="finding"
        ),
        rest=FrozenList(),
    )
    original = Observed(outcome=failed, commit=Commit("failed"))
    keys.observe_all(FrozenOrderedDict(((key, original),)))
    assert entry(keys.analysis.explain((unit,)), unit).outcome == original

    passed = Observed(outcome=Passed(), commit=Commit("passed"))
    keys.observe_all(FrozenOrderedDict(((key, passed),)))
    [same] = keys.analysis.compare(keys, units=(unit,))
    assert same.key_change == UnchangedKey()
    assert same.after is not None
    assert same.after.outcome == NonDeterministic(
        observed=FrozenList((original, passed))
    )


def test_a_refused_key_has_a_reason_and_no_observation() -> None:
    keys = _keys()
    unit = _lint(keys)
    refused = amend(
        unit, to(Unit, check=amend(unit.check, to(Check, reach=Recorded())))
    )
    explained = entry(keys.analysis.explain((refused,)), refused)
    assert explained.key == Unsupported(reach=Recorded(), subject=unit.subject)
    assert explained.outcome is None
    assert explained.support is None


def test_a_kill_observed_through_keys_is_kept_by_its_mutant() -> None:
    keys = _keys()
    killer = Unit(
        check=Check(
            tool=Tool(name=ToolName("pytest"), version=Version("9")),
            rule=RuleTool(id=RuleId("pytest")),
            config=FrozenList(),
            reach=Recorded(),
        ),
        subject=Whole(),
    )
    mutant = MutantKeys(
        full=Key("5e" * 32),
        kills=FrozenOrderedDict(((killer, Key("6f" * 32)),)),
        tests=FrozenOrderedDict(((killer, Key("7a" * 32)),)),
    )
    kept = FrozenOrderedDict(((killer, mutant),))
    assert keys.kept(kept) == FrozenOrderedDict(((killer, None),))
    keys.observe_fates(
        FrozenOrderedDict(((mutant, Killed(by=killer)),)), commit=Commit("c1")
    )
    assert keys.kept(kept) == FrozenOrderedDict(((killer, Killed(by=killer)),))


DOUBLED: Final = Change(replaced="value * 2", replacement="value / 2")


def test_adding_a_mutation_leaves_the_other_mutations_named_alike() -> None:
    changes = (DOUBLED, Change(replaced="2", replacement="3"), DOUBLED)
    added = Change(replaced="json", replacement="None")
    assert mutations((added, *changes))[1:] == mutations(changes)


def test_a_repeated_change_is_named_by_its_occurrence() -> None:
    assert mutations((DOUBLED, DOUBLED)) == (
        Mutation(change=DOUBLED, occurrence=0),
        Mutation(change=DOUBLED, occurrence=1),
    )


def test_map_keeps_a_matching_pass_ineligible_without_runner_confirmation() -> (
    None
):
    keys = _keys()
    unit = _lint(keys)
    key = entry(keys.analysis.static_unit_keys((unit,)), unit)
    assert isinstance(key, str)
    recorded = Observed(outcome=Passed(), commit=Commit("baseline"))
    keys.observe_all(FrozenOrderedDict(((key, recorded),)))

    found = verification_map(
        keys,
        keys,
        run=MapRun(
            base="baseline",
            units=FrozenList((unit,)),
            reusable=FrozenOrderedDict(((key, recorded),)),
        ),
    )

    [check] = found.checks
    assert check.reason == "Run check · the check has no execution profile"
    assert check.origin == "baseline"
    assert check.previous_result == "Previous pass recorded at baseline"
    assert check.key == check.previous_key == key
    report = summary(found)
    assert check.previous_result in report
    assert check.reason in report
    assert key[:12] in report


def test_review_retains_the_result_and_inputs_of_a_removed_check() -> None:
    keys = _keys()
    unit = _lint(keys)
    key = entry(keys.analysis.static_unit_keys((unit,)), unit)
    assert isinstance(key, str)
    recorded = Observed(outcome=Passed(), commit=Commit("baseline"))
    keys.observe_all(FrozenOrderedDict(((key, recorded),)))
    run = MapRun(
        base="baseline",
        units=FrozenList((UnitPair(before=unit, after=None),)),
        reusable=FrozenOrderedDict(((key, recorded),)),
    )
    found = verification_map(keys, keys, run=run)
    [check] = found.checks
    assert check.reason.startswith("Check removed")
    assert check.previous_result == "Previous pass recorded at baseline"
    assert check.previous_key == key
    assert not check.key
    assert not check.origin
    assert any(
        edge.input == "a.py"
        and edge.consumer == check.id
        and edge.kind == "previous_read"
        for edge in found.relationships
    )
    assert found.verification == ("The runner supplied no current checks.",)


def test_review_connects_a_lost_input_to_the_paired_check() -> None:
    keys = _keys()
    before = _lint(keys)
    after = amend(
        before, to(Unit, subject=InFile(file=tracked_file(keys.tree, "b.py")))
    )
    run = MapRun(
        base="original",
        units=FrozenList((UnitPair(before=before, after=after),)),
    )
    found = verification_map(keys, keys, run=run)
    [check] = found.checks
    assert FrozenOrderedSet(
        (edge.input, edge.kind)
        for edge in found.relationships
        if edge.consumer == check.id
    ) == FrozenOrderedSet((("b.py", "read"), ("a.py", "previous_read")))


def test_review_distinguishes_a_new_tool_version_from_a_source_change() -> None:
    keys = _keys()
    unit = _lint(keys)
    changed = amend(unit.check.tool, to(Tool, version=Version("2")))
    after = amend(
        unit, to(Unit, check=amend(unit.check, to(Check, tool=changed)))
    )
    found = verification_map(
        keys,
        keys,
        run=MapRun(
            base="original",
            units=FrozenList((UnitPair(before=unit, after=after),)),
        ),
    )
    [check] = found.checks
    assert check.key != check.previous_key
    assert check.changed_inputs == ("Check tool ruff@1 → ruff@2",)
    assert not any(
        edge.kind.startswith("previous_") for edge in found.relationships
    )
    assert not found.changed_files
    assert "Check tool ruff@1 → ruff@2" in summary(found)


def test_review_reports_a_missing_index_even_without_a_runner_profile() -> None:
    keys = _keys()
    found = verification_map(
        keys,
        keys,
        run=MapRun(base="original", units=FrozenList((_lint(keys),))),
    )
    missing = "no index is built for this checkout"
    assert any(missing in reason for reason in found.limitations)
    assert missing in summary(found)


def test_codebase_queries_share_the_pinned_files_and_transitive_imports() -> (
    None
):
    keys = _keys()
    code = keys.codebase
    tests = Part(path=repo_path("tests"))
    [test] = code.files_in(tests)
    assert test.path == repo_path("tests/test_a.py")
    assert FrozenList(code.tests_in(test)) == (
        units.NamedTest(file=test, name=""),
    )
    assert FrozenOrderedSet(
        str(each.path) for each in code.dependencies_of(test)
    ) == FrozenOrderedSet(("a.py", "b.py"))
    assert entry(
        code.consumers((test,)), repo_path("b.py")
    ) == FrozenOrderedSet((test,))
    assert code.symbol("a", qualname="bad..name") is None
    defined = _opened(FakeApplication(snapshot=_defined())).codebase
    found = defined.symbol("a", qualname="f")
    assert found is not None
    assert found.id == symbol("a.py::f")
    assert not code.changed(defined)
    assert code.body_digest(test) == defined.body_digest(test)


def _tested_snapshot() -> Snapshot:
    snapshot = _snapshot()
    target = function_named("b.py::cost")
    test = repo_path("tests/test_a.py")
    definitions = extract(
        test, source=b"def test_a(): pass\ndef test_b(): pass\n"
    )
    graph = Graph.of(
        snapshot.graph.files,
        symbols=FrozenList((target, *definitions.values())),
        edges=FrozenList(
            Edge(
                src=symbol(f"{test}::{name}"),
                dst=target.id,
                kind=kind,
                path=test,
            )
            for name, kind in (
                ("test_a", EdgeKind.CALL),
                ("test_b", EdgeKind.REF),
            )
        ),
    )
    return amend(snapshot, to(Snapshot, graph=graph))


def _recorded_tests(snapshot: Snapshot) -> FakeApplication:
    test = "tests/test_a.py"
    path = repo_path(test)
    target = entry(snapshot.graph.by_id, symbol("b.py::cost"))
    recording = Recording(
        test=path,
        content=Digest("3c"),
        commit=Commit("first"),
        module=module_ran(test),
        cases=ran_case(f"{test}::test_b", ran=(target.id,)),
    )
    return FakeApplication(
        snapshot=snapshot, recordings=FrozenOrderedDict(((path, recording),))
    )


def test_coverage_distinguishes_calls_from_a_current_case_recording() -> None:
    snapshot = _tested_snapshot()
    app = _recorded_tests(snapshot)
    keys = _opened(app)
    test = "tests/test_a.py"
    path = repo_path(test)
    target = entry(snapshot.graph.by_id, symbol("b.py::cost"))
    part = Part(path=repo_path("tests"))
    tests = keys.codebase.tests_in(tracked_file(keys.tree, test))
    coverage = keys.analysis.test_coverage((target, target), part=part)
    hits = entry(coverage, target)
    assert FrozenList(hit.subject for hit in hits) == FrozenList(tests)
    assert FrozenList(hit.evidence for hit in hits) == (
        FrozenOrderedSet((CoverageEvidence.DIRECT_CALL,)),
        FrozenOrderedSet((CoverageEvidence.RECORDED,)),
    )
    assert app.log.calls.count(call("recording", path)) == 1
    outside = keys.analysis.test_coverage(
        (target,), part=Part(path=repo_path("other"))
    )
    assert not entry(outside, target)


def test_an_edit_to_the_test_file_invalidates_its_recording() -> None:
    snapshot = _tested_snapshot()
    app = _recorded_tests(snapshot)
    keys = _opened(app)
    path = repo_path("tests/test_a.py")
    target = entry(snapshot.graph.by_id, symbol("b.py::cost"))
    part = Part(path=repo_path("tests"))
    edited = amend(
        snapshot,
        to(
            Snapshot,
            files=snapshot.files
            | FrozenOrderedDict(((path, regular("changed")),)),
        ),
    )
    fresh = _opened(amend(app, to(FakeApplication, snapshot=edited)))
    assert keys.codebase.changed(fresh.codebase, paths=(path,))
    assert not keys.codebase.changed(fresh.codebase, paths=(target.id.path,))
    after = fresh.analysis.test_coverage((target,), part=part)
    hits = entry(after, target)
    assert not any(CoverageEvidence.RECORDED in hit.evidence for hit in hits)
