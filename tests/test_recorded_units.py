from pathlib import Path
from typing import Final
lazy from collections.abc import Iterable, Mapping, Sequence

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core import units
from librarian.core.digests import Digest
from librarian.core.edges import Edge, EdgeKind
from librarian.core.holds import (
    Aspect,
    Commit,
    Read,
    digested,
    read_digests,
    unit_key,
)
from librarian.core.keys import KeySession, Version
from librarian.core.recordings import (
    CaseRecording,
    ModuleRecording,
    Recording,
    case_ids,
    file_name,
)
from librarian.core.selection import (
    Closure,
    Graph,
    One,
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
from tests.fakes import FakeApplication, FakeNotes, FakeOpener
from tests.support import (
    PROVENANCE,
    entry,
    module_ran,
    ran_case,
    recorded_on,
    regular,
    repo_path,
    symbol,
    symbols,
    tracked_file,
)
from tools.backfill_cases import backfilled
lazy from librarian.core.keys import Key
lazy from librarian.core.reaches import UnitKey
lazy from librarian.core.symbols import Symbol, SymbolId
lazy from librarian.core.tree import File
lazy from librarian.core.units import Subject

ROOT: Final = Path("/repo")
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
        module=module_ran(test),
        cases=ran_case(
            f"{test}::{name}",
            ran=symbols(*ran, f"{test}::<toplevel>", f"{test}::{name}"),
            opened=(repo_path(opened),) if opened is not None else (),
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


def _session(
    sources: Mapping[str, str], *, edges: Sequence[Edge]
) -> KeySession:
    tree = file_tree(FrozenList(map(repo_path, sources)))
    found = FrozenList(
        each
        for path, source in sources.items()
        for each in extract(repo_path(path), source=source.encode()).values()
    )
    return KeySession(
        tree=tree,
        graph=Graph.of(import_graph((), tree=tree), symbols=found, edges=edges),
        digests=FrozenOrderedDict(
            (repo_path(path), regular(text)) for path, text in sources.items()
        ),
        provenance=PROVENANCE,
    )


def _recorded(recording: Recording, *, edges: Sequence[Edge]) -> Recording:
    test = str(recording.test)
    tree = CASE_SOURCES if test in CASE_SOURCES else SOURCES
    sources = FrozenOrderedDict({**tree, test: recording.content})
    return recorded_on(recording, session=_session(sources, edges=edges))


def _keys(
    sources: Mapping[str, str] = SOURCES,
    recordings: Mapping[RepoPath, Recording] = UNRECORDED,
    edges: Sequence[Edge] = EDGES,
    noted: Iterable[Recording] | None = None,
) -> Keys:
    session = _session(sources, edges=edges)
    stamped = FrozenOrderedDict(
        (path, _recorded(each, edges=edges))
        for path, each in recordings.items()
    )
    stamped_noted = (
        FrozenList(_recorded(each, edges=edges) for each in noted)
        if noted is not None
        else None
    )
    application = FakeApplication(
        session=session,
        recordings=stamped,
        notes=FakeNotes(
            stamped_noted if stamped_noted is not None else stamped.values()
        ),
    )
    opened = Keys.at(ROOT, open_application=FakeOpener(application=application))
    assert isinstance(opened, Keys)
    return opened


def _test(keys: Keys, name: str) -> File:
    return tracked_file(keys.tree, f"{name}.py")


def _keyed_as(keys: Keys, unit: Unit, *, reads: Sequence[Read]) -> Key:
    digests = read_digests(reads, session=keys.session)
    return unit_key(
        unit,
        reads=digested(reads, digests=digests),
        provenance=keys.session.provenance,
    )


def test_a_recorded_unit_on_a_test_file_comes_back_unsupported() -> None:
    keys = _keys(recordings=RECORDINGS)
    subject: Subject = InFile(file=_test(keys, "test_double"))
    unit = Unit(check=CHECK, subject=subject)
    assert keys.unit_keys((unit,)) == FrozenOrderedDict((
        (unit, Unsupported(reach=Recorded(), subject=subject)),
    ))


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
    return Recording(
        test=repo_path(CASES_TEST),
        content=Digest(TEST_CALC),
        commit=Commit("recorded"),
        module=module_ran(
            CASES_TEST,
            ran=symbols("calc.py::<toplevel>"),
            opened=(repo_path("rates.json"),),
            body=body_of(entry(found, symbol(f"{CASES_TEST}::<toplevel>"))),
        ),
        cases=_cases(found),
    )


def _cases(found: Mapping[SymbolId, Symbol]) -> FrozenList[CaseRecording]:
    return FrozenList(
        CaseRecording(
            test=symbol(f"{CASES_TEST}::{test}"),
            case=case,
            body=body_of(entry(found, symbol(f"{CASES_TEST}::{test}"))),
            symbols=FrozenOrderedSet(symbols(ran, f"{CASES_TEST}::{test}")),
            opened=FrozenOrderedSet(),
            fingerprint=Digest(""),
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
    noted: Iterable[Recording] | None = None,
) -> FrozenOrderedDict[str, UnitKey]:
    keys = _keys(sources, recordings, CASE_EDGES, noted)
    wanted = FrozenOrderedDict(
        (
            f"{test}[{case}]" if case is not None else test,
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
    return _keyed_as(
        keys,
        _case_unit(keys, test, None),
        reads=(
            Read(selection=own, aspect=Aspect.BODY),
            Read(selection=Closure(step=uses), aspect=Aspect.BODY),
        ),
    )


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


def test_a_clone_with_only_the_shared_notes_keys_test_cases_alike() -> None:
    assert (
        _keyed_cases(recordings=UNRECORDED, noted=CASE_RECORDINGS.values())
        == _keyed_cases()
    )


def test_a_local_recording_without_its_notes_keys_test_cases_statically() -> (
    None
):
    keys = _keys(CASE_SOURCES, CASE_RECORDINGS, CASE_EDGES, ())
    assert entry(_keyed_cases(noted=()), "test_double") == _static_case(
        keys, "test_double"
    )


def test_a_module_edited_since_its_recording_keys_its_tests_statically() -> (
    None
):
    edited = FrozenOrderedDict({
        **CASE_SOURCES,
        CASES_TEST: TEST_CALC.replace(
            "import pytest\n", "import pytest\nprint(1)\n"
        ),
    })
    keys = _keys(edited, CASE_RECORDINGS, CASE_EDGES)
    assert entry(_keyed_cases(edited), "test_double") == _static_case(
        keys, "test_double"
    )


PAIR_TEST: Final = """from calc import double, triple


def test_double():
    assert double(1) == 2


class TestTriple:
    def test_triple(self):
        assert triple(1) == 3
"""
PAIR_SOURCES: Final = FrozenOrderedDict[str, str]((
    ("calc.py", CALC),
    (CASES_TEST, PAIR_TEST),
))
PAIR_CASES: Final = FrozenOrderedDict[str, str]((
    ("test_double", "calc.py::double"),
    ("TestTriple.test_triple", "calc.py::triple"),
))


def _pair_recording(source: str = PAIR_TEST) -> Recording:
    found = extract(repo_path(CASES_TEST), source=source.encode())
    return Recording(
        test=repo_path(CASES_TEST),
        content=Digest(source),
        commit=Commit("recorded"),
        module=module_ran(
            CASES_TEST,
            ran=symbols("calc.py::<toplevel>"),
            body=body_of(entry(found, symbol(f"{CASES_TEST}::<toplevel>"))),
        ),
        cases=FrozenList(
            CaseRecording(
                test=symbol(f"{CASES_TEST}::{test}"),
                case=None,
                body=body_of(entry(found, symbol(f"{CASES_TEST}::{test}"))),
                symbols=FrozenOrderedSet(symbols(ran)),
                opened=FrozenOrderedSet(),
                fingerprint=Digest(""),
            )
            for test, ran in PAIR_CASES.items()
        ),
    )


type Ran = tuple[ModuleRecording, FrozenList[CaseRecording]]


def _ran(
    sources: Mapping[str, str],
    *,
    recordings: Mapping[RepoPath, Recording],
    noted: Iterable[Recording],
    edges: Sequence[Edge] = CASE_EDGES,
) -> Ran | None:
    keys = _keys(sources, recordings, edges, noted)
    found = keys.recording(repo_path(CASES_TEST))
    return (found.module, found.cases) if found is not None else None


def test_a_clone_with_only_the_shared_notes_reads_a_test_files_recording() -> (
    None
):
    recording = _pair_recording()
    recorded = _ran(
        PAIR_SOURCES,
        recordings=FrozenOrderedDict(((recording.test, recording),)),
        noted=(recording,),
    )
    assert (
        _ran(PAIR_SOURCES, recordings=UNRECORDED, noted=(recording,))
        == recorded
    )
    assert _ran(PAIR_SOURCES, recordings=UNRECORDED, noted=()) != recorded


HELPERS: Final = (
    "class Cargo:\n    def tested(self):\n        pass\n",
    (
        "class TestRunner:\n    def __init__(self):\n        pass\n\n"
        "    def test_run(self):\n        pass\n"
    ),
)


@pytest.mark.parametrize("helper", HELPERS)
def test_a_class_pytest_skips_keeps_the_notes_recording(helper: str) -> None:
    source = f"{PAIR_TEST}\n\n{helper}"
    recording = _pair_recording(source)
    helped = FrozenOrderedDict({**PAIR_SOURCES, CASES_TEST: source})
    assert _ran(helped, recordings=UNRECORDED, noted=(recording,)) == _ran(
        helped,
        recordings=FrozenOrderedDict(((recording.test, recording),)),
        noted=(recording,),
    )


def test_a_test_file_with_an_unrecorded_test_reads_no_noted_recording() -> None:
    added = FrozenOrderedDict({
        **PAIR_SOURCES,
        CASES_TEST: f"{PAIR_TEST}\n\ndef test_again():\n    assert double(2)\n",
    })
    assert (
        _ran(added, recordings=UNRECORDED, noted=(_pair_recording(),)) is None
    )


def test_a_clone_with_only_the_notes_reads_parametrized_cases_alike() -> None:
    assert _ran(
        CASE_SOURCES, recordings=UNRECORDED, noted=CASE_RECORDINGS.values()
    ) == _ran(
        CASE_SOURCES, recordings=CASE_RECORDINGS, noted=CASE_RECORDINGS.values()
    )


def test_a_clone_with_only_the_notes_reads_a_based_test_class_alike() -> None:
    source = f"class Base:\n    pass\n\n\n{PAIR_TEST}".replace(
        "class TestTriple:", "class TestTriple(Base):"
    )
    based = FrozenOrderedDict({**PAIR_SOURCES, CASES_TEST: source})
    edges = FrozenList((
        *CASE_EDGES,
        Edge(
            src=symbol(f"{CASES_TEST}::TestTriple"),
            dst=symbol(f"{CASES_TEST}::Base"),
            kind=EdgeKind.IMPLEMENTS,
            path=repo_path(CASES_TEST),
        ),
    ))
    recording = _pair_recording(source)
    assert _ran(
        based, recordings=UNRECORDED, noted=(recording,), edges=edges
    ) == _ran(
        based,
        recordings=FrozenOrderedDict(((recording.test, recording),)),
        noted=(recording,),
        edges=edges,
    )


def test_backfilling_notes_the_cases_of_each_current_local_recording() -> None:
    keys = _keys(CASE_SOURCES, CASE_RECORDINGS, CASE_EDGES, ())
    (recording,) = CASE_RECORDINGS.values()
    assert backfilled(keys) == 1
    assert keys.librarian.notes.cases(file_name(recording)) == case_ids(
        recording
    )
    assert backfilled(keys) == 0
