from enum import StrEnum, auto
from itertools import chain
from typing import Final, assert_never, final
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
from tree_sitter import Node
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.languages import PYTHON, preorder, text
from librarian.core.names import callee
from librarian.core.symbols import Position, Span, end_of, start_of
lazy from librarian.core.symbols import ParsedSource

SPREAD_ARGUMENTS: Final = FrozenOrderedSet(
    "keyword_argument", "list_splat", "dictionary_splat"
)


class Dunder(StrEnum):
    INIT = auto()
    POST_INIT = auto()
    STR = auto()
    REPR = auto()

    @property
    def descriptor(self) -> str:
        return f"__{self.value}__()."


CONSTRUCTION_DUNDERS: Final = FrozenList(Dunder.INIT, Dunder.POST_INIT)


class Rendering(StrEnum):
    STR = auto()
    REPR = auto()

    @property
    def lookup(self) -> FrozenList[Dunder]:
        match self:
            case Rendering.STR:
                return FrozenList(Dunder.STR, Dunder.REPR)
            case Rendering.REPR:
                return FrozenList(Dunder.REPR)
            case _:
                assert_never(self)


CONVERTERS: Final = FrozenOrderedDict[str, Rendering](
    ("str", Rendering.STR), ("repr", Rendering.REPR)
)
FORMAT_CONVERSIONS: Final = FrozenOrderedDict[str, Rendering](
    ("!s", Rendering.STR), ("!r", Rendering.REPR), ("!a", Rendering.REPR)
)
SELF_DOCUMENTING: Final = "="
UNBOUND_DECORATORS: Final = FrozenOrderedSet("staticmethod", "classmethod")
PROPERTY_DECORATOR: Final = "property"
CLASS_BOUND_METHODS: Final = FrozenOrderedSet(
    "__new__", "__init_subclass__", "__class_getitem__"
)
UNION_FORMS: Final = FrozenOrderedSet("Optional", "Union")
ANNOTATED: Final = "Annotated"
QUALIFIED_FORMS: Final = FrozenOrderedSet(ANNOTATED, "Final")
BARE_QUALIFIER: Final = "Final"
UNION_OPERATOR: Final = "|"
GENERIC_FORMS: Final = FrozenOrderedSet("generic_type", "subscript")
ITERATIONS: Final = FrozenOrderedSet("for_in_clause", "for_statement")
PASSING: Final = FrozenOrderedSet(
    "iter", "reversed", "sorted", "list", "tuple", "set", "frozenset"
)
NEXT: Final = "next"
FILTER: Final = "filter"
MAP: Final = "map"
GET: Final = "get"
VALUES: Final = "values"
KEYS: Final = "keys"


@final
@record
class Construction:
    callee: Span

    @property
    def at(self) -> Position:
        return self.callee.start


@final
@record
class Named:
    name: Span

    @property
    def at(self) -> Position:
        return self.name.start


@final
@record
class Element:
    iterable: Typed

    @property
    def at(self) -> Position:
        return self.iterable.at


@final
@record
class Lookup:
    mapping: Typed

    @property
    def at(self) -> Position:
        return self.mapping.at


type Typed = Named | Construction | Element | Lookup


@final
@record
class Conversion:
    rendering: Rendering
    receiver: Typed

    @property
    def at(self) -> Position:
        return self.receiver.at


type ImplicitCall = Construction | Conversion


@final
@record
class TypeRef:
    name: Span
    text: str


@final
@record
class Elements:
    form: TypeRef
    arguments: FrozenList[DeclaredType]


@final
@record
class DeclaredType:
    members: FrozenList[TypeRef]
    elements: FrozenList[Elements]
    sources: FrozenList[Typed]


@final
@record
class Declared:
    name: Span
    declared: DeclaredType


@final
@record
class TypeAlias:
    alias: TypeRef
    aliased: DeclaredType
    parameters: FrozenList[str]


@final
@record
class Iteration:
    variable: Span
    element: Typed


@final
@record
class Access:
    receiver: Span
    member: Span


@final
@record
class Dispatch:
    declared: FrozenList[Declared]
    returns: FrozenList[Declared]
    aliases: FrozenList[TypeAlias]
    iterations: FrozenList[Iteration]
    accesses: FrozenList[Access]


def span_of(node: Node) -> Span:
    return Span(start=start_of(node), end=end_of(node))


def _name(expression: Node | None) -> Span | None:
    match expression:
        case Node(type="identifier"):
            return span_of(expression)
        case Node(type="attribute"):
            name = expression.child_by_field_name("attribute")
            return span_of(name) if name is not None else None
        case _:
            return None


