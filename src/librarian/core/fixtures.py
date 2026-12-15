from enum import Enum, auto
from typing import Final, final
lazy from collections.abc import Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.record import record
from tree_sitter import Node

from librarian.core.edges import Edge, EdgeKind, Evidence
from librarian.core.languages import PYTHON, preorder, text
from librarian.core.selection import CONFTESTS, conftests
from librarian.core.symbols import (
    TOPLEVEL,
    Class,
    Function,
    Position,
    SymbolId,
    start_of,
)
from librarian.core.tree import File, FileTree, NotAFile, RepoPath, Untracked
lazy from librarian.core.symbols import ParsedSource, Symbol

FIXTURE_DECORATORS: Final = FrozenOrderedSet(("pytest.fixture", "fixture"))
USEFIXTURES: Final = FrozenOrderedSet((
    "pytest.mark.usefixtures",
    "mark.usefixtures",
))
MODULE_MARKS: Final = "pytestmark"
HOOK: Final = "pytest_"
TEST_FUNCTION: Final = "test"
FUNCTION: Final = "function_definition"
CLASS: Final = "class_definition"
DECORATED: Final = "decorated_definition"
NAMED_PARAMETERS: Final = FrozenOrderedSet((
    "default_parameter",
    "typed_default_parameter",
))


@final
@record
class Fixture:
    id: SymbolId
    name: str


@final
@record
class FixtureRequest:
    requester: SymbolId
    name: str


@final
@record
class FixtureSites:
    fixtures: FrozenList[Fixture]
    requests: FrozenList[FixtureRequest]


@final
class FunctionSyntax:
    def __init__(self, *, symbol: Function, node: Node) -> None:
        self.symbol = symbol
        self.node = node


class FixtureUse(Enum):
    REQUESTED = auto()
    AUTOMATIC = auto()


@final
@record
class Declared:
    fixture: Fixture
    scope: SymbolId
    use: FixtureUse


NO_SITES: Final = FixtureSites(fixtures=FrozenList(), requests=FrozenList())


def _expression(decorator: Node) -> Node | None:
    match decorator.named_children:
        case [expression, *_]:
            return expression
        case _:
            return None


def _decorations(definition: Node) -> OrderedSequence[Node]:
    match definition.parent:
        case Node(type=kind) as parent if kind == DECORATED:
            return FrozenList(
                expression
                for child in parent.named_children
                if child.type == "decorator"
                and (expression := _expression(child)) is not None
            )
        case _:
            return FrozenList()


def _callee(expression: Node) -> str:
    match expression:
        case Node(type="call"):
            callee = expression.child_by_field_name("function")
            return text(callee) if callee is not None else ""
        case _:
            return text(expression)


def _arguments(expression: Node) -> FrozenList[Node]:
    arguments = (
        expression.child_by_field_name("arguments")
        if expression.type == "call"
        else None
    )
    return FrozenList(arguments.named_children if arguments is not None else ())


def _keyword(argument: Node) -> tuple[str, Node] | None:
    if argument.type != "keyword_argument":
        return None
    match (
        argument.child_by_field_name("name"),
        argument.child_by_field_name("value"),
    ):
        case (Node() as name, Node() as value):
            return text(name), value
        case _:
            return None


def _keywords(expression: Node) -> OrderedMapping[str, Node]:
    return FrozenOrderedDict(
        found
        for argument in _arguments(expression)
        if (found := _keyword(argument)) is not None
    )


def _string(node: Node | None) -> str | None:
    match node:
        case Node(type="string"):
            return "".join(
                text(part)
                for part in node.named_children
                if part.type == "string_content"
            )
        case _:
            return None


def _marked(expressions: OrderedSequence[Node]) -> OrderedSequence[str]:
    return FrozenList(
        name
        for expression in expressions
        if _callee(expression) in USEFIXTURES
        for argument in _arguments(expression)
        if (name := _string(argument)) is not None
    )


def _fixture_decorator(function: Node) -> Node | None:
    return next(
        (
            expression
            for expression in _decorations(function)
            if _callee(expression) in FIXTURE_DECORATORS
        ),
        None,
    )


def _parameter_name(parameter: Node) -> str | None:
    match parameter:
        case Node(type="identifier"):
            return text(parameter)
        case Node(type=kind) if kind in NAMED_PARAMETERS:
            name = parameter.child_by_field_name("name")
            return text(name) if name is not None else None
        case Node(type="typed_parameter", named_children=[first, *_]) if (
            first.type == "identifier"
        ):
            return text(first)
        case _:
            return None


def _parameters(function: Node) -> OrderedSequence[str]:
    parameters = function.child_by_field_name("parameters")
    if parameters is None:
        return FrozenList()
    return FrozenList(
        name
        for parameter in parameters.named_children
        if (name := _parameter_name(parameter)) is not None
    )


def _definitions(
    root: Node, *, kind: str, named: OrderedMapping[Position, Function | Class]
) -> Iterator[tuple[Node, Symbol]]:
    return (
        (node, found)
        for node in preorder(root)
        if node.type == kind
        and (found := _named(node, named=named)) is not None
    )


def _named(
    node: Node, *, named: OrderedMapping[Position, Function | Class]
) -> Symbol | None:
    name = node.child_by_field_name("name")
    return named.get(start_of(name)) if name is not None else None


def _scope(function: Function) -> SymbolId:
    return function.parent or SymbolId(path=function.id.path, qualname=TOPLEVEL)


