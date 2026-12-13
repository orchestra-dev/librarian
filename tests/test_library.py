from dataclasses import replace
from pathlib import Path
from time import perf_counter
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core import symbols
from librarian.core.digests import Digest
from librarian.core.holds import Aspect, CheckRun, Claimed, Commit, Read
from librarian.core.keys import (
    KEY_FORMAT,
    CheckName,
    InputName,
    Key,
    KeySession,
    Part,
    Scope,
    Tool,
    Version,
)
from librarian.core.lockfiles import Configs
from librarian.core.outcomes import Observed, Passed
from librarian.core.recordings import Coverages, Covered, Recording, Uncovered
from librarian.core.resync import Since, Synced
from librarian.core.selection import (
    ByPath,
    Closure,
    Exactly,
    FileImport,
    Graph,
    ImportedBy,
    Imports,
    Locked,
    Named,
    OfRole,
    One,
    Settings,
    Under,
    Union,
    Uses,
    import_graph,
)
from librarian.core.settings import KeyPath, config_settings, key_path
from librarian.core.symbols import TOPLEVEL, extract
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
from librarian.shell.interfaces.library import Keys
from librarian.shell.manifests import read_config
from tests.fakes import UNTRACKED, FakeApplication, FakeOpener, call
from tests.support import (
    PROVENANCE,
    entry,
    module_ran,
    ran_case,
    regular,
    repo_path,
    symbol,
    tracked_file,
)
lazy from librarian.core.selection import Selection, UnknownName
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.tree import File

ROOT: Final = Path("/repo")
CHECK: Final = CheckName("lint")
FILES: Final = (("a.py", "1a"), ("b.py", "2b"), ("tests/test_a.py", "3c"))


SCOPE: Final = Scope(path=repo_path("src"), part=None)
PINS: Final = FrozenOrderedDict[Tool, Version]((
    (Tool("ruff"), Version("0.17.6")),
))
RUN: Final = CheckRun(check=CHECK, scope=SCOPE, pins=PINS)


def _session() -> KeySession:
    paths = parse_paths(FrozenList(path for path, _ in FILES))
    assert not isinstance(paths, InvalidPath)
    tree = file_tree(paths)
    imports = import_graph(
        FrozenList((
            FileImport(path="a.py", target="b.py"),
            FileImport(path="tests/test_a.py", target="a.py"),
        )),
        tree=tree,
    )
    digests = FrozenOrderedDict(
        (repo_path(path), regular(digest)) for path, digest in FILES
    )
    return KeySession(
        tree=tree,
        graph=Graph.of(imports, symbols=(), edges=()),
        digests=digests,
        provenance=PROVENANCE,
    )


def _opened(application: FakeApplication) -> Keys:
    found = Keys.at(ROOT, open_application=FakeOpener(application=application))
    assert isinstance(found, Keys)
    return found


def _keys() -> Keys:
    return _opened(FakeApplication(session=_session()))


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


def _key(keys: Keys, selection: Selection) -> Key | UnknownName:
    return keys.key(RUN, reads=_body(selection))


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
    keys: Keys, text: str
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
    call("build_index"),
    call("refresh"),
    call("synced"),
    call("keys", None),
))


def test_keys_at_builds_a_missing_index_then_refreshes_the_graph() -> None:
    application = FakeApplication(session=_session())
    opener = FakeOpener(application=application)
    _ = Keys.at(ROOT, open_application=opener)
    (opened,) = opener.opened
    start, _ = opened.arguments
    assert start == ROOT
    assert application.log.calls == OPENING


def test_many_keys_refresh_the_graph_once() -> None:
    application = FakeApplication(session=_session())
    keys = _opened(application)
    selection = _reaching(keys)
    for _ in range(3):
        _ = _key(keys, selection)
    assert application.log.calls == OPENING


def _synced(digest: str) -> Synced:
    return Synced(
        index=None, files=FrozenOrderedDict((("a.py", digest), ("b.py", "2b")))
    )