def _positional(call: Node) -> OrderedSequence[Node]:
    arguments = call.child_by_field_name("arguments")
    return FrozenList.of(
        argument
        for argument in (arguments.named_children if arguments else ())
        if argument.type not in SPREAD_ARGUMENTS
    )


def _method(call: Node) -> tuple[Node, str] | None:
    match call.child_by_field_name("function"):
        case Node(type="attribute") as function:
            return _owned(function)
        case _:
            return None


def _owned(attribute: Node) -> tuple[Node, str] | None:
    match (
        attribute.child_by_field_name("object"),
        attribute.child_by_field_name("attribute"),
    ):
        case Node() as owner, Node() as name:
            return owner, text(name)
        case _:
            return None


def _builtin(call: Node) -> str:
    match call.child_by_field_name("function"):
        case Node(type="identifier") as function:
            return text(function)
        case _:
            return ""


def _lookup(owner: Node) -> Typed | None:
    found = _receiver(owner)
    return Lookup(mapping=found) if found is not None else None


def _returned_by(call: Node) -> Typed | None:
    match _method(call), _builtin(call), _positional(call):
        case (owner, method), _, _ if method == GET:
            return _lookup(owner)
        case None, builtin, [first, *_] if builtin == NEXT:
            return _element(first)
        case _:
            found = callee(call, spec=PYTHON)
            return (
                Construction(callee=span_of(found))
                if found is not None
                else None
            )


def _receiver(expression: Node | None) -> Typed | None:
    match expression:
        case Node(type="identifier" | "attribute"):
            name = _name(expression)
            return Named(name=name) if name is not None else None
        case Node(type="call"):
            return _returned_by(expression)
        case _:
            return None


def _mapped(function: Node) -> Typed | None:
    name = _name(function)
    return Construction(callee=name) if name is not None else None


def _passed(call: Node) -> Typed | None:
    match _method(call), _builtin(call), _positional(call):
        case (owner, method), _, _ if method == VALUES:
            return _lookup(owner)
        case (owner, method), _, _ if method == KEYS:
            found = _receiver(owner)
            return Element(iterable=found) if found is not None else None
        case None, builtin, [first, *_] if builtin in PASSING:
            return _element(first)
        case None, builtin, [_, second, *_] if builtin == FILTER:
            return _element(second)
        case None, builtin, [function, _, *_] if builtin == MAP:
            return _mapped(function)
        case _:
            return None


def _element(iterable: Node | None) -> Typed | None:
    match iterable:
        case Node(type="call") if (passed := _passed(iterable)) is not None:
            return passed
        case _:
            found = _receiver(iterable)
            return Element(iterable=found) if found is not None else None


def _only_argument(call: Node) -> Node | None:
    arguments = call.child_by_field_name("arguments")
    match arguments.named_children if arguments is not None else ():
        case [only] if only.type not in SPREAD_ARGUMENTS:
            return only
        case _:
            return None


def _conversion(call: Node, *, name: Node) -> Conversion | None:
    rendering = CONVERTERS.get(text(name))
    if rendering is None or call.child_by_field_name("function") != name:
        return None
    receiver = _receiver(_only_argument(call))
    return (
        Conversion(rendering=rendering, receiver=receiver)
        if receiver is not None
        else None
    )


def _call(call: Node) -> FrozenList[ImplicitCall]:
    name = callee(call, spec=PYTHON)
    if name is None:
        return FrozenList()
    conversion = _conversion(call, name=name)
    construction = Construction(callee=span_of(name))
    if conversion is None:
        return FrozenList(construction)
    return FrozenList(construction, conversion)


def _interpolated(interpolation: Node) -> Rendering | None:
    if interpolation.child_by_field_name("format_specifier") is not None:
        return None
    conversion = interpolation.child_by_field_name("type_conversion")
    if conversion is not None:
        return FORMAT_CONVERSIONS.get(text(conversion))
    if any(child.type == SELF_DOCUMENTING for child in interpolation.children):
        return Rendering.REPR
    return Rendering.STR


def _interpolation(interpolation: Node) -> FrozenList[ImplicitCall]:
    match (
        _interpolated(interpolation),
        _receiver(interpolation.child_by_field_name("expression")),
    ):
        case Rendering() as rendering, Named() | Construction() as receiver:
            return FrozenList(
                Conversion(rendering=rendering, receiver=receiver)
            )
        case _:
            return FrozenList()


