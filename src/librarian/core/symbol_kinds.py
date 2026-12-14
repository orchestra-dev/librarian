import ast
from dataclasses import replace
from operator import itemgetter
from typing import final
lazy from collections.abc import Callable, Iterable

from std.collections import FrozenList, FrozenOrderedSet

from librarian.core.python_bindings import (
    Binding,
    Defined,
    Imported,
    ModuleBindings,
    ModuleSource,
    Point,
    Scope,
    SymbolFact,
    enum_members,
    point,
    site,
)
from librarian.core.symbols import SymbolKind

type ReadModule = Callable[[str], ModuleSource | None]
type Visit = FrozenOrderedSet[tuple[str, str, bool]]
type Resolved = SymbolFact | Imported
type Candidate = tuple[Point, Binding]


def _visible(at: Point | None, binding: Candidate) -> bool:
    return at is None or binding[0] <= at


def _starred(scope: Scope, name: str, at: Point | None) -> Iterable[Candidate]:
    return (
        (line, Imported(module=module, name=name))
        for line, module in scope.stars.items()
        if at is None or line <= at
    )


@final
class SymbolKinds:
    def __init__(self, source: ModuleSource, *, read: ReadModule) -> None:
        self.source = ModuleBindings(source)
        self.read = read
        self.modules: dict[str, ModuleBindings | None] = {
            source.module: self.source
        }

    def _module(self, name: str) -> ModuleBindings | None:
        if name not in self.modules:
            source = self.read(name)
            self.modules[name] = ModuleBindings(source) if source else None
        return self.modules[name]

    def _exported(self, module: str, name: str) -> bool:
        indexed = self._module(module)
        if indexed is None:
            return False
        if indexed.exports is not None:
            return name in indexed.exports
        return not name.startswith("_")

    def _binding(
        self,
        module: str,
        name: str,
        scope: Scope,
        at: Point | None,
        seen: Visit,
    ) -> tuple[bool, Resolved | None]:
        local = scope.names.get(name, ())
        direct = max(
            (binding for binding in local if _visible(at, binding)),
            key=itemgetter(0),
            default=None,
        )
        for line, star in reversed(FrozenList(_starred(scope, name, at))):
            if direct is not None and direct[0] > line:
                break
            if (
                self._exported(star.module, name)
                and (resolved := self._imported(star, seen)) is not None
            ):
                return True, resolved
        if direct is not None:
            return True, self._bound(direct[1], module, seen)
        return bool(local), None

    def _imported(self, imported: Imported, seen: Visit) -> Resolved | None:
        module, name = imported.module, imported.name
        if not name:
            return imported
        key = (module, name, False)
        if key in seen:
            return None
        seen |= FrozenOrderedSet((key,))
        if (indexed := self._module(module)) is not None:
            declared, fact = self._binding(
                module, name, indexed.module, None, seen
            )
            if declared:
                return fact
        child = f"{module}.{name}"
        if self._module(child) is not None:
            return Imported(module=child)
        return None

    def _bound(
        self, binding: Binding, module: str, seen: Visit
    ) -> Resolved | None:
        match binding:
            case Imported():
                return self._imported(binding, seen)
            case Defined(fact=fact, node=ast.ClassDef(bases=bases) as node):
                indexed = self._module(module)
                scope = (
                    indexed.classes.get(point(node))
                    if indexed is not None
                    else None
                )
                if indexed is None or scope is None:
                    return fact
                key = (module, fact.name, True)
                if (
                    indexed.source.standard
                    and module == "enum"
                    and fact.name == "Enum"
                ) or (
                    key not in seen
                    and any(
                        self._enum_base(
                            base, module, scope, seen | FrozenOrderedSet((key,))
                        )
                        for base in bases
                    )
                ):
                    return replace(fact, enum_members=enum_members(scope))
                return fact
            case Defined(fact=fact):
                return fact

    def _enum_base(
        self, node: ast.expr, module: str, scope: Scope, seen: Visit
    ) -> bool:
        base = self._expr(node, module, scope, seen)
        return isinstance(base, SymbolFact) and base.enum_members is not None

    def _name(
        self, node: ast.Name, module: str, scope: Scope, seen: Visit
    ) -> Resolved | None:
        name = node.id
        outer = scope.parent
        if name in scope.globals:
            indexed = self._module(module)
            if indexed is not None:
                return self._binding(module, name, indexed.module, None, seen)[
                    1
                ]
        if name not in scope.nonlocals:
            local, value = self._binding(module, name, scope, point(node), seen)
            if local and (
                value is not None or not isinstance(scope.owner, ast.ClassDef)
            ):
                return value
        while outer is not None:
            at = (
                None
                if isinstance(
                    scope.owner,
                    (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda),
                )
                else point(node)
            )
            local, value = self._binding(module, name, outer, at, seen)
            if local:
                return value
            outer = outer.parent
        return self._imported(Imported(module="builtins", name=name), seen)

    def _member(
        self, owner: SymbolFact, name: str, seen: Visit
    ) -> Resolved | None:
        indexed = self._module(owner.module)
        if (
            indexed is None
            or (scope := indexed.classes.get((owner.line, owner.column)))
            is None
        ):
            return None
        return self._binding(owner.module, name, scope, None, seen)[1]

    def _expr(
        self, node: ast.expr, module: str, scope: Scope, seen: Visit
    ) -> Resolved | None:
        match node:
            case ast.Name():
                return self._name(node, module, scope, seen)
            case ast.Attribute(value=value, attr=name):
                match self._expr(value, module, scope, seen):
                    case Imported(module=parent):
                        return self._imported(
                            Imported(module=parent, name=name), seen
                        )
                    case SymbolFact(kind=SymbolKind.CLASS) as owner:
                        return self._member(owner, name, seen)
                    case _:
                        return None
            case _:
                return None

    def _fact(
        self, node: ast.Name | ast.Attribute, scope: Scope
    ) -> SymbolFact | None:
        resolved = self._expr(
            node, self.source.source.module, scope, FrozenOrderedSet()
        )
        return resolved if isinstance(resolved, SymbolFact) else None

    def resolve(self, node: ast.expr) -> SymbolFact | None:
        found = self.source.uses.get(site(node))
        return self._fact(*found) if found is not None else None
