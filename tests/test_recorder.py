from types import SimpleNamespace
from typing import Final, final
lazy from collections.abc import Callable, Iterable, Mapping, Sequence
lazy from pathlib import Path
lazy from types import CodeType

import pytest
from std.collections import FrozenList, FrozenOrderedDict

from librarian.shell.interfaces.recorder import start_recording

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


@final
class Saved:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.ran: FrozenOrderedDict[str, FrozenList[str]] = FrozenOrderedDict()
        self.opened: FrozenOrderedDict[str, FrozenList[str]] = (
            FrozenOrderedDict()
        )

    def _name(self, path: Path) -> str | None:
        return (
            str(path.relative_to(self.root))
            if path.is_relative_to(self.root)
            else None
        )

    def __call__(
        self,
        ran: Mapping[Path, Sequence[CodeType]],
        opened: Mapping[Path, Iterable[Path]],
    ) -> None:
        self.ran = FrozenOrderedDict(
            (test.name, self._codes(codes)) for test, codes in ran.items()
        )
        self.opened = FrozenOrderedDict(
            (test.name, FrozenList(map(str, paths)))
            for test, paths in opened.items()
        )

    def _codes(self, codes: Sequence[CodeType]) -> FrozenList[str]:
        return FrozenList(
            f"{name}:{code.co_name}"
            for code in codes
            if (name := self._name(Path(code.co_filename))) is not None
        )


def _recording(saved: Saved) -> Callable[[pytest.Config], None]:
    def configure(config: pytest.Config) -> None:
        start_recording(config, save=saved)

    return configure


def _run(pytester: pytest.Pytester, test: str) -> Saved:
    _ = pytester.makepyfile(calc=SOURCE, test_calc=test)
    _ = (pytester.path / "data.json").write_text("1", encoding="utf-8")
    saved = Saved(pytester.path)
    found = pytester.runpytest_inprocess(
        "test_calc.py",
        plugins=(SimpleNamespace(pytest_configure=_recording(saved)),),
    )
    found.assert_outcomes(passed=1)
    return saved


def test_a_test_file_records_the_code_it_ran_with_its_fixtures(
    pytester: pytest.Pytester,
) -> None:
    saved = _run(pytester, TEST)
    assert saved.ran == FrozenOrderedDict((
        (
            "test_calc.py",
            FrozenList((
                "test_calc.py:<module>",
                "calc.py:<module>",
                "calc.py:Box",
                "test_calc.py:value",
                "test_calc.py:test_double",
                "calc.py:double",
                "test_calc.py:value",
            )),
        ),
    ))


def test_a_test_file_records_the_files_it_opened(
    pytester: pytest.Pytester,
) -> None:
    opened = _run(pytester, TEST).opened.get("test_calc.py", FrozenList())
    assert str(pytester.path / "data.json") in opened


def test_a_test_file_records_only_what_it_ran(
    pytester: pytest.Pytester,
) -> None:
    assert _run(pytester, UNCALLED).ran == FrozenOrderedDict((
        (
            "test_calc.py",
            FrozenList(("test_calc.py:<module>", "test_calc.py:test_nothing")),
        ),
    ))
