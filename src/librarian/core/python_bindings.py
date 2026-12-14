import ast
from typing import final
lazy from collections.abc import Iterable
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedSet
from std.record import record

from librarian.core.symbols import SymbolKind


@final
@record
class SymbolFact:
    kind: SymbolKind
    file: Path
    module: str
    name: str
    line: int
    column: int
    enum_members: FrozenOrderedSet[str] | None = None


type Site = tuple[int, int, int | None, int | None]


def site(node: ast.expr) -> Site:
    return node.lineno, node.col_offset, node.end_lineno, node.end_col_offset


@final
@record
class ModuleSource:
    module: str
    file: Path
    tree: ast.Module
    standard: bool = False


@final
@record
class Imported:
    module: str
    name: str = ""


@final
@record
class Defined:
    fact: SymbolFact
    node: ast.AST
    expression: ast.expr | None


type Binding = Defined | Imported
type Point = tuple[int, int]


@final
class Scope:
    def __init__(
        self,
        *,
        prefix: str,
        parent: Scope | None = None,
        owner: ast.AST | None = None,
    ) -> None:
        self.prefix = prefix
        self.parent = parent
        self.owner = owner
        self.names: dict[str, FrozenList[tuple[Point, Binding]]] = {}
        self.stars: dict[Point, str] = {}
        self.globals = FrozenOrderedSet[str]()
        self.nonlocals = FrozenOrderedSet[str]()


def point(node: ast.AST) -> Point:
    return getattr(node, "lineno", 0), getattr(node, "col_offset", 0)


def _relative(level: int, name: str, source: ModuleSource) -> str | None:
    if not level:
        return name
    package = source.module.split(".")
    levels = level - int(source.file.stem == "__init__")
    if levels >= len(package):
        return None
    return ".".join((
        *package[: len(package) - levels],
        *((name,) if name else ()),
    ))


def _targets(node: ast.expr) -> Iterable[ast.Name]:
    match node:
        case ast.Name():
            yield node
        case ast.Tuple(elts=elements) | ast.List(elts=elements):
            for element in elements:
                yield from _targets(element)
        case ast.Starred(value=value):
            yield from _targets(value)


def _exports(node: ast.AST) -> FrozenOrderedSet[str] | None:
    match node:
        case ast.Assign(value=ast.List(elts=values) | ast.Tuple(elts=values)):
            return FrozenOrderedSet(
                value.value
                for value in values
                if isinstance(value, ast.Constant)
                and isinstance(value.value, str)
            )
        case _:
            return None