def _declared(function: FunctionSyntax, *, decorator: Node) -> Declared:
    keywords = _keywords(decorator)
    autouse = keywords.get("autouse")
    found = function.symbol
    return Declared(
        fixture=Fixture(
            id=found.id,
            name=_string(keywords.get("name")) or found.id.name,
        ),
        scope=_scope(found),
        use=FixtureUse.AUTOMATIC
        if autouse is not None and text(autouse) == "True"
        else FixtureUse.REQUESTED,
    )


def _is_hook(function: Function) -> bool:
    match function.id.path.parts:
        case [*_, name] if name in CONFTESTS:
            return function.parent is None and function.id.name.startswith(HOOK)
        case _:
            return False


def _module_marks(root: Node) -> OrderedSequence[str]:
    return _marked(
        FrozenList(
            node for marks in _marks_assigned(root) for node in preorder(marks)
        )
    )


def _marks_assigned(root: Node) -> Iterator[Node]:
    return (
        marks
        for statement in root.named_children
        if statement.type == "expression_statement"
        for marks in map(_assigned_marks, statement.named_children)
        if marks is not None
    )


def _assigned_marks(assignment: Node) -> Node | None:
    left = assignment.child_by_field_name("left")
    if (
        assignment.type != "assignment"
        or left is None
        or text(left) != MODULE_MARKS
    ):
        return None
    return assignment.child_by_field_name("right")


def _enclosing(
    scope: SymbolId | None, *, symbols: OrderedMapping[SymbolId, Symbol]
) -> FrozenList[SymbolId]:
    match symbols.get(scope) if scope is not None else None:
        case Class(id=found, parent=parent):
            return FrozenList((found, *_enclosing(parent, symbols=symbols)))
        case _:
            return FrozenList()


def _applied(
    declared: OrderedSequence[Declared],
    *,
    scope: SymbolId,
    marks: OrderedSequence[str],
) -> FrozenList[str]:
    return FrozenList((
        *marks,
        *(
            each.fixture.name
            for each in declared
            if each.use is FixtureUse.AUTOMATIC and each.scope == scope
        ),
    ))


def _requested(
    function: FunctionSyntax,
    *,
    applied: OrderedMapping[SymbolId, FrozenList[str]],
    symbols: OrderedMapping[SymbolId, Symbol],
) -> FrozenList[str]:
    found = function.symbol
    if not found.id.name.startswith(TEST_FUNCTION):
        return FrozenList(
            _parameters(function.node)
            if _fixture_decorator(function.node) is not None
            else ()
        )
    return FrozenList((
        *_parameters(function.node),
        *_marked(_decorations(function.node)),
        *(
            name
            for scope in _enclosing(found.parent, symbols=symbols)
            for name in applied.get(scope, ())
        ),
    ))


def fixture_sites(parsed: ParsedSource) -> FixtureSites:
    if parsed.spec is not PYTHON:
        return NO_SITES
    symbols = parsed.symbols
    named = FrozenOrderedDict(
        (symbol.name_at, symbol)
        for symbol in symbols.values()
        if isinstance(symbol, Function | Class)
    )
    root = parsed.root
    functions = FrozenList(
        FunctionSyntax(symbol=found, node=node)
        for node, found in _definitions(root, kind=FUNCTION, named=named)
        if isinstance(found, Function)
    )
    declared = FrozenList(
        _declared(function, decorator=decorator)
        for function in functions
        if (decorator := _fixture_decorator(function.node)) is not None
    )
    hooks = FrozenList(
        Fixture(id=function.symbol.id, name=function.symbol.id.name)
        for function in functions
        if _is_hook(function.symbol)
    )
    toplevel = SymbolId(path=parsed.path, qualname=TOPLEVEL)
    applied = FrozenOrderedDict(
        (
            found.id,
            _applied(
                declared, scope=found.id, marks=_marked(_decorations(node))
            ),
        )
        for node, found in _definitions(root, kind=CLASS, named=named)
    )
    return FixtureSites(
        fixtures=FrozenList((*(each.fixture for each in declared), *hooks)),
        requests=FrozenList((
            *(
                FixtureRequest(requester=function.symbol.id, name=name)
                for function in functions
                for name in _requested(
                    function, applied=applied, symbols=symbols
                )
            ),
            *(
                FixtureRequest(requester=toplevel, name=name)
                for name in (
                    *_applied(
                        declared, scope=toplevel, marks=_module_marks(root)
                    ),
                    *(hook.name for hook in hooks),
                )
            ),
        )),
    )


def _resolution(
    file: File | Untracked | NotAFile, *, tree: FileTree
) -> FrozenList[RepoPath]:
    match file:
        case File():
            return FrozenList((
                file.path,
                *reversed(conftests(file, tree=tree)),
            ))
        case _:
            return FrozenList((file.path,))


def _resolved(
    request: FixtureRequest,
    *,
    defined: OrderedMapping[tuple[RepoPath, str], SymbolId],
    tree: FileTree,
) -> SymbolId | None:
    return next(
        (
            found
            for module in _resolution(
                tree.file(request.requester.path), tree=tree
            )
            if (found := defined.get((module, request.name))) is not None
            and found != request.requester
        ),
        None,
    )


def fixture_edges(
    requests: OrderedSequence[FixtureRequest],
    *,
    fixtures: OrderedSequence[Fixture],
    tree: FileTree,
) -> OrderedSequence[Edge]:
    defined = FrozenOrderedDict(
        ((fixture.id.path, fixture.name), fixture.id) for fixture in fixtures
    )
    return FrozenList(
        Edge(
            src=request.requester,
            dst=fixture,
            kind=EdgeKind.CALL,
            path=request.requester.path,
            evidence=Evidence.FIXTURE,
        )
        for request in requests
        if (fixture := _resolved(request, defined=defined, tree=tree))
        is not None
    )
