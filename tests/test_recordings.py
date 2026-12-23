from typing import Final

from std.collections import FrozenList, FrozenOrderedSet
lazy from std.collections import OrderedSet

from librarian.core.recordings import (
    CodeStart,
    ModuleStart,
    declared,
    ran_by,
    started,
)
from librarian.core.symbols import SymbolId, extract
from tests.support import repo_path, symbol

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


def _ran(*starts: CodeStart | ModuleStart) -> OrderedSet[SymbolId]:
    items_values = FrozenList(extract(CALC, source=SOURCE.encode()).values())
    found = declared(items_values)
    unique = FrozenOrderedSet(starts)
    return ran_by(started(found, starts=unique), starts=unique)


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
