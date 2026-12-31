from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, OrderedMapping

from librarian.core.languages import Grammar
from librarian.core.measures import (
    BUILT_IN,
    LINES,
    TOKENS,
    Counting,
    Counts,
    InvalidQuery,
    Syntax,
    invalid_queries,
    measured,
)
from librarian.core.symbols import SymbolId
from tests.support import entry, source_of, symbol

NO_MEASURES: Final = FrozenOrderedDict[str, Syntax]()
PYTHON: Final = b"""import os  # wiring

LIMIT = 3


def total(items):
    # a comment adds nothing
    if items and LIMIT:
        for item in items:
            print("a b", item)
    return 1 if items else None
"""
RUST: Final = b"""const LIMIT: u8 = 3;

fn total(x: u8) -> u8 {
    // a comment adds nothing
    let y = if x > 1 && x < LIMIT { 2 } else { 3 };
    match y { 1 => g().unwrap(), _ => { for i in 0..3 { h(i)?; } } }
    y
}
"""
SCRIPT: Final = b"""function total(x: number) {
  // a comment adds nothing
  if (x && x > 1) { for (const i of [1, 2]) { g(i); } }
  return x ? 1 : "a b";
}
"""
PYTHON_TOTAL: Final = symbol("a.py::total")
RUST_TOTAL: Final = symbol("a.rs::total")
SCRIPT_TOTAL: Final = symbol("a.ts::total")
UNWRAPS: Final = Syntax(
    queries=FrozenOrderedDict.of({
        Grammar.RUST: """(call_expression function: (field_expression
  field: (field_identifier) @name) (#eq? @name "unwrap")) @count"""
    })
)


def _counted(
    file_name: str,
    *,
    source: bytes,
    measures: OrderedMapping[str, Syntax] = BUILT_IN,
) -> OrderedMapping[SymbolId, Counts]:
    parsed = source_of(file_name, source=source)
    return measured(
        parsed.root, spec=parsed.spec, owners=parsed.owners, measures=measures
    )


def test_python_counts_belong_to_the_innermost_definition() -> None:
    counted = _counted("a.py", source=PYTHON)
    assert entry(counted, PYTHON_TOTAL) == FrozenOrderedDict.of({
        TOKENS: 28,
        LINES: 5,
        "statements": 5,
        "literals": 3,
        "branches": 4,
        "nesting": 1,
    })
    assert entry(counted, symbol("a.py::LIMIT")) == FrozenOrderedDict.of({
        TOKENS: 3,
        LINES: 1,
        "statements": 1,
        "literals": 1,
    })
    assert entry(counted, symbol("a.py::<toplevel>")) == FrozenOrderedDict.of({
        TOKENS: 2,
        LINES: 1,
        "statements": 1,
    })


def test_rust_counts_follow_expressions() -> None:
    counted = _counted("a.rs", source=RUST)
    assert entry(counted, RUST_TOTAL) == FrozenOrderedDict.of({
        TOKENS: 63,
        LINES: 5,
        "statements": 7,
        "literals": 6,
        "branches": 6,
        "nesting": 1,
    })


def test_typescript_counts_follow_statements() -> None:
    counted = _counted("a.ts", source=SCRIPT)
    assert entry(counted, SCRIPT_TOTAL) == FrozenOrderedDict.of({
        TOKENS: 44,
        LINES: 4,
        "statements": 5,
        "literals": 5,
        "branches": 4,
        "nesting": 1,
    })


def test_a_text_literal_is_one_token_and_a_comment_none() -> None:
    counted = _counted(
        "a.py",
        source=b'X = "one two three"  # four five\n',
        measures=NO_MEASURES,
    )
    assert counted == FrozenOrderedDict.of({
        symbol("a.py::X"): FrozenOrderedDict.of({TOKENS: 3, LINES: 1})
    })


def test_a_project_measure_counts_what_its_query_captures() -> None:
    measures = FrozenOrderedDict.of({"unwraps": UNWRAPS})
    counted = _counted("a.rs", source=RUST, measures=measures)
    assert entry(counted, RUST_TOTAL).get("unwraps") == 1
    assert "unwraps" not in _counted(
        "a.py", source=PYTHON, measures=measures
    ).get(PYTHON_TOTAL, FrozenOrderedDict())


def test_nested_counting_adds_the_enclosing_captures() -> None:
    source = b"fn f() { if a { if b { for x in y {} } } if c {} }\n"
    query = "[(if_expression) (for_expression)] @count"
    queries = FrozenOrderedDict.of({Grammar.RUST: query})
    counted = _counted(
        "a.rs",
        source=source,
        measures=FrozenOrderedDict.of({
            "each": Syntax(queries=queries),
            "nested": Syntax(queries=queries, counting=Counting.NESTED),
        }),
    )
    found = entry(counted, symbol("a.rs::f"))
    assert (found.get("each"), found.get("nested")) == (4, 3)


def test_a_node_two_patterns_capture_counts_once() -> None:
    queries = FrozenOrderedDict.of({
        Grammar.PYTHON: "(integer) @count\n(integer) @count"
    })
    counted = _counted(
        "a.py",
        source=b"X = 1\n",
        measures=FrozenOrderedDict.of({"twice": Syntax(queries=queries)}),
    )
    assert entry(counted, symbol("a.py::X")).get("twice") == 1


def test_the_built_in_queries_compile_for_every_grammar() -> None:
    assert not FrozenList(invalid_queries(BUILT_IN))
    assert all(
        sorted(syntax.queries) == sorted(Grammar)
        for syntax in BUILT_IN.values()
    )


def test_an_invalid_query_names_its_measure_and_grammar() -> None:
    broken = Syntax(
        queries=FrozenOrderedDict.of({
            Grammar.RUST: "(no_such_node) @count",
            Grammar.PYTHON: "(integer) @count",
        })
    )
    measures = FrozenOrderedDict.of({"broken": broken})
    match FrozenList(invalid_queries(measures)):
        case [InvalidQuery(measure="broken", grammar=Grammar.RUST) as fault]:
            assert str(fault).startswith(
                "measure broken has no valid rust query: "
            )
            assert "no_such_node" in str(fault)
        case faults:
            raise AssertionError(faults)