def _raised(raise_statement: Node) -> OrderedSequence[ImplicitCall]:
    return FrozenList.of(
        Construction(callee=name)
        for expression in raise_statement.named_children
        if (name := _name(expression)) is not None
    )


def _site(node: Node) -> OrderedSequence[ImplicitCall]:
    match node.type:
        case "call":
            return _call(node)
        case "interpolation":
            return _interpolation(node)
        case "raise_statement":
            return _raised(node)
        case form if form in GENERIC_FORMS:
            return _annotated(node)
        case _:
            return FrozenList()


def _called(name: Node) -> bool:
    match name.parent:
        case Node(type="call") as call:
            return call.child_by_field_name("function") == name
        case _:
            return False


def _converter(found: Node) -> Rendering | None:
    if found.type != "identifier" or _called(found):
        return None
    return CONVERTERS.get(text(found))


def _converters(metadata: Iterable[Node]) -> OrderedSet[Rendering]:
    return FrozenOrderedSet.of(
        rendering
        for each in metadata
        for found in preorder(each)
        if (rendering := _converter(found)) is not None
    )


def _annotated(node: Node) -> OrderedSequence[ImplicitCall]:
    form, arguments = _generic(node)
    match _type_ref(form), arguments:
        case TypeRef(text=name), [annotated, *metadata] if name == ANNOTATED:
            return FrozenList.of(
                Conversion(
                    rendering=rendering,
                    receiver=Construction(callee=member.name),
                )
                for rendering in _converters(metadata)
                for member in _declared_type(annotated).members
            )
        case _:
            return FrozenList()


def _type_ref(node: Node | None) -> TypeRef | None:
    match node:
        case Node(type="identifier"):
            return TypeRef(name=span_of(node), text=text(node))
        case Node(type="attribute"):
            return _type_ref(node.child_by_field_name("attribute"))
        case Node(
            type="string",
            named_children=[_, Node(type="string_content") as quoted, _],
        ):
            return TypeRef(name=span_of(quoted), text=text(quoted))
        case _:
            return None


NO_TYPE: Final = DeclaredType(
    members=FrozenList(), elements=FrozenList(), sources=FrozenList()
)


def _joined(types: Iterable[DeclaredType]) -> DeclaredType:
    found = FrozenList.of(types)
    return DeclaredType(
        members=FrozenList.of(
            member for each in found for member in each.members
        ),
        elements=FrozenList.of(
            elements for each in found for elements in each.elements
        ),
        sources=FrozenList.of(
            source for each in found for source in each.sources
        ),
    )


def _generic(node: Node) -> tuple[Node | None, FrozenList[Node]]:
    match node:
        case Node(type="generic_type", named_children=[form, *parameters]):
            return form, FrozenList.of(
                argument
                for parameter in parameters
                if parameter.type == "type_parameter"
                for argument in parameter.named_children
            )
        case _:
            return node.child_by_field_name("value"), FrozenList.of(
                node.children_by_field_name("subscript")
            )


def _generic_type(node: Node) -> DeclaredType:
    form, arguments = _generic(node)
    match _type_ref(form), arguments:
        case TypeRef(text=name), _ if name in UNION_FORMS:
            return _joined(_declared_type(argument) for argument in arguments)
        case TypeRef(text=name), [first, *_] if name in QUALIFIED_FORMS:
            return _declared_type(first)
        case TypeRef() as found, [_, *_]:
            element = Elements(
                form=found,
                arguments=FrozenList.of(map(_declared_type, arguments)),
            )
            return DeclaredType(
                members=FrozenList(),
                elements=FrozenList(element),
                sources=FrozenList(),
            )
        case _:
            return NO_TYPE


def _union(node: Node) -> DeclaredType:
    operator = node.child_by_field_name("operator")
    if operator is None or text(operator) != UNION_OPERATOR:
        return NO_TYPE
    return _joined(
        _declared_type(node.child_by_field_name(side))
        for side in ("left", "right")
    )


def _declared_type(node: Node | None) -> DeclaredType:
    match node:
        case Node(type="type" | "union_type"):
            return _joined(
                _declared_type(child) for child in node.named_children
            )
        case Node(type="binary_operator"):
            return _union(node)
        case Node(type=form) if form in GENERIC_FORMS:
            return _generic_type(node)
        case _:
            found = _type_ref(node)
            if found is None:
                return NO_TYPE
            return DeclaredType(
                members=FrozenList(found),
                elements=FrozenList(),
                sources=FrozenList(),
            )


def _parameter_name(parameter: Node) -> Span | None:
    match parameter:
        case Node(
            type="typed_parameter",
            named_children=[Node(type="identifier") as name, *_],
        ):
            return span_of(name)
        case Node(type="typed_default_parameter"):
            return _name(parameter.child_by_field_name("name"))
        case _:
            return None