def test_refreshed_resyncs_the_files_changed_since_the_session_opened() -> None:
    application = FakeApplication(session=_session(), stored=_synced("1a"))
    keys = _opened(application)
    edited = replace(application, stored=_synced("9z"))
    refreshed = replace(keys, librarian=edited).refreshed()
    assert application.log.calls == FrozenList((
        *OPENING,
        call("build_index"),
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
    assert refreshed == replace(keys, librarian=edited, synced=_synced("9z"))


def _digested(keys: Keys, digest: Digest) -> Key | UnknownName:
    inputs = FrozenOrderedDict(((InputName("schema"), digest),))
    run = CheckRun(check=CHECK, scope=SCOPE, pins=PINS, inputs=inputs)
    return keys.key(run, reads=_body(_exactly(keys, "a.py")))


def test_an_input_digest_changes_the_key() -> None:
    keys = _keys()
    first = _digested(keys, Digest("1a2b"))
    assert _digested(keys, Digest("1a2b")) == first
    assert _digested(keys, Digest("3c4d")) != first


def test_a_scope_in_a_part_keys_apart_from_one_without() -> None:
    keys = _keys()
    reads = _body(_exactly(keys, "a.py"))
    path = repo_path("tests")
    alone = CheckRun(check=CHECK, scope=Scope(path=path, part=None), pins=PINS)
    within = CheckRun(
        check=CHECK, scope=Scope(path=path, part=Part(path=path)), pins=PINS
    )
    assert keys.key(alone, reads=reads) != keys.key(within, reads=reads)


def test_refreshed_reopens_when_the_graph_holds_other_files() -> None:
    application = FakeApplication(session=_session(), stored=_synced("1a"))
    keys = _opened(application)
    grown = Synced(
        index=None,
        files=FrozenOrderedDict((*_synced("1a").files.items(), ("c.py", "3c"))),
    )
    _ = replace(keys, librarian=replace(application, stored=grown)).refreshed()
    assert application.log.calls == FrozenList((*OPENING, *OPENING))


SOURCE: Final = b"import b\n\n\ndef f():\n    return b\n"


def _defined() -> KeySession:
    session = _session()
    found = FrozenList(extract(repo_path("a.py"), source=SOURCE).values())
    graph = replace(
        session.graph,
        defines=FrozenOrderedDict((
            (repo_path("a.py"), FrozenOrderedSet(found)),
        )),
    )
    return replace(session, graph=graph)


def _subjects(session: KeySession, file: File) -> FrozenList[Symbol]:
    found = session.symbols_in(file)
    assert not isinstance(found, Untracked)
    return found


def test_the_symbols_in_a_file_include_its_module_body() -> None:
    session = _defined()
    assert FrozenList(
        str(found.id)
        for found in _subjects(session, tracked_file(session.tree, "a.py"))
    ) == FrozenList(("a.py::f", "a.py::<toplevel>"))


def test_a_file_without_symbols_is_one_whole_file_subject() -> None:
    session = _defined()
    assert session.symbols_in(tracked_file(session.tree, "b.py")) == FrozenList((
        symbols.File(path=repo_path("b.py"), content=Digest("2b")),
    ))


def test_the_owner_of_a_line_is_the_innermost_subject_holding_it() -> None:
    session = _defined()
    file = tracked_file(session.tree, "a.py")
    subjects = FrozenOrderedDict(
        (found.id, found) for found in _subjects(session, file)
    )
    assert session.owner(file, line=5) == entry(subjects, symbol("a.py::f"))
    assert session.owner(file, line=1) == entry(
        subjects, symbol("a.py::<toplevel>")
    )


def test_a_file_the_session_has_no_content_for_is_untracked() -> None:
    session = _defined()
    file = tracked_file(session.tree, "b.py")
    gone = replace(session, digests=FrozenOrderedDict())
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
    tree = file_tree(FrozenList(map(repo_path, (*texts, "a.py", "b.py"))))
    session = _defined()
    graph = Graph.of(
        import_graph((), tree=tree),
        symbols=FrozenList(session.graph.symbols),
        edges=(),
        configs=Configs.of(
            FrozenOrderedDict(
                (
                    repo_path(path),
                    config_settings(
                        read_config(repo_path(path), text=text),
                        content=Digest(text),
                    ),
                )
                for path, text in texts.items()
            )
        ),
    )
    digests = FrozenOrderedDict((
        *session.digests.items(),
        *((repo_path(path), regular(text)) for path, text in texts.items()),
    ))
    return _opened(
        FakeApplication(
            session=KeySession(
                tree=tree, graph=graph, digests=digests, provenance=PROVENANCE
            )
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
                selection=Uses(of=own, within=keys.all_symbols),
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


def _claim_keys(keys: Keys) -> FrozenOrderedDict[str, Key | UnknownName]:
    return FrozenOrderedDict(
        (name, keys.key(RUN, reads=(read,)))
        for name, read in _claim_reads(keys).items()
    )


def test_keys_of_many_claims_are_the_keys_of_each() -> None:
    keys = _configured("F401")
    reads = FrozenList(_claim_reads(keys).values())
    claims = FrozenList((
        *(Claimed(run=RUN, reads=FrozenList((read,))) for read in reads),
        Claimed(run=RUN, reads=reads),
    ))
    assert keys.keys(claims) == FrozenOrderedDict(
        (claimed, keys.key(claimed.run, reads=claimed.reads))
        for claimed in claims
    )


def test_every_check_claim_is_built_and_keyed_from_the_library() -> None:
    before = _claim_keys(_configured("F401"))
    after = _claim_keys(_configured("E501"))
    assert FrozenOrderedSet(
        name for name, was in before.items() if after.get(name) != was
    ) == FrozenOrderedSet(("settings", "by path"))


def test_a_symbol_is_covered_by_the_recorded_tests_that_ran_it() -> None:
    session = _defined()
    test = tracked_file(session.tree, "tests/test_a.py")
    ran = Recording(
        test=test.path,
        content=Digest("3c"),
        commit=Commit("recorded"),
        module=module_ran(str(test.path)),
        cases=ran_case("tests/test_a.py::test_f", ran=(symbol("a.py::f"),)),
    )
    keys = _opened(
        FakeApplication(
            session=session, recordings=FrozenOrderedDict(((test.path, ran),))
        )
    )
    subjects = FrozenOrderedDict(
        (found.id, found)
        for found in _subjects(session, tracked_file(session.tree, "a.py"))
    )
    function = entry(subjects, symbol("a.py::f"))
    module = entry(subjects, symbol("a.py::<toplevel>"))
    found = keys.coverages((function, module))
    assert found == Coverages(
        recordings=FrozenOrderedDict(((test, ran),)),
        symbols=FrozenList((
            Covered(symbol=function, tests=FrozenOrderedSet((test,))),
            Uncovered(symbol=module),
        )),
    )
    covered = keys.covered_keys(RUN, coverages=found)
    alone = keys.covered_keys(RUN, coverages=keys.coverages((module,)))
    assert FrozenList(covered) == FrozenList((function, module))
    assert entry(covered, module) == entry(alone, module)


def test_a_claim_naming_no_symbol_keys_as_the_unknown_name() -> None:
    keys = _keys()
    missing = Named(module="nowhere", qualname=TOPLEVEL)
    known = Claimed(run=RUN, reads=_body(_exactly(keys, "a.py")))
    unknown = Claimed(run=RUN, reads=_body(missing))
    found = keys.keys((known, unknown))
    assert found.get(unknown) == UnknownName(name=missing)
    assert found.get(known) == keys.key(RUN, reads=known.reads)


def test_an_outcome_observed_through_keys_reads_back_by_its_key() -> None:
    keys = _keys()
    unit = Key("5e" * 32)
    observed = Observed(outcome=Passed(), commit=Commit("c1"))
    assert keys.outcome(unit) is None
    keys.observe(unit, observed=observed)
    assert keys.outcome(unit) == observed


def test_outcomes_observed_together_read_back_by_their_keys() -> None:
    keys = _keys()
    passed = Observed(outcome=Passed(), commit=Commit("c1"))
    first, second = Key("5e" * 32), Key("6f" * 32)
    keys.observe_all(FrozenOrderedDict(((first, passed), (second, passed))))
    assert keys.outcomes((first, second)) == FrozenOrderedDict((
        (first, passed),
        (second, passed),
    ))


def test_outcomes_of_many_keys_match_each_key_read_alone() -> None:
    keys = _keys()
    seen, unseen = Key("5e" * 32), Key("6f" * 32)
    keys.observe(seen, observed=Observed(outcome=Passed(), commit=Commit("c")))
    found = keys.outcomes((seen, unseen))
    assert found == FrozenOrderedDict(
        (each, keys.outcome(each)) for each in (seen, unseen)
    )
    assert found.get(unseen) is None


MANY: Final = 2_000
CLAIMS: Final = 10_000
SECONDS: Final = 10.0


def _wide() -> KeySession:
    texts = FrozenList((
        *(path for path, _ in FILES),
        *(f"src/pkg/m{index}.py" for index in range(MANY)),
    ))
    paths = parse_paths(texts)
    assert not isinstance(paths, InvalidPath)
    found = FrozenList(extract(repo_path("a.py"), source=SOURCE).values())
    return KeySession(
        tree=file_tree(paths),
        graph=replace(
            Graph.of(
                import_graph(FrozenList(), tree=file_tree(paths)),
                symbols=(),
                edges=(),
            ),
            defines=FrozenOrderedDict((
                (repo_path("a.py"), FrozenOrderedSet(found)),
            )),
        ),
        digests=FrozenOrderedDict(
            (repo_path(text), regular(f"{index:x}"))
            for index, text in enumerate(texts)
        ),
        provenance=PROVENANCE,
    )


def test_many_claims_naming_one_function_key_in_seconds() -> None:
    keys = _opened(FakeApplication(session=_wide()))
    named = Named(module="a", qualname=symbol("a.py::f").qualname)
    files = FrozenList(
        tracked_file(keys.tree, f"src/pkg/m{index % MANY}.py")
        for index in range(CLAIMS)
    )
    claims = FrozenList(
        Claimed(
            run=replace(RUN, scope=Scope(path=file.path, part=None)),
            reads=_body(Union(parts=FrozenList((named, Exactly(file=file))))),
        )
        for file in files
    )
    started = perf_counter()
    found = keys.keys(claims)
    took = perf_counter() - started
    assert not any(isinstance(key, UnknownName) for key in found.values())
    assert took < SECONDS
