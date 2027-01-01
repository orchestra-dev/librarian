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
from enum import Enum, auto
from itertools import chain
from typing import Final, assert_never, final
lazy from collections.abc import Callable, Iterable, Iterator

from std.collections import FrozenOrderedDict, FrozenOrderedSet, OrderedSet
from std.record import change, record, stateful, to
lazy from std.collections import OrderedMapping

from librarian.core.python_bindings import (
    Binding,
    ClassBody,
    Declaration,
    Defined,
    EnumMembers,
    FoundModule,
    Frame,
    Imported,
    MissingModule,
    ModuleBindings,
    ModuleEvidence,
    ModuleName,
    ModuleOrigin,
    ModuleSource,
    Point,
    SymbolFact,
    UnknownModule,
    point,
    site,
)
from librarian.core.symbols import SymbolKind
lazy from librarian.core.python_bindings import Directive, Located, ModuleLookup

TYPE_FACTORIES: Final = FrozenOrderedSet((
    "TypeVar",
    "ParamSpec",
    "TypeVarTuple",
))
TYPE_ALIAS_FORMS: Final = FrozenOrderedSet(("TypeAlias", "_SpecialForm"))
TYPE_MODULES: Final = FrozenOrderedSet(("typing", "typing_extensions"))
DEFERRED: Final = (FunctionDef, AsyncFunctionDef, Lambda)
type ReadModule = Callable[[str], ModuleLookup]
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


@final
@stateful
class _Lookup:
    evidence: ModuleEvidence
    index: ModuleBindings | None = None


