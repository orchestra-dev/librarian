from ast import (
    AsyncFunctionDef,
    Attribute,
    Call,
    ClassDef,
    FunctionDef,
    Global,
    Lambda,
    Module,
    Name,
    TypeAlias,
    expr,
)
from dataclasses import replace
from enum import Enum, auto
from functools import cache, partial
from itertools import chain
from typing import Final, assert_never, final
lazy from collections.abc import Callable, Iterable, Iterator

from std.collections import FrozenOrderedSet, OrderedSet
from std.record import record

from librarian.core.python_bindings import (
    Binding,
    ClassBody,
    Declaration,
    Defined,
    EnumMembers,
    Frame,
    Imported,
    ModuleBindings,
    ModuleName,
    ModuleOrigin,
    ModuleSource,
    Point,
    SymbolFact,
    indexed,
    point,
    site,
)
from librarian.core.symbols import SymbolKind
lazy from librarian.core.python_bindings import Directive, Located

TYPE_FACTORIES: Final = FrozenOrderedSet((
    "TypeVar",
    "ParamSpec",
    "TypeVarTuple",
))
TYPE_ALIAS_FORMS: Final = FrozenOrderedSet(("TypeAlias", "_SpecialForm"))
TYPE_MODULES: Final = FrozenOrderedSet(("typing", "typing_extensions"))
DEFERRED: Final = (FunctionDef, AsyncFunctionDef, Lambda)
type ReadModule = Callable[[str], ModuleSource | None]
type Visited = FrozenOrderedSet[Imported | SymbolFact]
type Resolved = SymbolFact | Imported


@final
@record
class _Found:
    value: Resolved | None


def _position(declaration: Declaration) -> Point:
    return declaration.at


def _available(
    declarations: Iterable[Declaration],
    *,
    at: Point | None,
) -> Iterator[Declaration]:
    return (
        declaration
        for declaration in declarations
        if at is None or declaration.at <= at
    )


def _resolved_module(name: str, *, read: ReadModule) -> ModuleBindings | None:
    source = read(name)
    return indexed(source) if source is not None else None


def _member_name(name: str) -> bool:
    return not (
        name.startswith("__") or (name.startswith("_") and name.endswith("_"))
    )


def _assigned(declaration: Declaration) -> bool:
    match declaration.binding:
        case Defined(value=value):
            return value is not None
        case _:
            return False


def _enum_names(index: ModuleBindings, body: ClassBody) -> OrderedSet[str]:
    return FrozenOrderedSet(
        name
        for name, declarations in index.names(body.frame).items()
        if _member_name(name) and any(map(_assigned, declarations))
    )


def _contains(fact: Resolved | None, names: Iterable[str]) -> bool:
    return (
        isinstance(fact, SymbolFact)
        and fact.module in TYPE_MODULES
        and fact.name in names
    )


class Evaluation(Enum):
    IMMEDIATE = auto()
    DEFERRED = auto()


