from typing import Final

from std.collections import FrozenList, FrozenOrderedSet

from librarian.core.digests import Digest
from librarian.core.holds import Commit
from librarian.core.recordings import (
    CaseRecording,
    CodeStart,
    ModuleStart,
    Recording,
    declared,
    ran,
)
from librarian.core.symbols import SymbolId, extract
from tests.support import UNRECORDED_BODY, repo_path, symbol

SOURCE: Final = """RATE = 2


def double(value):
    return value * RATE


class Box:
    @property
    def size(self):
        return 1


def unused():
    return 0
"""
TEST: Final = """import pytest

from calc import double


@pytest.fixture
def value():
    return 3


def test_double(value):
    assert double(value) == 6
"""
UNCALLED: Final = """def test_nothing():
    assert True
"""
CALC: Final = repo_path("calc.py")
TEST_FILE: Final = repo_path("test_calc.py")
MODULE: Final = "<module>"


def _ran(*starts: CodeStart | ModuleStart) -> FrozenOrderedSet[SymbolId]:
    return ran(
        declared(FrozenList(extract(CALC, source=SOURCE.encode()).values())),
        starts=starts,
    )


def test_code_maps_to_the_innermost_declaration_holding_its_first_line() -> (
    None
):
    assert _ran(CodeStart(path=CALC, line=9)) == FrozenOrderedSet((
        symbol("calc.py::Box.size"),
        symbol("calc.py::<toplevel>"),
        symbol("calc.py::RATE"),
    ))


def test_module_code_maps_to_the_toplevel_and_constants() -> None:
    assert _ran(ModuleStart(path=CALC)) == FrozenOrderedSet((
        symbol("calc.py::<toplevel>"),
        symbol("calc.py::RATE"),
    ))


def test_code_outside_the_given_files_maps_to_nothing() -> None:
    assert not _ran(CodeStart(path=repo_path("other.py"), line=1))


def _named(case: str | None, *ran: str) -> CaseRecording:
    return CaseRecording(
        test=symbol("calc.test.ts::<toplevel>"),
        case=case,
        body=UNRECORDED_BODY,
        symbols=FrozenOrderedSet(map(symbol, ran)),
        opened=FrozenOrderedSet(),
    )


def test_a_named_case_of_a_file_runs_apart_from_its_import() -> None:
    doubles = _named("calc > doubles", "calc.ts::double")
    recording = Recording(
        test=repo_path("calc.test.ts"),
        content=Digest("content"),
        commit=Commit("recorded"),
        cases=FrozenList((
            _named(None, "calc.ts::<toplevel>"),
            doubles,
            _named("calc > triples", "calc.ts::triple"),
        )),
    )
    assert recording.running(symbol("calc.ts::double")) == FrozenList((
        doubles,
    ))