def _resolved_module(found: ModuleLookup) -> _Lookup:
    match found:
        case FoundModule(source=source, search=search):
            return _Lookup(
                evidence=ModuleEvidence(search=search, selected=source.file),
                index=source.bindings,
            )
        case MissingModule(search=search):
            return _Lookup(evidence=ModuleEvidence(search=search))
        case UnknownModule(
            search=search, path=path, reason=reason, source=source
        ):
            return _Lookup(
                evidence=ModuleEvidence(
                    search=search,
                    selected=source.file if source is not None else None,
                    failed_at=path,
                    failure=reason,
                ),
                index=source.bindings if source is not None else None,
            )
        case _:
            assert_never(found)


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
@stateful
class _Bindings:
    owner: SymbolKinds
    lookup: Callable[[str], ModuleBindings | None]

    def binding(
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
        available = _available(chain(named, starred), at=at)
        for declaration in sorted(
            available,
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
        match frame.owner:
            case ClassDef() | Module():
                pass
            case _:
                if named:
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
                index = self.lookup(module)
                if index is not None and index.exports(name):
                    return self.imported(
                        Imported(module=module, name=name), seen=seen
                    )
            case _:
                return None
        return None

    def imported(self, target: Imported, *, seen: Visited) -> Resolved | None:
        if not target.name:
            return target
        if target in seen:
            return None
        visited = seen | FrozenOrderedSet((target,))
        if (index := self.lookup(target.module)) and (
            found := self.binding(
                target.name, index.root, index=index, at=None, seen=visited
            )
        ):
            return found.value
        child = f"{target.module}.{target.name}"
        return (
            Imported(module=ModuleName(child))
            if self.lookup(child) is not None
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
                return self.imported(binding, seen=seen)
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
        match binding.value:
            case Call():
                maker = self.owner.expression(
                    binding.value.func, frame, index=index, seen=visited
                )
                if _contains(maker, TYPE_FACTORIES):
                    return change(
                        fact, to(SymbolFact, kind=SymbolKind.TYPE_PARAMETER)
                    )
            case _:
                pass
        if binding.annotation is not None:
            annotation = self.owner.expression(
                binding.annotation, frame, index=index, seen=visited
            )
            if _contains(annotation, TYPE_ALIAS_FORMS):
                return change(fact, to(SymbolFact, kind=SymbolKind.ALIAS))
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
                names = FrozenOrderedSet(_enum_names(index, body))
                return change(
                    fact,
                    to(
                        SymbolFact,
                        enumeration=EnumMembers(names=names),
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
        base = self.owner.expression(node, frame, index=index, seen=seen)
        return isinstance(base, SymbolFact) and base.enum_members is not None


@final
class ModuleReads:
    def __init__(self) -> None:
        self._whole = FrozenOrderedSet[str]()
        self._lines = FrozenOrderedDict[str, FrozenOrderedSet[int]]()

    def whole(self, name: str) -> None:
        self._whole |= FrozenOrderedSet((name,))

    def at(self, name: str, *, line: int) -> None:
        lines = self._lines.get(name, FrozenOrderedSet())
        if line in lines:
            return
        changed = lines | FrozenOrderedSet((line,))
        self._lines |= FrozenOrderedDict(((name, changed),))

    def lines(self, name: str) -> OrderedSet[int] | None:
        return (
            None
            if name in self._whole
            else self._lines.get(name, FrozenOrderedSet())
        )


@final
class _Modules:
    def __init__(
        self,
        index: ModuleBindings,
        *,
        read: ReadModule,
        reads: ModuleReads | None,
    ) -> None:
        self._index = index
        self._read = read
        self._reads = reads
        self._external = FrozenOrderedDict[str, _Lookup]()

    @property
    def evidence(self) -> OrderedMapping[str, ModuleEvidence]:
        if self._reads is not None:
            for name in self._external:
                self._reads.whole(name)
        return FrozenOrderedDict(
            (name, lookup.evidence) for name, lookup in self._external.items()
        )

    def whole(self, name: str) -> ModuleBindings | None:
        if self._reads is not None:
            self._reads.whole(name)
        return self.imported(name)

    def at(self, name: str, *, line: int) -> ModuleBindings | None:
        if self._reads is not None and name != self._index.source.module:
            self._reads.at(name, line=line)
        return self.imported(name)

    def imported(self, name: str) -> ModuleBindings | None:
        if name == self._index.source.module:
            return self._index
        if (lookup := self._external.get(name)) is not None:
            return lookup.index
        resolved = _resolved_module(self._read(name))
        self._external |= FrozenOrderedDict(((name, resolved),))
        return resolved.index


@final
class SymbolKinds:
    @property
    def _bindings(self) -> _Bindings:
        return _Bindings(owner=self, lookup=self._modules.imported)

    def __init__(
        self,
        source: ModuleSource,
        *,
        read: ReadModule,
        reads: ModuleReads | None = None,
    ) -> None:
        self._index = source.bindings
        self._modules = _Modules(self._index, read=read, reads=reads)

    @property
    def module_evidence(self) -> OrderedMapping[str, ModuleEvidence]:
        return self._modules.evidence

    def module(self, name: str) -> ModuleBindings | None:
        return self._modules.whole(name)

    def _lexical(
        self,
        name: str,
        frame: Frame,
        *,
        index: ModuleBindings,
        at: Point | None,
        seen: Visited,
    ) -> _Found | None:
        if found := self._bindings.binding(
            name, frame, index=index, at=at, seen=seen
        ):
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
        return self._bindings.imported(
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
        here = self._bindings.binding(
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
        if index := self._modules.at(owner.module, line=owner.line):
            body = index.classes.get((owner.line, owner.column))
            if body is not None and (
                found := self._bindings.binding(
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
                return self._bindings.imported(
                    Imported(module=parent, name=name), seen=seen
                )
            case SymbolFact():
                return self._member(owner, name, seen=seen)
            case None:
                return None
            case _:
                assert_never(owner)

    def expression(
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
                owner = self.expression(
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
        index = (
            self._modules.at(module, line=node.lineno)
            if module is not None
            else self._index
        )
        if index is not None and (use := index.uses.get(site(node))):
            resolved = self.expression(
                use.node, use.frame, index=index, seen=FrozenOrderedSet()
            )
            return resolved if isinstance(resolved, SymbolFact) else None
        return None

    def declared(self, node: Located) -> SymbolFact | None:
        match self._index.definitions.get(point(node)):
            case Declaration(binding=Defined(fact=fact)):
                return fact
            case _:
                pass
        return None

    def definition(self, fact: SymbolFact) -> Defined | None:
        index = self._modules.at(fact.module, line=fact.line)
        if index is None or index.source.file != fact.file:
            return None
        match index.definitions.get((fact.line, fact.column)):
            case Declaration(binding=Defined() as binding):
                return binding
            case _:
                pass
        return None

    def resolve_annotation(
        self,
        node: expr,
        *,
        owner: SymbolFact,
    ) -> SymbolFact | None:
        index = self._modules.at(owner.module, line=owner.line)
        if index is None or index.source.file != owner.file:
            return None
        declaration = index.definitions.get((owner.line, owner.column))
        match declaration:
            case Declaration(binding=Defined(node=defining)):
                pass
            case _:
                return None
        frame = (
            declaration.frame.child(defining, name=declaration.name)
            if isinstance(defining, ClassDef | TypeAlias)
            else declaration.frame
        )
        resolved = self.expression(
            node,
            frame,
            index=index,
            seen=FrozenOrderedSet(),
            deferred=Evaluation.DEFERRED,
        )
        return resolved if isinstance(resolved, SymbolFact) else None

    def bound(self, name: str) -> SymbolFact | None:
        found = self._bindings.binding(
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
