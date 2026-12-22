from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.digests import Digest
from librarian.core.symbols import Function, Position, Span, SymbolId
from tests.support import symbol
from tools.measure.program import (
    Miss,
    Report,
    Row,
    Run,
    body_of,
    defined_at,
    file_row,
    new_misses,
    node_symbol,
    row,
)

NO_DIGEST: Final = Digest("")


def _function(text: str, start: int, name: int, end: int) -> Function:
    return Function(
        id=symbol(text),
        parent=None,
        span=Span(
            start=Position(line=start, column=0),
            end=Position(line=end, column=0),
        ),
        name_at=Position(line=name, column=4),
        signature=NO_DIGEST,
        body=NO_DIGEST,
    )


OUTER: Final = _function("src/a.py::outer", 3, 4, 12)
INNER: Final = _function("src/a.py::outer.inner", 6, 6, 8)
FUNCTIONS: Final = FrozenList((OUTER, INNER))
A: Final = symbol("src/a.py::a")
B: Final = symbol("src/a.py::b")
C: Final = symbol("src/a.py::c")
TEST: Final = symbol("tests/test_a.py::test_a")


def _ids(*symbols: SymbolId) -> FrozenOrderedSet[SymbolId]:
    return FrozenOrderedSet(symbols)


def test_a_body_line_maps_to_the_innermost_function() -> None:
    assert body_of(FUNCTIONS, line=7) == INNER
    assert body_of(FUNCTIONS, line=9) == OUTER


def test_header_lines_belong_to_the_enclosing_body() -> None:
    assert body_of(FUNCTIONS, line=6) == OUTER
    assert body_of(FUNCTIONS, line=4) is None


def test_a_first_line_from_decorator_to_name_finds_the_definition() -> None:
    assert defined_at(FUNCTIONS, line=3) == OUTER
    assert defined_at(FUNCTIONS, line=6) == INNER
    assert defined_at(FUNCTIONS, line=7) is None


def test_a_node_id_names_its_test_without_parameters() -> None:
    assert node_symbol("tests/test_a.py::Case::test_a[1-2]") == symbol(
        "tests/test_a.py::Case.test_a"
    )


def test_the_tally_counts_never_run_and_traces_misses() -> None:
    callers = FrozenOrderedDict(((C, FrozenOrderedSet[str](("src/a.py:5",))),))
    assert row(
        "t", reached=_ids(A, B), executed=_ids(B, C), callers=callers
    ) == Row(
        name="t",
        reached=2,
        executed=2,
        never_run=1,
        misses=FrozenList((
            Miss(function=str(C), called_from=FrozenList(("src/a.py:5",))),
        )),
    )


def test_a_file_row_unions_its_tests_and_leaves_them_out() -> None:
    other = symbol("tests/test_a.py::test_b")
    runs = FrozenList((
        Run(
            test=TEST,
            reached=_ids(A, other),
            executed=_ids(A),
            callers=FrozenOrderedDict(),
        ),
        Run(
            test=other,
            reached=_ids(B),
            executed=_ids(TEST, C),
            callers=FrozenOrderedDict(),
        ),
    ))
    assert file_row(TEST.path, runs=runs) == Row(
        name="tests/test_a.py",
        reached=2,
        executed=2,
        never_run=1,
        misses=FrozenList((Miss(function=str(C), called_from=FrozenList()),)),
    )


def test_compare_lists_only_misses_new_in_the_second_tree() -> None:
    old = Miss(function=str(A), called_from=FrozenList())
    new = Miss(function=str(B), called_from=FrozenList(("src/a.py:2",)))
    before = Report(
        tests=FrozenList((
            Row(
                name="t",
                reached=1,
                executed=1,
                never_run=0,
                misses=FrozenList((old,)),
            ),
        )),
        files=FrozenList(),
    )
    after = Report(
        tests=FrozenList((
            Row(
                name="t",
                reached=1,
                executed=2,
                never_run=0,
                misses=FrozenList((old, new)),
            ),
        )),
        files=FrozenList(),
    )
    assert new_misses(before, after=after) == FrozenList((
        f"test t: {B} <- src/a.py:2",
    ))
