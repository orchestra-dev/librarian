from types import SimpleNamespace
from typing import Final, assert_never, final
lazy from collections.abc import Callable
lazy from pathlib import Path

import pytest
from std.collections import FrozenList, FrozenOrderedDict
lazy from std.collections import OrderedSequence

from librarian.shell.application import CaseRun, ModuleRun
from librarian.shell.interfaces.recorder import start_recording
lazy from librarian.core.recordings import Unrecorded
lazy from librarian.shell.application import Code, SessionRuns

SOURCE: Final = """RATE = 2


def double(value):
    return value * RATE


class Box:
    @property
    def size(self):
        return 1
"""
TEST: Final = """from pathlib import Path

import pytest

from calc import double


@pytest.fixture
def value():
    return 3


def test_double(value):
    assert Path(__file__).with_name("data.json").read_text() == "1"
    assert double(value) == 6
"""
UNCALLED: Final = """def test_nothing():
    assert True
"""


SIBLINGS: Final = """import pytest

from calc import Box, double


@pytest.fixture(scope="module")
def value():
    return 3


@pytest.mark.parametrize("factor", (1, 2))
def test_double(value, factor):
    assert double(value) * factor >= 6


def test_box(value):
    assert Box().size == 1
"""


@final
class Saved:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.ran = FrozenOrderedDict[str, FrozenList[str]]()
        self.opened = FrozenOrderedDict[str, FrozenList[str]]()

    def _name(self, path: Path) -> str | None:
        return (
            str(path.relative_to(self.root))
            if path.is_relative_to(self.root)
            else None
        )

    def __call__(self, ran: SessionRuns) -> FrozenList[Unrecorded]:
        runs = FrozenList((*ran.modules, *ran.cases))
        self.ran = FrozenOrderedDict(
            (_test(each), FrozenList(self._codes(each.codes))) for each in runs
        )
        self.opened = FrozenOrderedDict(
            (_test(each), FrozenList(map(str, each.opened))) for each in runs
        )
        return FrozenList()

    def _codes(self, codes: OrderedSequence[Code]) -> OrderedSequence[str]:
        return FrozenList(
            f"{name}:{code.co_name}"
            for code in codes
            if (name := self._name(Path(code.co_filename))) is not None
        )


def _test(run: ModuleRun | CaseRun) -> str:
    match run:
        case ModuleRun(path=path):
            return path.name
        case CaseRun(path=path, test=test, case=None):
            return f"{path.name}::{test}"
        case CaseRun(path=path, test=test, case=case):
            return f"{path.name}::{test}[{case}]"
        case _:
            assert_never(run)


def _recording(saved: Saved) -> Callable[[pytest.Config], None]:
    def configure(config: pytest.Config) -> None:
        start_recording(config, save=saved)

    return configure


def _run(pytester: pytest.Pytester, test: str, *, passed: int = 1) -> Saved:
    _ = pytester.makepyfile(calc=SOURCE, test_calc=test)
    _ = (pytester.path / "data.json").write_text("1", encoding="utf-8")
    saved = Saved(pytester.path)
    found = pytester.runpytest_inprocess(
        "test_calc.py",
        plugins=(SimpleNamespace(pytest_configure=_recording(saved)),),
    )
    found.assert_outcomes(passed=passed)
    return saved


MODULE: Final = "test_calc.py"
COLLECTED: Final = (
    MODULE,
    FrozenList(("test_calc.py:<module>", "calc.py:<module>", "calc.py:Box")),
)


def test_a_test_function_records_the_code_it_ran_with_its_fixtures(
    pytester: pytest.Pytester,
) -> None:
    saved = _run(pytester, TEST)
    assert saved.ran == FrozenOrderedDict((
        COLLECTED,
        (
            "test_calc.py::test_double",
            FrozenList((
                "test_calc.py:value",
                "test_calc.py:test_double",
                "calc.py:double",
                "test_calc.py:value",
            )),
        ),
    ))


def test_a_test_function_records_the_files_it_opened(
    pytester: pytest.Pytester,
) -> None:
    opened = _run(pytester, TEST).opened.get(
        "test_calc.py::test_double", FrozenList()
    )
    assert str(pytester.path / "data.json") in opened


def test_a_test_function_records_only_what_it_ran(
    pytester: pytest.Pytester,
) -> None:
    assert _run(pytester, UNCALLED).ran == FrozenOrderedDict((
        (MODULE, FrozenList(("test_calc.py:<module>",))),
        (
            "test_calc.py::test_nothing",
            FrozenList(("test_calc.py:test_nothing",)),
        ),
    ))


def test_each_case_records_apart_with_the_fixtures_it_shares(
    pytester: pytest.Pytester,
) -> None:
    assert _run(pytester, SIBLINGS, passed=3).ran == FrozenOrderedDict((
        COLLECTED,
        (
            "test_calc.py::test_double[1]",
            FrozenList((
                "test_calc.py:value",
                "test_calc.py:test_double",
                "calc.py:double",
                "test_calc.py:value",
            )),
        ),
        (
            "test_calc.py::test_double[2]",
            FrozenList((
                "test_calc.py:test_double",
                "calc.py:double",
                "test_calc.py:value",
            )),
        ),
        (
            "test_calc.py::test_box",
            FrozenList((
                "test_calc.py:test_box",
                "calc.py:size",
                "test_calc.py:value",
            )),
        ),
    ))
