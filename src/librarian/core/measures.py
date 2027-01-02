from enum import StrEnum, auto
from itertools import accumulate, chain
from typing import Final, assert_never, final, override
lazy from collections.abc import Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
)
from std.consumers import grouped, tallied
from std.record import record
from std.result import Err, catching
from tree_sitter import QueryError
lazy from std.collections import OrderedMapping, OrderedSequence
lazy from tree_sitter import Node, Query

from librarian.core.languages import Grammar, captured, query, tokens
lazy from librarian.core.languages import LanguageSpec
lazy from librarian.core.symbols import DeclarationIndex, SymbolId

TOKENS: Final = "tokens"
LINES: Final = "lines"
COUNTED: Final = "count"


class Counting(StrEnum):
    EACH = auto()
    NESTED = auto()


@final
@record
class Syntax:
    queries: FrozenOrderedDict[Grammar, str]
    counting: Counting = Counting.EACH


@final
@record
class InvalidQuery:
    measure: str
    grammar: Grammar
    reason: str

    @override
    def __str__(self) -> str:
        return f"measure {self.measure} has no valid {self.grammar} query: {self.reason}"


type Counts = FrozenOrderedDict[str, int]
type Measures = OrderedMapping[str, Syntax]

NO_COUNTS: Final[Counts] = FrozenOrderedDict()

_PYTHON_STATEMENTS: Final = """[
  (expression_statement) (return_statement) (assert_statement)
  (raise_statement) (pass_statement) (break_statement) (continue_statement)
  (delete_statement) (global_statement) (nonlocal_statement)
  (import_statement) (import_from_statement) (future_import_statement)
  (type_alias_statement) (if_statement) (for_statement) (while_statement)
  (try_statement) (with_statement) (match_statement) (function_definition)
  (class_definition)
] @count"""
_SCRIPT_STATEMENTS: Final = """[
  (expression_statement) (lexical_declaration) (variable_declaration)
  (return_statement) (throw_statement) (break_statement)
  (continue_statement) (if_statement) (for_statement) (for_in_statement)
  (while_statement) (do_statement) (switch_statement) (try_statement)
  (function_declaration) (class_declaration)
] @count"""
_RUST_STATEMENTS: Final = """[(let_declaration) (expression_statement)] @count
(block (_expression) @count .)"""
_SCRIPT_LITERALS: Final = """[
  (string) (template_string) (number) (true) (false) (null) (regex)
] @count"""
_SCRIPT_BRANCHES: Final = """[
  (if_statement) (for_statement) (for_in_statement) (while_statement)
  (do_statement) (switch_case) (catch_clause) (ternary_expression)
  (binary_expression operator: ["&&" "||" "??"])
] @count"""
_SCRIPT_NESTING: Final = """[
  (if_statement) (for_statement) (for_in_statement) (while_statement)
  (do_statement) (switch_statement) (try_statement) (arrow_function)
  (function_expression)
] @count"""


def _scripted(python: str, *, rust: str, script: str) -> Syntax:
    return Syntax(
        queries=FrozenOrderedDict.of({
            Grammar.PYTHON: python,
            Grammar.RUST: rust,
            Grammar.TYPESCRIPT: script,
            Grammar.TSX: script,
        })
    )


BUILT_IN: Final[FrozenOrderedDict[str, Syntax]] = FrozenOrderedDict.of({
    "statements": _scripted(
        _PYTHON_STATEMENTS, rust=_RUST_STATEMENTS, script=_SCRIPT_STATEMENTS
    ),
    "literals": _scripted(
        "[(string) (integer) (float) (true) (false) (none)] @count",
        rust="""[
  (integer_literal) (float_literal) (string_literal) (raw_string_literal)
  (char_literal) (boolean_literal)
] @count""",
        script=_SCRIPT_LITERALS,
    ),
    "branches": _scripted(
        """[
  (if_statement) (elif_clause) (for_statement) (while_statement)
  (except_clause) (case_clause) (conditional_expression) (boolean_operator)
  (if_clause)
] @count""",
        rust="""[
  (if_expression) (match_arm) (for_expression) (while_expression)
  (loop_expression) (try_expression)
  (binary_expression operator: ["&&" "||"])
] @count""",
        script=_SCRIPT_BRANCHES,
    ),
    "nesting": Syntax(
        queries=_scripted(
            """[
  (if_statement) (for_statement) (while_statement) (try_statement)
  (match_statement) (with_statement) (lambda)
] @count""",
            rust="""[
  (if_expression) (match_expression) (for_expression) (while_expression)
  (loop_expression) (closure_expression)
] @count""",
            script=_SCRIPT_NESTING,
        ).queries,
        counting=Counting.NESTED,
    ),
})