def _definition(function: Node) -> Node:
    match function.parent:
        case Node(type="decorated_definition") as decorated:
            return decorated
        case _:
            return function


def _decorators(definition: Node) -> OrderedSequence[str]:
    return FrozenList.of(
        text(expression)
        for decorator in definition.named_children
        if decorator.type == "decorator"
        for expression in decorator.named_children
    )


def _binds_instance(function: Node) -> bool:
    name = function.child_by_field_name("name")
    if name is None or text(name) in CLASS_BOUND_METHODS:
        return False
    decorators = _decorators(_definition(function))
    return UNBOUND_DECORATORS.isdisjoint(decorators)


def _class_name(function: Node) -> Node | None:
    block = _definition(function).parent
    match block.parent if block is not None else None:
        case Node(type="class_definition") as owner:
            return owner.child_by_field_name("name")
        case _:
            return None


def _bound(function: Node) -> Declared | None:
    parameters = function.child_by_field_name("parameters")
    match (
        parameters.named_children if parameters is not None else (),
        _class_name(function),
    ):
        case [Node(type="identifier") as first, *_], Node() as owner if (
            _binds_instance(function)
        ):
            found = TypeRef(name=span_of(owner), text=text(owner))
            return Declared(
                name=span_of(first),
                declared=DeclaredType(
                    members=FrozenList(found),
                    elements=FrozenList(),
                    sources=FrozenList(),
                ),
            )
        case _:
            return None


def _declared_at(
    name: Span | None,
    *,
    annotation: Node | None,
) -> Declared | None:
    return _typed(name, declared=_declared_type(annotation))


def _typed(name: Span | None, *, declared: DeclaredType) -> Declared | None:
    if name is None or declared == NO_TYPE:
        return None
    return Declared(name=name, declared=declared)


def _property(function: Node) -> Declared | None:
    if PROPERTY_DECORATOR not in _decorators(_definition(function)):
        return None
    file_name = _name(function.child_by_field_name("name"))
    return _declared_at(
        file_name,
        annotation=function.child_by_field_name("return_type"),
    )


def _result(value: Node | None) -> DeclaredType:
    match value:
        case Node(type="call") if (found := _returned_by(value)) is not None:
            return DeclaredType(
                members=FrozenList(),
                elements=FrozenList(),
                sources=FrozenList(found),
            )
        case _:
            return NO_TYPE


def _declares_no_type(annotation: Node | None) -> bool:
    match annotation:
        case None:
            return True
        case Node(named_children=[only]):
            found = _type_ref(only)
            return found is not None and found.text == BARE_QUALIFIER
        case _:
            return False


def _assigned(assignment: Node) -> Declared | None:
    annotation = assignment.child_by_field_name("type")
    file_name = _name(assignment.child_by_field_name("left"))
    return _typed(
        file_name,
        declared=_result(assignment.child_by_field_name("right"))
        if _declares_no_type(annotation)
        else _declared_type(annotation),
    )


def _returned(node: Node) -> Declared | None:
    if node.type != "function_definition":
        return None
    file_name = _name(node.child_by_field_name("name"))
    return _declared_at(
        file_name,
        annotation=node.child_by_field_name("return_type"),
    )


def _declared(node: Node) -> FrozenList[Declared | None]:
    match node.type:
        case "function_definition":
            return FrozenList(_bound(node), _property(node))
        case "typed_parameter" | "typed_default_parameter":
            return FrozenList(
                _declared_at(
                    _parameter_name(node),
                    annotation=node.child_by_field_name("type"),
                )
            )
        case "assignment":
            return FrozenList(_assigned(node))
        case _:
            return FrozenList()


def _type_parameter(declared: Node) -> str | None:
    match declared.named_children:
        case [Node(type="identifier") as name, *_]:
            return text(name)
        case _:
            return None


def _parameters(generic: Node) -> Iterator[str]:
    yield from (
        name
        for parameter in generic.named_children
        if parameter.type == "type_parameter"
        for each in parameter.named_children
        if (name := _type_parameter(each)) is not None
    )


def _alias(node: Node) -> TypeAlias | None:
    if node.type != "type_alias_statement":
        return None
    left = node.child_by_field_name("left")
    match left.named_children if left is not None else ():
        case [Node(type="identifier") as name]:
            parameters = FrozenList[str]()
        case [Node(type="generic_type", named_children=[name, *_]) as generic]:
            parameters = FrozenList.of(_parameters(generic))
        case _:
            return None
    aliased = _declared_type(node.child_by_field_name("right"))
    alias = TypeRef(name=span_of(name), text=text(name))
    return (
        TypeAlias(alias=alias, aliased=aliased, parameters=parameters)
        if aliased != NO_TYPE
        else None
    )


