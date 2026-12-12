from pathlib import Path
from typing import Final
lazy from collections.abc import Mapping, Sequence

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core import units
from librarian.core.digests import Digest
from librarian.core.edges import Edge, EdgeKind
from librarian.core.holds import (
    Aspect,
    CheckRun,
    Claim,
    Commit,
    Read,
    Stated,
    fingerprint,
)
from librarian.core.keys import CheckName, KeySession, Scope, Version
from librarian.core.keys import Tool as Pinned
from librarian.core.recordings import CaseRecording, Recording, reads_for_test
from librarian.core.selection import (
    Closure,
    Defines,
    Exactly,
    Graph,
    One,
    UnknownName,
    Uses,
    all_symbols,
    import_graph,
)
from librarian.core.symbols import body_of, extract
from librarian.core.tree import RepoPath, file_tree
from librarian.core.units import (
    Check,
    InFile,
    Recorded,
    RuleTool,
    Tool,
    ToolName,
    Unit,
    Unsupported,
    Whole,
)
from librarian.shell.interfaces.library import Keys
from tests.fakes import FakeApplication, FakeOpener
from tests.support import (
    PROVENANCE,
    entry,
    ran_case,
    regular,
    repo_path,
    symbol,
    symbols,
    tracked_file,
)
lazy from librarian.core.keys import Key
lazy from librarian.core.symbols import Symbol, SymbolId
lazy from librarian.core.tree import File
lazy from librarian.core.units import Subject

ROOT: Final = Path("/repo")
RUN: Final = CheckRun(
    check=CheckName("tests"),
    scope=Scope(path=repo_path("tests"), part=None),
    pins=FrozenOrderedDict(((Pinned("pytest"), Version("9")),)),
)
CHECK: Final = Check(
    tool=Tool(name=ToolName("pytest"), version=Version("9")),
    rule=RuleTool(id="pytest"),
    config=FrozenList(),
    reach=Recorded(),
)
CALC: Final = """def double(value):
    return value * 2


def triple(value):
    return value * 3
"""
SOURCES: Final = FrozenOrderedDict[str, str]((
    ("calc.py", CALC),
    (
        "test_double.py",
        "from calc import double\n\n\ndef test_double():\n    assert double(1) == 2\n",
    ),
    (
        "test_triple.py",
        "from calc import triple\n\n\ndef test_triple():\n    assert triple(1) == 3\n",
    ),
    (
        "test_data.py",
        "def test_data():\n    assert open('data.json').read() == '1'\n",
    ),
    ("data.json", "1"),
))
TESTS: Final = FrozenList(("test_double", "test_triple", "test_data"))
EDGES: Final = FrozenList((
    Edge(
        src=symbol("test_double.py::test_double"),
        dst=symbol("calc.py::double"),
        kind=EdgeKind.CALL,
        path=repo_path("test_double.py"),
    ),
))


def _recording(name: str, *ran: str, opened: str | None = None) -> Recording:
    test = f"{name}.py"
    return Recording(
        test=repo_path(test),
        content=Digest(entry(SOURCES, test)),
        commit=Commit("recorded"),
        cases=ran_case(
            f"{test}::{name}",
            ran=symbols(*ran, f"{test}::<toplevel>", f"{test}::{name}"),
            opened=() if opened is None else (repo_path(opened),),
        ),
    )


RECORDINGS: Final = FrozenOrderedDict(
    (each.test, each)
    for each in (
        _recording("test_double", "calc.py::<toplevel>", "calc.py::double"),
        _recording("test_data", opened="data.json"),
    )
)

UNRECORDED: Final = FrozenOrderedDict[RepoPath, Recording]()


def _keys(
    sources: Mapping[str, str] = SOURCES,
    recordings: Mapping[RepoPath, Recording] = UNRECORDED,
    edges: Sequence[Edge] = EDGES,
) -> Keys:
    tree = file_tree(FrozenList(map(repo_path, sources)))
    found = FrozenList(
        each
        for path, source in sources.items()
        for each in extract(repo_path(path), source=source.encode()).values()
    )
    session = KeySession(
        tree=tree,
        graph=Graph.of(import_graph((), tree=tree), symbols=found, edges=edges),
        digests=FrozenOrderedDict(
            (repo_path(path), regular(text)) for path, text in sources.items()
        ),
        provenance=PROVENANCE,
    )
    application = FakeApplication(
        session=session, recordings=FrozenOrderedDict(recordings.items())
    )
    opened = Keys.at(ROOT, open_application=FakeOpener(application=application))
    assert isinstance(opened, Keys)
    return opened


def _test(keys: Keys, name: str) -> File:
    return tracked_file(keys.tree, f"{name}.py")


def _unit(test: File) -> Unit:
    return Unit(check=CHECK, subject=InFile(file=test))


def _unit_key(keys: Keys, name: str) -> Key | Unsupported | UnknownName:
    unit = _unit(_test(keys, name))
    return entry(keys.unit_keys((unit,)), unit)


