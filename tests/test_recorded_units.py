from pathlib import Path
from typing import Final
lazy from collections.abc import Mapping

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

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
from librarian.core.recordings import Recording, reads_for_test
from librarian.core.selection import (
    Closure,
    Defines,
    Exactly,
    Graph,
    UnknownName,
    Uses,
    all_symbols,
    import_graph,
)
from librarian.core.symbols import extract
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
    regular,
    repo_path,
    symbol,
    symbols,
    tracked_file,
)
lazy from librarian.core.keys import Key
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
        symbols=FrozenOrderedSet(
            symbols(*ran, f"{test}::<toplevel>", f"{test}::{name}")
        ),
        opened=FrozenOrderedSet(() if opened is None else (repo_path(opened),)),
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
) -> Keys:
    tree = file_tree(FrozenList(map(repo_path, sources)))
    found = FrozenList(
        each
        for path, source in sources.items()
        for each in extract(repo_path(path), source=source.encode()).values()
    )
    session = KeySession(
        tree=tree,
        graph=Graph.of(import_graph((), tree=tree), symbols=found, edges=EDGES),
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
