from hashlib import sha256
from typing import Final
lazy from collections.abc import Mapping, Sequence

import pytest
from hypothesis import given, strategies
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
from librarian.core.keys import CheckName, KeySession, Scope, Tool, Version
from librarian.core.recordings import (
    Coverages,
    Covered,
    Recording,
    Uncovered,
    coverages,
    covered_keys,
    reads_for_test,
)
from librarian.core.selection import (
    Closure,
    Defines,
    Exactly,
    Graph,
    Uses,
    all_symbols,
    import_graph,
)
from librarian.core.symbols import extract
from librarian.core.tree import file_tree
from tests.support import (
    PROVENANCE,
    entry,
    module_ran,
    ran_case,
    regular,
    repo_path,
    symbol,
    symbols,
    tracked_file,
)
lazy from librarian.core.keys import Key
lazy from librarian.core.recordings import Coverage
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.tree import RepoPath

RUN: Final = CheckRun(
    check=CheckName("tests"),
    scope=Scope(path=repo_path("tests"), part=None),
    pins=FrozenOrderedDict(((Tool("pytest"), Version("9")),)),
)
CALC: Final = """class Base:
    kind = "base"

    def name(self):
        return "base"


class Box(Base):
    def size(self):
        return 1


class Plain(Base):
    pass


def double(value):
    return value * 2


def triple(value):
    return value * 3
"""
BOX: Final = """from calc import Box


def test_box():
    assert Box().size() == 1
    assert Box().name() == "base"
"""
PLAIN: Final = """from calc import Plain


def test_plain():
    assert Plain().name() == "base"
"""
DOUBLE: Final = """from calc import double


def test_double():
    assert double(1) == 2
"""
TRIPLE: Final = """from calc import triple


def test_triple():
    assert triple(1) == 3
"""
DATA: Final = """from pathlib import Path


def test_data():
    assert Path(__file__).with_name("data.json").read_text() == "1"
"""
SOURCES: Final = FrozenOrderedDict[str, str]((
    ("calc.py", CALC),
    ("test_box.py", BOX),
    ("test_plain.py", PLAIN),
    ("test_double.py", DOUBLE),
    ("test_triple.py", TRIPLE),
    ("test_data.py", DATA),
    ("data.json", "1"),
))
NAMES: Final = FrozenList((
    "test_box",
    "test_plain",
    "test_double",
    "test_triple",
    "test_data",
))
EDGES: Final = FrozenList((
    Edge(
        src=symbol("calc.py::Box"),
        dst=symbol("calc.py::Base"),
        kind=EdgeKind.IMPLEMENTS,
        path=repo_path("calc.py"),
    ),
    Edge(
        src=symbol("calc.py::Plain"),
        dst=symbol("calc.py::Base"),
        kind=EdgeKind.IMPLEMENTS,
        path=repo_path("calc.py"),
    ),
    Edge(
        src=symbol("test_double.py::test_double"),
        dst=symbol("calc.py::double"),
        kind=EdgeKind.CALL,
        path=repo_path("test_double.py"),
    ),
))


def _digest(text: str) -> Digest:
    return Digest(sha256(text.encode()).hexdigest())


def _recording(name: str, ran: Sequence[str], *opened: str) -> Recording:
    test = f"{name}.py"
    return Recording(
        test=repo_path(test),
        content=_digest(entry(SOURCES, test)),
        commit=Commit("recorded"),
        module=module_ran(test),
        cases=ran_case(
            f"{test}::{name}",
            ran=symbols(*ran, f"{test}::<toplevel>", f"{test}::{name}"),
            opened=map(repo_path, opened),
        ),
    )


RECORDINGS: Final = FrozenOrderedDict(
    (each.test, each)
    for each in (
        _recording(
            "test_box",
            FrozenList((
                "calc.py::<toplevel>",
                "calc.py::Base",
                "calc.py::Base.name",
                "calc.py::Box",
                "calc.py::Box.size",
                "calc.py::Plain",
            )),
        ),
        _recording(
            "test_plain",
            FrozenList(("calc.py::<toplevel>", "calc.py::Base.name")),
        ),
        _recording(
            "test_double",
            FrozenList(("calc.py::<toplevel>", "calc.py::double")),
        ),
        _recording(
            "test_triple",
            FrozenList(("calc.py::<toplevel>", "calc.py::triple")),
        ),
        _recording("test_data", FrozenList(), "data.json"),
    )
)


def _session(sources: Mapping[str, str]) -> KeySession:
    parsed = FrozenOrderedDict(
        (repo_path(text), source) for text, source in sources.items()
    )
    tree = file_tree(FrozenList(parsed))
    found = FrozenList(
        each
        for path, source in parsed.items()
        for each in extract(path, source=source.encode()).values()
    )
    return KeySession(
        tree=tree,
        graph=Graph.of(import_graph((), tree=tree), symbols=found, edges=EDGES),
        digests=FrozenOrderedDict(
            (path, regular(_digest(source))) for path, source in parsed.items()
        ),
        provenance=PROVENANCE,
    )