def _as_unit(keys: Keys, test: File, *, recording: Recording | None) -> Key:
    reads = reads_for_test(test, recording=recording, session=keys.session)
    claim = Claim(
        holder=_unit(test),
        writes=FrozenList(),
        reads=reads,
        intent=Stated(text="check"),
    )
    return fingerprint(claim, session=keys.session)


def _as_run(keys: Keys, test: File, *, recording: Recording | None) -> Key:
    reads = reads_for_test(test, recording=recording, session=keys.session)
    found = keys.key(RUN, reads=reads)
    assert not isinstance(found, UnknownName)
    return found


def test_every_test_file_keys_by_the_reads_test_key_takes() -> None:
    keys = _keys(recordings=RECORDINGS)
    for name in TESTS:
        test = _test(keys, name)
        recording = RECORDINGS.get(test.path)
        assert keys.test_key(RUN, test=test) == _as_run(
            keys, test, recording=recording
        )
        assert _unit_key(keys, name) == _as_unit(
            keys, test, recording=recording
        )


def _static(keys: Keys, name: str) -> Key:
    test = _test(keys, name)
    exactly = Exactly(file=test)
    uses = Uses(of=Defines(of=exactly), within=all_symbols(keys.tree))
    claim = Claim(
        holder=_unit(test),
        writes=FrozenList(),
        reads=FrozenList((
            Read(selection=exactly, aspect=Aspect.BODY),
            Read(selection=Closure(step=uses), aspect=Aspect.BODY),
        )),
        intent=Stated(text="check"),
    )
    return fingerprint(claim, session=keys.session)


def test_a_test_file_with_no_recording_keys_by_its_static_closure() -> None:
    keys = _keys()
    assert _unit_key(keys, "test_double") == _static(keys, "test_double")


def test_a_recorded_test_file_keys_apart_from_its_static_closure() -> None:
    keys = _keys(recordings=RECORDINGS)
    assert _unit_key(keys, "test_double") != _static(keys, "test_double")


def test_a_test_file_with_a_stale_recording_keys_by_its_static_closure() -> (
    None
):
    edited = "from calc import double\n\n\ndef test_double():\n    pass\n"
    keys = _keys(
        FrozenOrderedDict({**SOURCES, "test_double.py": edited}), RECORDINGS
    )
    assert _unit_key(keys, "test_double") == _static(keys, "test_double")


def test_a_recorded_unit_key_follows_what_its_test_ran() -> None:
    changed = CALC.replace("value * 2", "value * 4")
    before = _keys(recordings=RECORDINGS)
    after = _keys(
        FrozenOrderedDict({**SOURCES, "calc.py": changed}), RECORDINGS
    )
    assert _unit_key(after, "test_double") != _unit_key(before, "test_double")


def test_a_recorded_unit_key_stays_when_code_its_test_did_not_run_changes() -> (
    None
):
    changed = CALC.replace("value * 3", "value * 4")
    before = _keys(recordings=RECORDINGS)
    after = _keys(
        FrozenOrderedDict({**SOURCES, "calc.py": changed}), RECORDINGS
    )
    assert _unit_key(after, "test_double") == _unit_key(before, "test_double")


def test_a_recorded_unit_key_follows_a_file_its_test_opened() -> None:
    before = _keys(recordings=RECORDINGS)
    after = _keys(FrozenOrderedDict({**SOURCES, "data.json": "2"}), RECORDINGS)
    assert _unit_key(after, "test_data") != _unit_key(before, "test_data")


def test_a_recorded_unit_without_a_file_comes_back_unsupported() -> None:
    keys = _keys(recordings=RECORDINGS)
    subject: Subject = Whole()
    unit = Unit(check=CHECK, subject=subject)
    assert keys.unit_keys((unit,)) == FrozenOrderedDict((
        (unit, Unsupported(reach=Recorded(), subject=subject)),
    ))


CASES_TEST: Final = "test_calc.py"
TEST_CALC: Final = """import pytest

from calc import double, triple


def test_double():
    assert double(1) == 2


def test_triple():
    assert triple(1) == 3


@pytest.mark.parametrize("value", (1, 2))
def test_scaled(value):
    assert double(value) or triple(value)
"""
CASE_SOURCES: Final = FrozenOrderedDict[str, str]((
    ("calc.py", CALC),
    (CASES_TEST, TEST_CALC),
    ("rates.json", "2"),
))
CASE_EDGES: Final = FrozenList((
    Edge(
        src=symbol(f"{CASES_TEST}::test_double"),
        dst=symbol("calc.py::double"),
        kind=EdgeKind.CALL,
        path=repo_path(CASES_TEST),
    ),
))
CASES: Final = FrozenOrderedDict[tuple[str, str | None], str]((
    (("test_double", None), "calc.py::double"),
    (("test_triple", None), "calc.py::triple"),
    (("test_scaled", "1"), "calc.py::double"),
    (("test_scaled", "2"), "calc.py::triple"),
))