@catching(QueryError)
def _checked(grammar: Grammar, text: str) -> Query:
    return query(grammar, text)


def invalid_queries(measures: Measures) -> Iterator[InvalidQuery]:
    for name, syntax in measures.items():
        for grammar, text in syntax.queries.items():
            match _checked(grammar, text):
                case Err(error=error):
                    yield InvalidQuery(
                        measure=name, grammar=grammar, reason=str(error)
                    )
                case _:
                    pass


type _Entered = tuple[Node | None, FrozenList[int]]

OUTSIDE: Final[_Entered] = (None, FrozenList())


def _entered(before: _Entered, node: Node) -> _Entered:
    _, ends = before
    inside = (end for end in ends if end > node.start_byte)
    return node, FrozenList(*inside, node.end_byte)


def _amounts(
    nodes: OrderedSequence[Node],
    *,
    counting: Counting,
) -> Iterator[tuple[Node, int]]:
    match counting:
        case Counting.EACH:
            yield from ((node, 1) for node in nodes)
        case Counting.NESTED:
            yield from (
                (node, len(ends) - 1)
                for node, ends in accumulate(nodes, _entered, initial=OUTSIDE)
                if node is not None
            )
        case _:
            assert_never(counting)


def _owner(pair: tuple[SymbolId, int]) -> SymbolId:
    owner, _ = pair
    return owner


def _summed(
    owned: Iterable[tuple[SymbolId, int]],
) -> Iterator[tuple[SymbolId, int]]:
    by_owner = owned ^ grouped(by=_owner)
    yield from (
        (owner, total)
        for owner, amounts in by_owner.items()
        if (total := sum(amount for _, amount in amounts))
    )


def _queried(
    syntax: Syntax,
    *,
    root: Node,
    spec: LanguageSpec,
    owners: DeclarationIndex,
) -> Iterator[tuple[SymbolId, int]]:
    match syntax.queries.get(spec.grammar):
        case None:
            return
        case text:
            found = query(spec.grammar, text)
    nodes = captured(root, found=found, name=COUNTED)
    yield from _summed(
        (owners.owner(node), amount)
        for node, amount in _amounts(nodes, counting=syntax.counting)
    )


def _written(
    root: Node,
    *,
    spec: LanguageSpec,
    owners: DeclarationIndex,
) -> Iterator[tuple[str, OrderedMapping[SymbolId, int]]]:
    placed = FrozenList.of(
        (owners.owner(token), token.start_point.row)
        for token in tokens(root, spec=spec)
    )
    yield TOKENS, ((owner for owner, _ in placed) ^ tallied())
    yield (
        LINES,
        ((owner for owner, _ in FrozenOrderedSet.of(placed)) ^ tallied()),
    )


def measured(
    root: Node,
    *,
    spec: LanguageSpec,
    owners: DeclarationIndex,
    measures: Measures,
) -> OrderedMapping[SymbolId, Counts]:
    queried = (
        (name, FrozenOrderedDict.of_pairs(found))
        for name, syntax in measures.items()
        if (found := _queried(syntax, root=root, spec=spec, owners=owners))
    )
    written = _written(root, spec=spec, owners=owners)
    columns = FrozenList.of(chain(written, queried))
    symbols = FrozenOrderedSet.of(
        symbol for _, column in columns for symbol in column
    )
    return FrozenOrderedDict.of_pairs(
        (
            symbol,
            FrozenOrderedDict.of_pairs(
                (name, amount)
                for name, column in columns
                if (amount := column.get(symbol))
            ),
        )
        for symbol in sorted(symbols)
    )