@final
class ModuleBindings:
    def __init__(self, source: ModuleSource) -> None:
        self.source = source
        self.module = Scope(prefix="")
        self.scope = self.module
        self.uses: dict[Site, tuple[ast.Name | ast.Attribute, Scope]] = {}
        self.classes: dict[Point, Scope] = {}
        self.exports: FrozenOrderedSet[str] | None = None
        self._visit(source.tree)

    def _visit_children(self, node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            self._visit(child)

    def _visit(self, node: ast.AST) -> None:
        match node:
            case ast.stmt():
                self._statement(node)
            case ast.expr():
                self._expression(node)
            case ast.pattern():
                self._pattern(node)
            case ast.ExceptHandler():
                self._except_handler(node)
            case _:
                self._visit_children(node)

    def _statement(self, node: ast.stmt) -> None:
        match node:
            case ast.FunctionDef() | ast.AsyncFunctionDef():
                self._function(node)
            case ast.ClassDef():
                self._class_def(node)
            case ast.TypeAlias():
                self._type_alias(node)
            case ast.Import():
                self._import(node)
            case ast.ImportFrom():
                self._import_from(node)
            case ast.Assign(targets=targets):
                self._assign(targets, node)
            case ast.AnnAssign(target=target):
                self._assign((target,), node)
            case ast.Global() | ast.Nonlocal():
                self._directive(node)
            case _:
                self._visit_children(node)

    def _expression(self, node: ast.expr) -> None:
        match node:
            case ast.Name():
                self._name(node)
            case ast.Attribute():
                self._attribute(node)
            case ast.Lambda():
                self._lambda(node)
            case (
                ast.ListComp(elt=element)
                | ast.SetComp(elt=element)
                | ast.GeneratorExp(elt=element)
            ):
                self._comprehension(node, (element,))
            case ast.DictComp(key=key, value=value):
                self._comprehension(node, (key, value))
            case _:
                self._visit_children(node)

    def _pattern(self, node: ast.pattern) -> None:
        match node:
            case ast.MatchAs() | ast.MatchStar():
                name = node.name
            case ast.MatchMapping():
                name = node.rest
            case _:
                name = None
        self._visit_children(node)
        if name is not None:
            self._define(name, node, SymbolKind.CONSTANT)

    def _bind(self, name: str, binding: Binding, *, at: Point) -> None:
        self.scope.names[name] = FrozenList((
            *self.scope.names.get(name, ()),
            (at, binding),
        ))

    def _define(
        self,
        name: str,
        node: ast.AST,
        kind: SymbolKind,
        *,
        at: Point | None = None,
        expression: ast.expr | None = None,
    ) -> None:
        line, column = point(node)
        self._bind(
            name,
            Defined(
                fact=SymbolFact(
                    kind=kind,
                    file=self.source.file,
                    module=self.source.module,
                    name=f"{self.scope.prefix}{name}",
                    line=line,
                    column=column,
                ),
                node=node,
                expression=expression,
            ),
            at=point(node) if at is None else at,
        )

    def _inside(self, node: ast.AST, name: str) -> Scope:
        parent = self.scope
        if isinstance(parent.owner, ast.ClassDef):
            parent = parent.parent
        return Scope(
            prefix=f"{self.scope.prefix}{name}.", parent=parent, owner=node
        )

    def _parameters(self, parameters: Iterable[ast.type_param]) -> None:
        for parameter in parameters:
            if isinstance(
                parameter, (ast.TypeVar, ast.ParamSpec, ast.TypeVarTuple)
            ):
                self._define(
                    parameter.name,
                    parameter,
                    SymbolKind.TYPE_PARAMETER,
                    at=(0, 0),
                )

    def _argument(self, node: ast.arg) -> None:
        self._define(node.arg, node, SymbolKind.CONSTANT, at=(0, 0))

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self._define(node.name, node, SymbolKind.FUNCTION)
        for expr in (
            *node.decorator_list,
            *node.args.defaults,
            *node.args.kw_defaults,
        ):
            if expr is not None:
                self._visit(expr)
        outer = self.scope
        self.scope = self._inside(node, node.name)
        self._parameters(node.type_params)
        for argument in (
            *node.args.posonlyargs,
            *node.args.args,
            *node.args.kwonlyargs,
            node.args.vararg,
            node.args.kwarg,
        ):
            if argument is not None:
                if argument.annotation is not None:
                    self._visit(argument.annotation)
                self._argument(argument)
        if node.returns is not None:
            self._visit(node.returns)
        for statement in node.body:
            self._visit(statement)
        self.scope = outer

    def _class_def(self, node: ast.ClassDef) -> None:
        self._define(node.name, node, SymbolKind.CLASS)
        outer = self.scope
        self.scope = self._inside(node, node.name)
        scoped = self.scope
        self.classes[point(node)] = scoped
        self._parameters(node.type_params)
        for base in (*node.bases, *node.keywords):
            self._visit(base)
        self.scope = outer
        for decorator in node.decorator_list:
            self._visit(decorator)
        self.scope = scoped
        for statement in node.body:
            self._visit(statement)
        self.scope = outer

    def _type_alias(self, node: ast.TypeAlias) -> None:
        if isinstance(node.name, ast.Name):
            self._define(node.name.id, node.name, SymbolKind.ALIAS)
            outer = self.scope
            self.scope = self._inside(node, node.name.id)
            self._parameters(node.type_params)
            self._visit(node.value)
            self.scope = outer

    def _import(self, node: ast.Import) -> None:
        for imported in node.names:
            root, _, _ = imported.name.partition(".")
            name = imported.asname or root
            module = imported.name if imported.asname else root
            self._bind(name, Imported(module=module), at=point(node))

    def _import_from(self, node: ast.ImportFrom) -> None:
        if (
            module := _relative(node.level, node.module or "", self.source)
        ) is None:
            return
        for imported in node.names:
            if imported.name == "*":
                self.scope.stars[point(node)] = module
            else:
                self._bind(
                    imported.asname or imported.name,
                    Imported(module=module, name=imported.name),
                    at=point(node),
                )

    def _name(self, node: ast.Name) -> None:
        match node.ctx:
            case ast.Load():
                self.uses[site(node)] = node, self.scope
            case ast.Store() | ast.Del():
                self._define(node.id, node, SymbolKind.CONSTANT)

    def _attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.ctx, ast.Load):
            self.uses[site(node)] = node, self.scope
        self._visit(node.value)

    def _assign(
        self, targets: Iterable[ast.expr], node: ast.Assign | ast.AnnAssign
    ) -> None:
        if node.value is not None:
            self._visit(node.value)
        annotation = (
            node.annotation if isinstance(node, ast.AnnAssign) else None
        )
        if annotation is not None:
            self._visit(annotation)
        for target in targets:
            for name in _targets(target):
                if name.id == "__all__" and self.scope is self.module:
                    self.exports = _exports(node)
                kind = SymbolKind.CONSTANT
                expression = (
                    node.value if isinstance(target, ast.Name) else None
                )
                self._define(
                    name.id,
                    name,
                    kind,
                    expression=expression,
                    at=(
                        node.end_lineno or node.lineno,
                        node.end_col_offset or node.col_offset,
                    ),
                )
            if isinstance(target, (ast.Attribute, ast.Subscript)):
                self._visit(target)

    def _directive(self, node: ast.Global | ast.Nonlocal) -> None:
        names = FrozenOrderedSet(node.names)
        if isinstance(node, ast.Global):
            self.scope.globals |= names
        else:
            self.scope.nonlocals |= names

    def _except_handler(self, node: ast.ExceptHandler) -> None:
        if node.type is not None:
            self._visit(node.type)
        if node.name is not None:
            self._define(node.name, node, SymbolKind.CONSTANT)
        for statement in node.body:
            self._visit(statement)

    def _lambda(self, node: ast.Lambda) -> None:
        for value in (*node.args.defaults, *node.args.kw_defaults):
            if value is not None:
                self._visit(value)
        outer = self.scope
        self.scope = self._inside(node, "<lambda>")
        for argument in (
            *node.args.posonlyargs,
            *node.args.args,
            *node.args.kwonlyargs,
            node.args.vararg,
            node.args.kwarg,
        ):
            if argument is not None:
                self._argument(argument)
        self._visit(node.body)
        self.scope = outer

    def _comprehension(
        self,
        node: ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp,
        elements: Iterable[ast.expr],
    ) -> None:
        outer = self.scope
        scoped = self._inside(node, "<comprehension>")
        for generator in node.generators:
            self._visit(generator.iter)
            self.scope = scoped
            for name in _targets(generator.target):
                self._define(name.id, name, SymbolKind.CONSTANT, at=(0, 0))
            for condition in generator.ifs:
                self._visit(condition)
        for element in elements:
            self._visit(element)
        self.scope = outer


def enum_members(scope: Scope) -> FrozenOrderedSet[str]:
    return FrozenOrderedSet(
        name
        for name, values in scope.names.items()
        if not name.startswith("__")
        and not (name.startswith("_") and name.endswith("_"))
        and name not in scope.nonlocals
        and name not in scope.globals
        and any(
            isinstance(binding, Defined)
            and binding.fact.kind is SymbolKind.CONSTANT
            and binding.expression is not None
            for _, binding in values
        )
    )
