from enum import Enum, StrEnum, auto
from itertools import chain, islice
from typing import Final, final
lazy from collections.abc import Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
    OrderedSet,
)
from std.consumers import grouped, related
from std.record import amend, record, to
from tree_sitter import Node

from librarian.core.collection import (
    DEFAULT_DISCOVERY,
    CollectionGlob,
    PytestDiscovery,
    collected_name,
)
from librarian.core.edges import Edge, EdgeKind, Evidence, of_kinds
from librarian.core.imports import (
    WHOLE_MODULE,
    Anchor,
    ImportedPath,
    module_files,
    python_targets,
)
from librarian.core.languages import (
    PYTHON,
    parser_for,
    preorder,
    python_parameters,
    text,
)
from librarian.core.packages import NO_PACKAGES, PackageGraph
from librarian.core.selection import CONFTESTS, conftests, modules_of
from librarian.core.symbols import (
    TOPLEVEL,
    Class,
    Function,
    Name,
    Position,
    QualName,
    SymbolId,
    start_of,
)
from librarian.core.tree import (
    File,
    FileTree,
    RepoPath,
    classify,
    normalized,
    parse_path,
)
lazy from librarian.core.symbols import ParsedSource, Symbol

FIXTURE_DECORATORS: Final = FrozenOrderedSet("pytest.fixture", "fixture")
USEFIXTURES: Final = FrozenOrderedSet(
    "pytest.mark.usefixtures", "mark.usefixtures"
)
COLLECTIONS: Final = FrozenOrderedSet("list", "tuple", "set")
MODULE_MARKS: Final = "pytestmark"
HOOK: Final = "pytest_"
PLUGINS: Final = "pytest_plugins"
DECORATED: Final = "decorated_definition"


@final
@record
class Fixture:
    id: SymbolId
    name: str


class RequestKind(StrEnum):
    LOOKUP = auto()
    MEMBER = auto()
    BASE = auto()
    APPLIED = auto()
    PLUGIN = auto()
    HOOK = auto()


@final
@record
class FixtureRequest:
    requester: SymbolId
    name: str
    kind: RequestKind = RequestKind.LOOKUP


@final
@record
class FixtureSites:
    fixtures: FrozenList[Fixture]
    requests: FrozenList[FixtureRequest]

    def module_lookups(self) -> Iterator[FixtureRequest]:
        sites = self.requests ^ grouped(by=_kind)
        return (
            request
            for request in sites.get(RequestKind.LOOKUP, NO_REQUESTS)
            if request.requester.qualname == TOPLEVEL
        )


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