def _key(session: KeySession, reads: Sequence[Read]) -> Key:
    claim = Claim(
        holder=RUN,
        writes=FrozenList(),
        reads=FrozenList(reads),
        intent=Stated(text="check"),
    )
    return fingerprint(claim, session=session)


def _test_key(
    session: KeySession,
    name: str,
    recordings: Mapping[RepoPath, Recording] = RECORDINGS,
) -> Key:
    test = tracked_file(session.tree, f"{name}.py")
    found = recordings.get(test.path)
    return _key(session, reads_for_test(test, recording=found, session=session))


def _changed(path: str, text: str) -> FrozenOrderedSet[str]:
    before = _session(SOURCES)
    after = _session(FrozenOrderedDict({**SOURCES, path: text}))
    return FrozenOrderedSet(
        name
        for name in NAMES
        if _test_key(before, name) != _test_key(after, name)
    )


def test_a_body_change_rekeys_exactly_the_tests_that_ran_it() -> None:
    changed = CALC.replace("value * 3", "value * 4")
    assert _changed("calc.py", changed) == FrozenOrderedSet(("test_triple",))


def test_an_override_rekeys_the_tests_that_ran_the_inherited_method() -> None:
    override = '    def name(self):\n        return "plain"\n'
    assert _changed("calc.py", CALC.replace("    pass\n", override)) == (
        FrozenOrderedSet(("test_box", "test_plain"))
    )


def test_a_class_attribute_rekeys_the_tests_that_ran_its_methods() -> None:
    changed = CALC.replace('kind = "base"', 'kind = "root"')
    assert _changed("calc.py", changed) == FrozenOrderedSet((
        "test_box",
        "test_plain",
    ))


def test_a_data_file_no_test_opens_rekeys_nothing() -> None:
    assert not _changed("unread.json", "2")


def test_a_changed_data_file_rekeys_only_the_test_that_opened_it() -> None:
    assert _changed("data.json", "2") == FrozenOrderedSet(("test_data",))


def _static(session: KeySession, test: str) -> Key:
    exactly = Exactly(file=tracked_file(session.tree, test))
    uses = Uses(of=Defines(of=exactly), within=all_symbols(session.tree))
    return _key(
        session,
        FrozenList((
            Read(selection=exactly, aspect=Aspect.BODY),
            Read(selection=Closure(step=uses), aspect=Aspect.BODY),
        )),
    )


def test_a_test_without_a_recording_is_keyed_by_its_static_claim() -> None:
    session = _session(SOURCES)
    assert _test_key(session, "test_double", FrozenOrderedDict()) == _static(
        session, "test_double.py"
    )


def test_a_test_with_a_stale_recording_is_keyed_by_its_static_claim() -> None:
    fresh = _session(SOURCES)
    recorded = _test_key(fresh, "test_double")
    assert recorded != _static(fresh, "test_double.py")
    more = DOUBLE + "\n\ndef test_more():\n    pass\n"
    stale = _session(FrozenOrderedDict({**SOURCES, "test_double.py": more}))
    assert _test_key(stale, "test_double") == _static(stale, "test_double.py")


NESTED: Final = FrozenOrderedDict[str, str]((
    ("src/pkg/wire.py", "def item(value):\n    return value\n"),
    ("tools/recordings.py", "def repo_digest(repo):\n    return repo\n"),
    ("tests/support.py", "def write_file(path):\n    return path\n"),
    (
        "tests/test_record.py",
        "from tools.recordings import repo_digest\nfrom tests.support import write_file\nfrom pkg.wire import item\n\n\ndef test_record():\n    assert repo_digest(write_file(item(1))) == 1\n",
    ),
))


def _nested_key(sources: Mapping[str, str]) -> Key:
    session = _session(sources)
    test = tracked_file(session.tree, "tests/test_record.py")
    recording = Recording(
        test=test.path,
        content=_digest(entry(sources, "tests/test_record.py")),
        commit=Commit("recorded"),
        module=module_ran(str(test.path)),
        cases=ran_case(
            "tests/test_record.py::test_record",
            ran=symbols(
                "src/pkg/wire.py::item",
                "tools/recordings.py::repo_digest",
                "tests/support.py::write_file",
                "tests/test_record.py::<toplevel>",
                "tests/test_record.py::test_record",
            ),
        ),
    )
    return _key(
        session, reads_for_test(test, recording=recording, session=session)
    )


@pytest.mark.parametrize(
    "path",
    FrozenList(("src/pkg/wire.py", "tools/recordings.py", "tests/support.py")),
)
def test_a_body_change_under_any_root_rekeys_the_test_that_ran_it(
    path: str,
) -> None:
    changed = entry(NESTED, path).replace("return", "return 2 *")
    edited = FrozenOrderedDict({**NESTED, path: changed})
    assert _nested_key(edited) != _nested_key(NESTED)