@final
class SymbolKinds:
    def __init__(self, source: ModuleSource, *, read: ReadModule) -> None:
        self._index = indexed(source)
        self._external = cache(partial(_resolved_module, read=read))

    def _module(self, name: str) -> ModuleBindings | None:
        if name == self._index.source.module:
            return self._index
        return self._external(name)

    def _binding(
        self,
        name: str,
        frame: Frame,
        *,
        index: ModuleBindings,
        at: Point | None,
        seen: Visited,
    ) -> _Found | None:
        names = index.names(frame)
        named = names.get(name, ())
        starred = names.get("*", ())
        for declaration in sorted(
            _available(chain(named, starred), at=at),
            key=_position,
            reverse=True,
        ):
            if declaration.name != "*":
                return _Found(
                    value=self._defined(
                        declaration.binding, frame, index=index, seen=seen
                    )
                )
            if resolved := self._from_star(
                declaration.binding, name, seen=seen
            ):
                return _Found(value=resolved)
        if named and not isinstance(frame.owner, (ClassDef, Module)):
            return _Found(value=None)
        return None

    def _from_star(
        self,
        binding: Binding,
        name: str,
        *,
        seen: Visited,
    ) -> Resolved | None:
        match binding:
            case Imported(module=module):
                index = self._module(module)
                if index is not None and index.exports(name):
                    return self._imported(
                        Imported(module=module, name=name), seen=seen
                    )
            case _:
                return None
        return None

    def _imported(self, target: Imported, *, seen: Visited) -> Resolved | None:
        if not target.name:
            return target
        if target in seen:
            return None
        visited = seen | FrozenOrderedSet((target,))
        if (index := self._module(target.module)) and (
            found := self._binding(
                target.name, index.root, index=index, at=None, seen=visited
            )
        ):
            return found.value
        child = f"{target.module}.{target.name}"
        return (
            Imported(module=ModuleName(child))
            if self._module(child) is not None
            else None
        )

    def _defined(
        self,
        binding: Binding,
        frame: Frame,
        *,
        index: ModuleBindings,
        seen: Visited,
    ) -> Resolved | None:
        match binding:
            case Imported():
                return self._imported(binding, seen=seen)
            case Defined(node=ClassDef() as node):
                return self._class(binding.fact, node, index=index, seen=seen)
            case Defined():
                return self._assigned(binding, frame, index=index, seen=seen)
            case _:
                assert_never(binding)

    def _assigned(
        self,
        binding: Defined,
        frame: Frame,
        *,
        index: ModuleBindings,
        seen: Visited,
    ) -> SymbolFact:
        fact = binding.fact
        if fact in seen:
            return fact
        visited = seen | FrozenOrderedSet((fact,))
        if isinstance(binding.value, Call):
            maker = self._expression(
                binding.value.func, frame, index=index, seen=visited
            )
            if _contains(maker, TYPE_FACTORIES):
                return replace(fact, kind=SymbolKind.TYPE_PARAMETER)
        if binding.annotation is not None:
            annotation = self._expression(
                binding.annotation, frame, index=index, seen=visited
            )
            if _contains(annotation, TYPE_ALIAS_FORMS):
                return replace(fact, kind=SymbolKind.ALIAS)
        return fact

    def _class(
        self,
        fact: SymbolFact,
        node: ClassDef,
        *,
        index: ModuleBindings,
        seen: Visited,
    ) -> SymbolFact:
        if fact in seen:
            return fact
        match index.classes.get(point(node)):
            case ClassBody() as body if self._inherits_enum(
                fact, body, index=index, seen=seen
            ):
                return replace(
                    fact,
                    enumeration=EnumMembers(
                        names=FrozenOrderedSet(_enum_names(index, body))
                    ),
                )
            case _:
                return fact

    def _inherits_enum(
        self,
        fact: SymbolFact,
        body: ClassBody,
        *,
        index: ModuleBindings,
        seen: Visited,
    ) -> bool:
        visited = seen | FrozenOrderedSet((fact,))
        standard_enum = (
            index.source.standard is ModuleOrigin.STANDARD
            and fact.module == "enum"
            and fact.name == "Enum"
        )
        return standard_enum or any(
            self._enum_base(base, body.frame, index=index, seen=visited)
            for base in body.node.bases
        )

    def _enum_base(
        self,
        node: expr,
        frame: Frame,
        *,
        index: ModuleBindings,
        seen: Visited,
    ) -> bool:
        base = self._expression(node, frame, index=index, seen=seen)
        return isinstance(base, SymbolFact) and base.enum_members is not None

    def _lexical(
        self,
        name: str,
        frame: Frame,
        *,
        index: ModuleBindings,
        at: Point | None,
        seen: Visited,
    ) -> _Found | None:
        if found := self._binding(name, frame, index=index, at=at, seen=seen):
            return found
        if frame.parent is None:
            return None
        earlier = None if isinstance(frame.owner, DEFERRED) else at
        return self._lexical(
            name, frame.parent, index=index, at=earlier, seen=seen
        )

    def _name(
        self,
        node: Name,
        frame: Frame,
        *,
        index: ModuleBindings,
        seen: Visited,
        deferred: Evaluation,
    ) -> Resolved | None:
        at = None if deferred is Evaluation.DEFERRED else point(node)
        for directive in index.directives.get(frame, ()):
            if node.id in directive.node.names:
                return self._directed(
                    node,
                    directive=directive,
                    index=index,
                    seen=seen,
                    at=at,
                )
        if found := self._lexical(
            node.id, frame, index=index, at=at, seen=seen
        ):
            return found.value
        return self._imported(
            Imported(module=ModuleName("builtins"), name=node.id), seen=seen
        )

    def _directed(
        self,
        node: Name,
        *,
        directive: Directive,
        index: ModuleBindings,
        seen: Visited,
        at: Point | None,
    ) -> Resolved | None:
        here = self._binding(
            node.id, directive.frame, index=index, at=at, seen=seen
        )
        if here is not None and here.value is not None:
            return here.value
        target = (
            index.root
            if isinstance(directive.node, Global)
            else directive.frame.parent
        )
        if target is not None and (
            found := self._lexical(
                node.id, target, index=index, at=None, seen=seen
            )
        ):
            return found.value
        return None

    def _member(
        self,
        owner: SymbolFact,
        name: str,
        *,
        seen: Visited,
    ) -> Resolved | None:
        if index := self._module(owner.module):
            body = index.classes.get((owner.line, owner.column))
            if body is not None and (
                found := self._binding(
                    name, body.frame, index=index, at=None, seen=seen
                )
            ):
                return found.value
        return None

    def _attribute(
        self,
        owner: Resolved | None,
        name: str,
        *,
        seen: Visited,
    ) -> Resolved | None:
        match owner:
            case Imported(module=parent):
                return self._imported(
                    Imported(module=parent, name=name), seen=seen
                )
            case SymbolFact():
                return self._member(owner, name, seen=seen)
            case None:
                return None
            case _:
                assert_never(owner)

    def _expression(
        self,
        node: expr,
        frame: Frame,
        *,
        index: ModuleBindings,
        seen: Visited,
        deferred: Evaluation = Evaluation.IMMEDIATE,
    ) -> Resolved | None:
        match node:
            case Name():
                return self._name(
                    node, frame, index=index, seen=seen, deferred=deferred
                )
            case Attribute(value=value, attr=name):
                owner = self._expression(
                    value, frame, index=index, seen=seen, deferred=deferred
                )
                return self._attribute(owner, name, seen=seen)
            case _:
                return None

    def resolve(
        self,
        node: expr,
        *,
        module: str | None = None,
    ) -> SymbolFact | None:
        index = self._module(module) if module is not None else self._index
        if index is not None and (use := index.uses.get(site(node))):
            resolved = self._expression(
                use.node, use.frame, index=index, seen=FrozenOrderedSet()
            )
            return resolved if isinstance(resolved, SymbolFact) else None
        return None

    def declared(self, node: Located) -> SymbolFact | None:
        declaration = self._index.definitions.get(point(node))
        if declaration is not None and isinstance(declaration.binding, Defined):
            return declaration.binding.fact
        return None

    def definition(self, fact: SymbolFact) -> Defined | None:
        index = self._module(fact.module)
        if index is None or index.source.file != fact.file:
            return None
        declaration = index.definitions.get((fact.line, fact.column))
        if declaration is not None and isinstance(declaration.binding, Defined):
            return declaration.binding
        return None

    def resolve_annotation(
        self,
        node: expr,
        *,
        owner: SymbolFact,
    ) -> SymbolFact | None:
        index = self._module(owner.module)
        if index is None or index.source.file != owner.file:
            return None
        declaration = index.definitions.get((owner.line, owner.column))
        if declaration is None or not isinstance(declaration.binding, Defined):
            return None
        defining = declaration.binding.node
        frame = (
            declaration.frame.child(defining, name=declaration.name)
            if isinstance(defining, ClassDef | TypeAlias)
            else declaration.frame
        )
        resolved = self._expression(
            node,
            frame,
            index=index,
            seen=FrozenOrderedSet(),
            deferred=Evaluation.DEFERRED,
        )
        return resolved if isinstance(resolved, SymbolFact) else None

    def bound(self, name: str) -> SymbolFact | None:
        found = self._binding(
            name,
            self._index.root,
            index=self._index,
            at=None,
            seen=FrozenOrderedSet(),
        )
        return (
            found.value
            if found is not None and isinstance(found.value, SymbolFact)
            else None
        )