def _iteration(node: Node) -> Iteration | None:
    if node.type not in ITERATIONS:
        return None
    match (
        node.child_by_field_name("left"),
        _element(node.child_by_field_name("right")),
    ):
        case Node(type="identifier") as variable, (
            Named() | Construction() | Element() | Lookup()
        ) as element:
            return Iteration(variable=span_of(variable), element=element)
        case _:
            return None


def _access(node: Node) -> Access | None:
    if node.type != "attribute":
        return None
    match (
        _name(node.child_by_field_name("object")),
        node.child_by_field_name("attribute"),
    ):
        case Span() as receiver, Node() as member:
            return Access(receiver=receiver, member=span_of(member))
        case _:
            return None


NO_DISPATCH: Final = Dispatch(
    declared=FrozenList(),
    returns=FrozenList(),
    aliases=FrozenList(),
    iterations=FrozenList(),
    accesses=FrozenList(),
)


@final
@record
class ImplicitFacts:
    calls: FrozenList[ImplicitCall]
    dispatch: Dispatch
    module_names: FrozenList[TypeRef]


def implicit_facts(source: ParsedSource | None) -> ImplicitFacts:
    if source is None or source.spec is not PYTHON:
        return ImplicitFacts(
            calls=FrozenList(), dispatch=NO_DISPATCH, module_names=FrozenList()
        )
    nodes = FrozenList.of(preorder(source.root))
    return ImplicitFacts(
        calls=FrozenList.of(call for node in nodes for call in _site(node)),
        dispatch=_dispatch(nodes),
        module_names=_module_names(source.root),
    )


def _dispatch(nodes: OrderedSequence[Node]) -> Dispatch:
    return Dispatch(
        declared=FrozenList.of(
            found
            for node in nodes
            for found in _declared(node)
            if found is not None
        ),
        returns=FrozenList.of(
            returned
            for node in nodes
            if (returned := _returned(node)) is not None
        ),
        aliases=FrozenList.of(
            alias for node in nodes if (alias := _alias(node)) is not None
        ),
        iterations=FrozenList.of(
            iteration
            for node in nodes
            if (iteration := _iteration(node)) is not None
        ),
        accesses=FrozenList.of(
            access for node in nodes if (access := _access(node)) is not None
        ),
    )


def _imported_name(node: Node | None) -> tuple[str, str] | None:
    match node:
        case Node(type="dotted_name", named_children=[*_, last]):
            return text(last), text(last)
        case Node(type="aliased_import"):
            return _renamed(node)
        case _:
            return None


def _renamed(node: Node) -> tuple[str, str] | None:
    match (
        node.child_by_field_name("alias"),
        _imported_name(node.child_by_field_name("name")),
    ):
        case Node() as alias, (_, original):
            return text(alias), original
        case _:
            return None


def _bound_names(node: Node) -> OrderedSequence[tuple[str, str]]:
    match node.type:
        case "import_from_statement":
            return FrozenList.of(
                found
                for name in node.children_by_field_name("name")
                if (found := _imported_name(name)) is not None
            )
        case "type_alias_statement":
            return FrozenList.of(
                (name, name) for name in map(text, _alias_names(node))
            )
        case _:
            return FrozenList()


def _alias_names(node: Node) -> FrozenList[Node]:
    left = node.child_by_field_name("left")
    match left.named_children if left is not None else ():
        case [Node(type="identifier") as name]:
            return FrozenList(name)
        case [Node(type="generic_type", named_children=[name, *_])]:
            return FrozenList(name)
        case _:
            return FrozenList()


def _module_names(root: Node) -> FrozenList[TypeRef]:
    bound = FrozenOrderedDict.of_pairs(
        pair for node in root.children for pair in _bound_names(node)
    )
    return FrozenList.of(
        chain.from_iterable(
            _named_in(child, bound=bound) for child in root.children
        )
    )


def _named_in(
    node: Node,
    *,
    bound: OrderedMapping[str, str],
) -> OrderedSequence[TypeRef]:
    if node.type in PYTHON.import_types:
        return FrozenList()
    return FrozenList.of(
        TypeRef(name=span_of(found), text=name)
        for found in preorder(node)
        if found.type == "identifier"
        and (name := bound.get(text(found))) is not None
    )