def _case_recording() -> Recording:
    found = extract(repo_path(CASES_TEST), source=TEST_CALC.encode())
    module = symbol(f"{CASES_TEST}::<toplevel>")
    imported = CaseRecording(
        test=module,
        case=None,
        body=body_of(entry(found, module)),
        symbols=FrozenOrderedSet(symbols("calc.py::<toplevel>")),
        opened=FrozenOrderedSet((repo_path("rates.json"),)),
    )
    return Recording(
        test=repo_path(CASES_TEST),
        content=Digest(TEST_CALC),
        commit=Commit("recorded"),
        cases=FrozenList((imported, *_cases(found))),
    )


def _cases(found: Mapping[SymbolId, Symbol]) -> FrozenList[CaseRecording]:
    return FrozenList(
        CaseRecording(
            test=symbol(f"{CASES_TEST}::{test}"),
            case=case,
            body=body_of(entry(found, symbol(f"{CASES_TEST}::{test}"))),
            symbols=FrozenOrderedSet(
                symbols(
                    ran, f"{CASES_TEST}::<toplevel>", f"{CASES_TEST}::{test}"
                )
            ),
            opened=FrozenOrderedSet(),
        )
        for (test, case), ran in CASES.items()
    )


CASE_RECORDINGS: Final = FrozenOrderedDict((
    (repo_path(CASES_TEST), _case_recording()),
))


def _case_unit(keys: Keys, test: str, case: str | None) -> Unit:
    found = entry(keys.session.graph.by_id, symbol(f"{CASES_TEST}::{test}"))
    return Unit(check=CHECK, subject=units.TestCase(test=found, case=case))


def _keyed_cases(
    sources: Mapping[str, str] = CASE_SOURCES,
    recordings: Mapping[RepoPath, Recording] = CASE_RECORDINGS,
) -> FrozenOrderedDict[str, Key | Unsupported | UnknownName]:
    keys = _keys(sources, recordings, CASE_EDGES)
    wanted = FrozenOrderedDict(
        (
            test if case is None else f"{test}[{case}]",
            _case_unit(keys, test, case),
        )
        for test, case in CASES
    )
    keyed = keys.unit_keys(wanted.values())
    return FrozenOrderedDict(
        (name, entry(keyed, unit)) for name, unit in wanted.items()
    )


def _rekeyed(path: str, before: str, after: str) -> FrozenOrderedSet[str]:
    source = entry(CASE_SOURCES, path)
    assert before in source
    edited = FrozenOrderedDict({
        **CASE_SOURCES,
        path: source.replace(before, after),
    })
    was, now = _keyed_cases(), _keyed_cases(edited)
    return FrozenOrderedSet(
        name for name, key in now.items() if was.get(name) != key
    )


def test_a_body_edit_rekeys_exactly_the_test_functions_that_ran_it() -> None:
    assert _rekeyed("calc.py", "value * 2", "value * 4") == FrozenOrderedSet((
        "test_double",
        "test_scaled[1]",
    ))


def test_a_file_the_test_module_opened_on_import_rekeys_all_its_tests() -> None:
    assert _rekeyed("rates.json", "2", "3") == FrozenOrderedSet((
        "test_double",
        "test_triple",
        "test_scaled[1]",
        "test_scaled[2]",
    ))


def test_editing_a_test_function_keeps_its_siblings_keys() -> None:
    assert _rekeyed(
        CASES_TEST, "triple(1) == 3", "triple(2) == 6"
    ) == FrozenOrderedSet(("test_triple",))


def _static_case(keys: Keys, test: str) -> Key:
    found = entry(keys.session.graph.by_id, symbol(f"{CASES_TEST}::{test}"))
    own = One(symbol=found)
    uses = Uses(of=own, within=all_symbols(keys.tree))
    claim = Claim(
        holder=_case_unit(keys, test, None),
        writes=FrozenList(),
        reads=FrozenList((
            Read(selection=own, aspect=Aspect.SIGNATURE),
            Read(selection=own, aspect=Aspect.BODY),
            Read(selection=Closure(step=uses), aspect=Aspect.BODY),
        )),
        intent=Stated(text="check"),
    )
    return fingerprint(claim, session=keys.session)


def test_a_test_function_with_no_recording_keys_by_its_static_closure() -> None:
    keys = _keys(CASE_SOURCES, UNRECORDED, CASE_EDGES)
    assert entry(
        _keyed_cases(recordings=UNRECORDED), "test_double"
    ) == _static_case(keys, "test_double")
    assert entry(_keyed_cases(), "test_double") != _static_case(
        keys, "test_double"
    )


def test_a_test_function_edited_since_its_recording_keys_statically() -> None:
    edited = FrozenOrderedDict({
        **CASE_SOURCES,
        CASES_TEST: TEST_CALC.replace("double(1) == 2", "double(2) == 4"),
    })
    keys = _keys(edited, CASE_RECORDINGS, CASE_EDGES)
    assert entry(_keyed_cases(edited), "test_double") == _static_case(
        keys, "test_double"
    )