def _subject(session: KeySession, text: str) -> Symbol:
    return entry(session.graph.by_id, symbol(text))


def _coverages(
    session: KeySession,
    texts: Sequence[str],
    recordings: Mapping[RepoPath, Recording] = RECORDINGS,
) -> Coverages:
    return coverages(
        FrozenList(_subject(session, text) for text in texts),
        recordings=FrozenList(recordings.values()),
        tree=session.tree,
    )


def _coverage(
    session: KeySession,
    text: str,
    recordings: Mapping[RepoPath, Recording] = RECORDINGS,
) -> Coverage:
    (found,) = _coverages(session, (text,), recordings).symbols
    return found


def _covered_keys(
    session: KeySession,
    texts: Sequence[str],
    recordings: Mapping[RepoPath, Recording] = RECORDINGS,
) -> FrozenList[Key]:
    found = _coverages(session, texts, recordings)
    return FrozenList(
        covered_keys(RUN, coverages=found, session=session).values()
    )


def _covered_key(
    session: KeySession,
    text: str,
    recordings: Mapping[RepoPath, Recording] = RECORDINGS,
) -> Key:
    (found,) = _covered_keys(session, (text,), recordings)
    return found


def _rerecorded(
    name: str, ran: Sequence[str]
) -> FrozenOrderedDict[RepoPath, Recording]:
    changed = _recording(name, ran)
    return FrozenOrderedDict({**RECORDINGS, changed.test: changed})


def test_a_symbol_is_covered_by_the_tests_recorded_running_it() -> None:
    session = _session(SOURCES)
    found = _coverage(session, "calc.py::Base.name")
    assert isinstance(found, Covered)
    assert FrozenList(test.path for test in found.tests) == FrozenList(
        map(repo_path, ("test_box.py", "test_plain.py"))
    )


def test_an_uncovered_symbol_keys_apart_from_every_covered_key() -> None:
    session = _session(SOURCES)
    unrun = _rerecorded("test_double", FrozenList(("calc.py::<toplevel>",)))
    assert isinstance(_coverage(session, "calc.py::double", unrun), Uncovered)
    covered = FrozenOrderedSet(
        _covered_key(session, text)
        for text in ("calc.py::double", "calc.py::triple", "calc.py::Box.size")
    )
    assert _covered_key(session, "calc.py::double", unrun) not in covered


def test_a_change_to_a_covering_test_rekeys_the_symbol() -> None:
    before = _covered_key(_session(SOURCES), "calc.py::double")
    edited = FrozenOrderedDict({**SOURCES, "test_double.py": DOUBLE + "\n"})
    other = FrozenOrderedDict({**SOURCES, "test_triple.py": TRIPLE + "\n"})
    assert _covered_key(_session(edited), "calc.py::double") != before
    assert _covered_key(_session(other), "calc.py::double") == before


@pytest.mark.parametrize(
    ("name", "ran"),
    FrozenList((
        ("test_triple", ("calc.py::triple", "calc.py::double")),
        ("test_double", ("calc.py::<toplevel>",)),
    )),
)
def test_a_test_starting_or_stopping_to_run_the_symbol_rekeys_it(
    name: str, ran: Sequence[str]
) -> None:
    session = _session(SOURCES)
    rerecorded = _rerecorded(name, FrozenList(ran))
    assert _covered_key(session, "calc.py::double", rerecorded) != (
        _covered_key(session, "calc.py::double")
    )


def test_a_change_to_what_a_covering_test_ran_rekeys_the_symbol() -> None:
    before = _covered_key(_session(SOURCES), "calc.py::Box.size")
    renamed = CALC.replace('return "base"', 'return "root"')
    tripled = CALC.replace("value * 3", "value * 4")
    after = _session(FrozenOrderedDict({**SOURCES, "calc.py": renamed}))
    unrelated = _session(FrozenOrderedDict({**SOURCES, "calc.py": tripled}))
    assert _covered_key(after, "calc.py::Box.size") != before
    assert _covered_key(unrelated, "calc.py::Box.size") == before


SUBJECTS: Final = FrozenList((
    "calc.py::<toplevel>",
    "calc.py::Base",
    "calc.py::Base.name",
    "calc.py::Box.size",
    "calc.py::Plain",
    "calc.py::double",
    "calc.py::triple",
))


@given(strategies.lists(strategies.sampled_from(SUBJECTS), max_size=7))
def test_keying_many_symbols_gives_each_the_key_it_gets_alone(
    texts: Sequence[str],
) -> None:
    session = _session(SOURCES)
    assert _covered_keys(session, texts) == FrozenList(
        FrozenOrderedDict(
            (text, _covered_key(session, text)) for text in texts
        ).values()
    )