NO_INHERITANCE: Final = FrozenList[Edge]()
NO_CLASSES: Final = FrozenOrderedSet[SymbolId]()
NO_PLUGINS: Final = FrozenOrderedSet[RepoPath]()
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
            return FrozenList.of(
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
    return FrozenList.of(
        arguments.named_children if arguments is not None else ()
    )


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
    return FrozenOrderedDict.of_pairs(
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
    return FrozenList.of(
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


def _definitions(
    nodes: OrderedSequence[Node],
    *,
    named: OrderedMapping[Position, Function | Class],
) -> Iterator[tuple[Node, Symbol]]:
    return (
        (node, found)
        for node in nodes
        if (found := _named(node, named=named)) is not None
    )


def _named(
    node: Node,
    *,
    named: OrderedMapping[Position, Function | Class],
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


def _module_marks(root: Node) -> OrderedSequence[str]:
    return _marked(
        FrozenList.of(
            node
            for marks in _assigned(root, name=MODULE_MARKS)
            for node in preorder(marks)
        )
    )


def _assignment(statement: Node, *, name: str) -> Node | None:
    if statement.type != "expression_statement":
        return None
    match statement.named_children:
        case [Node(type="assignment") as assignment]:
            left = assignment.child_by_field_name("left")
            if left is None or text(left) != name:
                return None
            return assignment.child_by_field_name("right")
        case _:
            return None


def _assigned(root: Node, *, name: str) -> Iterator[Node]:
    return (
        value
        for statement in root.named_children
        if (value := _assignment(statement, name=name)) is not None
    )


def _strings(value: Node) -> Iterator[str]:
    for child in (
        value.named_children if value.type in COLLECTIONS else (value,)
    ):
        if found := _string(child):
            yield found


@final
@record
class CollectIgnore:
    paths: FrozenList[RepoPath]
    patterns: FrozenList[CollectionGlob]


def collect_ignore(source: bytes, *, directory: RepoPath) -> CollectIgnore:
    root = parser_for(PYTHON.grammar).parse(source).root_node
    ignored = (
        normalized(f"{directory}/{found}")
        for node in _assigned(root, name="collect_ignore")
        for found in _strings(node)
    )
    return CollectIgnore(
        paths=FrozenList.of(
            path
            for name in ignored
            if isinstance(path := parse_path(name), RepoPath)
        ),
        patterns=FrozenList.of(
            CollectionGlob(normalized(f"{directory}/{found}"))
            for node in _assigned(root, name="collect_ignore_glob")
            for found in _strings(node)
        ),
    )


def _applied(
    declared: OrderedSequence[Declared],
    *,
    scope: SymbolId,
    marks: OrderedSequence[str],
) -> FrozenList[str]:
    return FrozenList(
        *marks,
        *(
            each.fixture.name
            for each in declared
            if each.use is FixtureUse.AUTOMATIC and each.scope == scope
        ),
    )


def _class_requests(
    node: Node,
    *,
    scope: SymbolId,
    declared: OrderedSequence[Declared],
) -> Iterator[FixtureRequest]:
    parents = node.child_by_field_name("superclasses")
    if parents is not None:
        for base in parents.named_children:
            if base.type == "identifier":
                yield FixtureRequest(
                    requester=scope, name=text(base), kind=RequestKind.BASE
                )
    marks = _marked(_decorations(node))
    for name in _applied(declared, scope=scope, marks=marks):
        yield FixtureRequest(
            requester=scope, name=name, kind=RequestKind.APPLIED
        )


def _requests(function: FunctionSyntax) -> Iterator[FixtureRequest]:
    symbol = function.symbol
    decorators = _decorations(function.node)
    parameters = python_parameters(function.node)
    bound = symbol.parent is not None and not any(
        _callee(expression) == "staticmethod" for expression in decorators
    )
    arguments = islice(parameters, 1, None) if bound else parameters
    names = FrozenList(*arguments, *_marked(decorators))
    for name in names:
        yield FixtureRequest(requester=symbol.id, name=name)
    if not names and symbol.parent is not None:
        yield FixtureRequest(
            requester=symbol.id,
            name=symbol.parent.name,
            kind=RequestKind.MEMBER,
        )


def fixture_sites(parsed: ParsedSource) -> FixtureSites:
    if parsed.spec is not PYTHON:
        return NO_SITES
    symbols = parsed.symbols
    named = FrozenOrderedDict.of_pairs(
        (symbol.name_at, symbol)
        for symbol in symbols.values()
        if isinstance(symbol, Function | Class)
    )
    root = parsed.root
    functions = FrozenList.of(
        FunctionSyntax(symbol=found, node=node)
        for node, found in _definitions(parsed.sites.functions, named=named)
        if isinstance(found, Function)
    )
    declared = FrozenList.of(
        _declared(function, decorator=decorator)
        for function in functions
        if (decorator := _fixture_decorator(function.node)) is not None
    )
    defined = FrozenOrderedSet.of(each.fixture.id for each in declared)
    collectable = classify(parsed.path).role.collectable
    hooks = (
        hook
        for hook in (
            each.symbol.id for each in functions if each.symbol.parent is None
        )
        if hook.name.startswith(HOOK) and hook not in defined
    )
    toplevel = SymbolId(path=parsed.path, qualname=TOPLEVEL)
    return FixtureSites(
        fixtures=FrozenList.of(each.fixture for each in declared),
        requests=FrozenList(
            *(
                request
                for function in functions
                if collectable or function.symbol.id in defined
                for request in _requests(function)
            ),
            *(
                request
                for node, found in _definitions(
                    parsed.sites.classes, named=named
                )
                for request in _class_requests(
                    node, scope=found.id, declared=declared
                )
            ),
            *(
                FixtureRequest(
                    requester=toplevel, name=plugin, kind=RequestKind.PLUGIN
                )
                for assignment in _assigned(root, name=PLUGINS)
                for plugin in _strings(assignment)
            ),
            *(
                FixtureRequest(
                    requester=toplevel, name=hook.name, kind=RequestKind.HOOK
                )
                for hook in hooks
            ),
            *(
                FixtureRequest(requester=toplevel, name=name)
                for name in _applied(
                    declared, scope=toplevel, marks=_module_marks(root)
                )
            ),
        ),
    )


def _module(path: RepoPath) -> SymbolId:
    return SymbolId(path=path, qualname=TOPLEVEL)


def _parent(symbol: SymbolId) -> SymbolId:
    names = FrozenList.of(symbol.qualname.parts[:-1])
    return SymbolId(
        path=symbol.path, qualname=QualName(parts=names) if names else TOPLEVEL
    )


type Parents = OrderedMapping[SymbolId, FrozenOrderedSet[SymbolId]]
type Plugins = OrderedMapping[RepoPath, FrozenOrderedSet[RepoPath]]


def _local_base(request: FixtureRequest) -> SymbolId:
    owner = request.requester
    return SymbolId(
        path=owner.path,
        qualname=QualName(
            parts=FrozenList(*owner.qualname.parts[:-1], Name(request.name))
        ),
    )


def _classes(
    symbol: SymbolId,
    *,
    parents: Parents,
    seen: OrderedSet[SymbolId] = NO_CLASSES,
) -> Iterator[SymbolId]:
    if symbol in seen or symbol.qualname == TOPLEVEL:
        return
    yield symbol
    visited = seen | FrozenOrderedSet(symbol)
    for base in parents.get(symbol, ()):
        yield from _classes(base, parents=parents, seen=visited)
    yield from _classes(_parent(symbol), parents=parents, seen=visited)


def _plugins(
    loaders: OrderedSequence[FixtureRequest],
    *,
    tree: FileTree,
    collection: PytestDiscovery,
) -> Plugins:
    if not loaders:
        return FrozenOrderedDict()
    layout = modules_of(tree)
    packages = amend(
        NO_PACKAGES, to(PackageGraph, python_roots=collection.python_roots)
    )
    return (
        (req.requester.path, path)
        for req in loaders
        for file in module_files(req.name, layout=layout, packages=packages)
        if isinstance(path := parse_path(file), RepoPath)
    ) ^ related()


def _loaded(
    path: RepoPath,
    *,
    plugins: Plugins,
    seen: OrderedSet[RepoPath] = NO_PLUGINS,
) -> Iterator[RepoPath]:
    if path in seen:
        return
    yield path
    for plugin in plugins.get(path, ()):
        yield from _loaded(
            plugin, plugins=plugins, seen=seen | FrozenOrderedSet(path)
        )


def _modules(
    path: RepoPath,
    *,
    tree: FileTree,
    plugins: Plugins,
) -> Iterator[SymbolId]:
    file = tree.file(path)
    local = (
        FrozenList(path, *reversed(conftests(file, tree=tree)))
        if isinstance(file, File)
        else FrozenList(path)
    )
    yield from map(_module, local)
    for source in local:
        for plugin in plugins.get(source, ()):
            yield from map(_module, _loaded(plugin, plugins=plugins))


def _use(source: SymbolId, target: SymbolId) -> Edge:
    return Edge(
        src=source,
        dst=target,
        kind=EdgeKind.CALL,
        path=source.path,
        evidence=Evidence.FIXTURE,
    )


@final
@record
class _Scopes:
    parents: FrozenOrderedDict[SymbolId, FrozenOrderedSet[SymbolId]]
    applied: FrozenOrderedDict[SymbolId, FrozenOrderedSet[str]]
    fixtures: FrozenOrderedDict[tuple[SymbolId, str], SymbolId]
    modules: FrozenOrderedDict[RepoPath, FrozenOrderedSet[SymbolId]]

    def uses(
        self,
        source: SymbolId,
        *,
        names: OrderedSet[str],
    ) -> Iterator[Edge]:
        input_classes = _classes(_parent(source), parents=self.parents)
        classes = FrozenOrderedSet.of(input_classes)
        scopes = FrozenList(*classes, *self.modules.get(source.path, ()))
        requested = names | FrozenOrderedSet.of(
            name for scope in classes for name in self.applied.get(scope, ())
        )
        for name in requested:
            for scope in scopes:
                found = self.fixtures.get((scope, name))
                if found is not None and found != source:
                    yield _use(source, found)
                    break


def _hook_edges(
    requests: OrderedSequence[FixtureRequest],
    *,
    tree: FileTree,
    plugins: Plugins,
    collection: PytestDiscovery,
) -> Iterator[Edge]:
    flattened_values = chain.from_iterable(plugins.values())
    registered = FrozenOrderedSet.of(flattened_values)
    for request in requests:
        source = request.requester
        path = source.path
        file = tree.file(path)
        if path not in registered and path.name not in CONFTESTS:
            match file:
                case File() if collection.includes(file):
                    pass
                case _:
                    continue
        yield _use(
            source,
            SymbolId(
                path=path,
                qualname=QualName(parts=FrozenList(Name(request.name))),
            ),
        )


def _kind(request: FixtureRequest) -> RequestKind:
    return request.kind


NO_REQUESTS: Final = FrozenList[FixtureRequest]()
NO_NAMES: Final = FrozenOrderedSet[str]()


def plugin_imports(
    requests: Iterable[FixtureRequest],
) -> Iterator[ImportedPath]:
    plugins = (requests ^ grouped(by=_kind)).get(
        RequestKind.PLUGIN, NO_REQUESTS
    )
    return (
        ImportedPath(
            owner=plugin.requester,
            target=target,
            anchor=Anchor.SOURCES,
            users=WHOLE_MODULE,
        )
        for plugin in plugins
        for target in python_targets(plugin.name)
    )


def _requester(
    source: SymbolId,
    *,
    defined: OrderedSet[SymbolId],
    collection: PytestDiscovery,
) -> bool:
    return (
        source.qualname == TOPLEVEL
        or source in defined
        or collected_name(
            source.name, patterns=collection.for_path(source.path).functions
        )
    )


def fixture_edges(
    requests: OrderedSequence[FixtureRequest],
    *,
    fixtures: OrderedSequence[Fixture],
    tree: FileTree,
    collection: PytestDiscovery = DEFAULT_DISCOVERY,
    inherited: OrderedSequence[Edge] = NO_INHERITANCE,
) -> OrderedSequence[Edge]:
    sites = requests ^ grouped(by=_kind)
    plugins = _plugins(
        sites.get(RequestKind.PLUGIN, NO_REQUESTS),
        tree=tree,
        collection=collection,
    )
    defined = FrozenOrderedSet.of(fixture.id for fixture in fixtures)
    lookups = (
        (req.requester, req.name)
        for req in sites.get(RequestKind.LOOKUP, NO_REQUESTS)
    ) ^ related()
    members = (
        req.requester for req in sites.get(RequestKind.MEMBER, NO_REQUESTS)
    )
    sources = FrozenOrderedSet.of(
        source
        for source in chain(lookups, members)
        if _requester(source, defined=defined, collection=collection)
    )
    bases = of_kinds(inherited, kinds=FrozenList(EdgeKind.IMPLEMENTS))
    parents_by_class = (
        chain(
            ((edge.src, edge.dst) for edge in bases),
            (
                (req.requester, _local_base(req))
                for req in sites.get(RequestKind.BASE, NO_REQUESTS)
            ),
        )
        ^ related()
    )
    scopes = _Scopes(
        parents=FrozenOrderedDict.of(parents_by_class),
        applied=FrozenOrderedDict.of(
            (
                (req.requester, req.name)
                for req in sites.get(RequestKind.APPLIED, NO_REQUESTS)
            )
            ^ related()
        ),
        fixtures=FrozenOrderedDict.of_pairs(
            ((_parent(each.id), each.name), each.id) for each in fixtures
        ),
        modules=FrozenOrderedDict.of_pairs(
            (
                path,
                FrozenOrderedSet.of(_modules(path, tree=tree, plugins=plugins)),
            )
            for path in FrozenOrderedSet.of(source.path for source in sources)
        ),
    )
    return FrozenList(
        *_hook_edges(
            sites.get(RequestKind.HOOK, NO_REQUESTS),
            tree=tree,
            plugins=plugins,
            collection=collection,
        ),
        *(
            _use(_module(path), _module(plugin))
            for path, loaded in plugins.items()
            for plugin in loaded
        ),
        *(
            edge
            for source in sources
            for edge in scopes.uses(source, names=lookups.get(source, NO_NAMES))
        ),
    )
