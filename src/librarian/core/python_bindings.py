from ast import (
    AST,
    AnnAssign,
    Assign,
    AsyncFunctionDef,
    Attribute,
    ClassDef,
    Constant,
    DictComp,
    ExceptHandler,
    FunctionDef,
    GeneratorExp,
    Global,
    If,
    Import,
    ImportFrom,
    Lambda,
    List,
    ListComp,
    Load,
    MatchAs,
    MatchMapping,
    MatchStar,
    Module,
    Name,
    Nonlocal,
    ParamSpec,
    SetComp,
    Starred,
    Store,
    Subscript,
    Tuple,
    TypeAlias,
    TypeVar,
    TypeVarTuple,
    arg,
    arguments,
    expr,
    iter_child_nodes,
    pattern,
    stmt,
    type_param,
    walk,
)
from enum import Enum, auto
from functools import cache
from itertools import chain
from typing import NewType, final, override
lazy from collections.abc import Callable, Iterable, Iterator
lazy from pathlib import PurePath

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
)
from std.consumers import grouped
from std.record import field, record, stateful
lazy from std.collections import OrderedSet

from librarian.core.symbols import SymbolKind
lazy from librarian.core.digests import Digest

ModuleName = NewType("ModuleName", str)


class ModuleOrigin(Enum):
    PROJECT = auto()
    STANDARD = auto()


type Point = tuple[int, int]
type Site = tuple[Point, tuple[int | None, int | None]]
type Located = stmt | expr | pattern | type_param | arg | ExceptHandler
type Function = FunctionDef | AsyncFunctionDef
type Comprehension = ListComp | SetComp | GeneratorExp | DictComp


def point(node: Located) -> Point:
    return node.lineno, node.col_offset


def site(node: expr) -> Site:
    return point(node), (node.end_lineno, node.end_col_offset)


@final
@record
class EnumMembers:
    names: FrozenOrderedSet[str]


@final
@record
class NoEnum:
    pass


@final
@record
class SymbolFact:
    kind: SymbolKind
    file: PurePath
    module: ModuleName
    name: str
    line: int
    column: int
    enumeration: EnumMembers | NoEnum = NoEnum()

    @property
    def enum_members(self) -> FrozenOrderedSet[str] | None:
        return (
            self.enumeration.names
            if isinstance(self.enumeration, EnumMembers)
            else None
        )


def _source_index() -> Callable[[ModuleSource], ModuleBindings]:
    return cache(_indexed)


@final
@stateful
class ModuleSource:
    module: ModuleName
    file: PurePath
    tree: Module
    standard: ModuleOrigin = ModuleOrigin.PROJECT
    branches: FrozenOrderedDict[Point, bool] = FrozenOrderedDict()
    _index: Callable[[ModuleSource], ModuleBindings] = field(
        default_factory=_source_index, init=False, repr=False
    )

    @property
    def bindings(self) -> ModuleBindings:
        return self._index(self)


class LookupFailure(Enum):
    SEARCH = auto()
    READ = auto()
    PARSE = auto()
    UNCONTROLLED = auto()


@final
@record
class Provider:
    path: PurePath
    digest: Digest


@final
@record
class ModuleSearch:
    roots: FrozenList[PurePath] = FrozenList()
    candidates: FrozenList[PurePath] = FrozenList()
    providers: FrozenList[Provider] = FrozenList()


@final
@stateful
class FoundModule:
    source: ModuleSource
    search: ModuleSearch


@final
@record
class MissingModule:
    search: ModuleSearch

    @property
    def source(self) -> None:
        return None


@final
@stateful
class UnknownModule:
    search: ModuleSearch
    path: PurePath
    reason: LookupFailure
    source: ModuleSource | None = None


type ModuleLookup = FoundModule | MissingModule | UnknownModule


@final
@record
class ModuleEvidence:
    search: ModuleSearch
    selected: PurePath | None = None
    failed_at: PurePath | None = None
    failure: LookupFailure | None = None

    @override
    def __str__(self) -> str:
        if self.failure is not None:
            return f"Python import lookup failed at {self.failed_at} ({self.failure.name.lower()})"
        if self.selected is not None:
            return f"Python import resolved to {self.selected}"
        return "Python import absent"


@final
@stateful
class Frame:
    owner: AST
    prefix: str = ""
    parent: Frame | None = None

    @override
    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Frame)
            and self.owner is other.owner
            and self.prefix == other.prefix
            and self.parent == other.parent
        )

    @override
    def __hash__(self) -> int:
        return hash((self.owner, self.prefix, self.parent))

    def child(self, owner: AST, *, name: str) -> Frame:
        enclosing = self.parent if isinstance(self.owner, ClassDef) else self
        return Frame(
            owner=owner, prefix=f"{self.prefix}{name}.", parent=enclosing
        )


@final
@record
class Imported:
    module: ModuleName
    name: str = ""


@final
@stateful
class Assignment:
    end: Point
    value: expr | None
    annotation: expr | None


@final
@stateful
class Defined:
    fact: SymbolFact
    node: Located
    value: expr | None = None
    annotation: expr | None = None


type Binding = Defined | Imported


@final
@stateful
class Declaration:
    frame: Frame
    name: str
    at: Point
    binding: Binding


@final
@stateful
class Use:
    frame: Frame
    node: Name | Attribute


@final
@stateful
class ClassBody:
    frame: Frame
    node: ClassDef


@final
@stateful
class Directive:
    frame: Frame
    node: Global | Nonlocal


type Entry = Declaration | Use | ClassBody | Directive


def _relative(level: int, name: str, *, source: ModuleSource) -> str | None:
    if not level:
        return name
    package = source.module.split(".")
    levels = level - int(source.file.stem == "__init__")
    if levels >= len(package):
        return None
    prefix = ".".join(package[: len(package) - levels])
    return f"{prefix}.{name}" if name else prefix


def _targets(node: expr) -> Iterator[Name]:
    match node:
        case Name():
            yield node
        case Tuple(elts=elements) | List(elts=elements):
            yield from chain.from_iterable(map(_targets, elements))
        case Starred(value=value):
            yield from _targets(value)
        case _:
            return


def _capture(node: pattern) -> str | None:
    match node:
        case (
            MatchAs(name=name) | MatchStar(name=name) | MatchMapping(rest=name)
        ):
            return name
        case _:
            return None


def _arguments(args: arguments) -> Iterator[arg]:
    return (
        argument
        for argument in (
            *args.posonlyargs,
            *args.args,
            *args.kwonlyargs,
            args.vararg,
            args.kwarg,
        )
        if argument is not None
    )


def _import(node: Import, *, frame: Frame) -> Iterator[Entry]:
    for imported in node.names:
        root, _, _ = imported.name.partition(".")
        yield Declaration(
            frame=frame,
            name=imported.asname or root,
            at=point(node),
            binding=Imported(
                module=ModuleName(imported.name if imported.asname else root)
            ),
        )


@final
@stateful
class _Statements:
    owner: _Collect

    def _function(self, node: Function, *, frame: Frame) -> Iterator[Entry]:
        yield self.owner.define(
            node.name, node, frame=frame, kind=SymbolKind.FUNCTION
        )
        yield from self.owner.defaults(node.args, frame=frame)
        yield from self.owner.nodes(node.decorator_list, frame=frame)
        enclosed = frame.child(node, name=node.name)
        yield from self.owner.parameters(node.type_params, frame=enclosed)
        yield from self.owner.arguments(node.args, frame=enclosed)
        if node.returns is not None:
            yield from self.owner.entries(node.returns, frame=enclosed)
        yield from self.owner.nodes(node.body, frame=enclosed)

    def _class(self, node: ClassDef, *, frame: Frame) -> Iterator[Entry]:
        yield self.owner.define(
            node.name, node, frame=frame, kind=SymbolKind.CLASS
        )
        yield from self.owner.nodes(node.decorator_list, frame=frame)
        enclosed = frame.child(node, name=node.name)
        yield ClassBody(frame=enclosed, node=node)
        yield from self.owner.parameters(node.type_params, frame=enclosed)
        yield from self.owner.nodes(
            (*node.bases, *node.keywords, *node.body), frame=enclosed
        )

    def _alias(self, node: TypeAlias, *, frame: Frame) -> Iterator[Entry]:
        yield self.owner.define(
            node.name.id, node, frame=frame, kind=SymbolKind.ALIAS
        )
        enclosed = frame.child(node, name=node.name.id)
        yield from self.owner.parameters(node.type_params, frame=enclosed)
        yield from self.owner.entries(node.value, frame=enclosed)

    def _import_from(
        self,
        node: ImportFrom,
        *,
        frame: Frame,
    ) -> Iterator[Entry]:
        module = _relative(
            node.level, node.module or "", source=self.owner.source
        )
        if module is None:
            return
        yield from (
            Declaration(
                frame=frame,
                name=imported.asname or imported.name,
                at=point(node),
                binding=Imported(module=ModuleName(module), name=imported.name),
            )
            for imported in node.names
        )

    def _assign(
        self,
        node: Assign | AnnAssign,
        *,
        frame: Frame,
    ) -> Iterator[Entry]:
        targets = node.targets if isinstance(node, Assign) else (node.target,)
        annotation = node.annotation if isinstance(node, AnnAssign) else None
        yield from self.owner.nodes((node.value, annotation), frame=frame)
        for target in targets:
            yield from self.owner.target(
                target, node, frame=frame, annotation=annotation
            )

    def _branch(self, node: If, *, frame: Frame) -> Iterator[Entry]:
        match self.owner.source.branches.get(point(node)):
            case True:
                return self.owner.nodes(node.body, frame=frame)
            case False:
                return self.owner.nodes(node.orelse, frame=frame)
            case None:
                return self.owner.children(node, frame=frame)

    def statement(self, node: stmt, *, frame: Frame) -> Iterator[Entry]:
        match node:
            case FunctionDef() | AsyncFunctionDef():
                yield from self._function(node, frame=frame)
            case ClassDef():
                yield from self._class(node, frame=frame)
            case TypeAlias():
                yield from self._alias(node, frame=frame)
            case Import():
                yield from _import(node, frame=frame)
            case ImportFrom():
                yield from self._import_from(node, frame=frame)
            case Assign() | AnnAssign():
                yield from self._assign(node, frame=frame)
            case If():
                yield from self._branch(node, frame=frame)
            case _:
                yield from self.owner.children(node, frame=frame)


@final
@stateful
class _Collect:
    source: ModuleSource

    @property
    def _statements(self) -> _Statements:
        return _Statements(owner=self)

    def define(
        self,
        name: str,
        node: Located,
        *,
        frame: Frame,
        kind: SymbolKind,
        assignment: Assignment | None = None,
    ) -> Declaration:
        line, column = point(node)
        at = (0, 0) if isinstance(node, (arg, type_param)) else (line, column)
        return Declaration(
            frame=frame,
            name=name,
            at=assignment.end if assignment is not None else at,
            binding=Defined(
                fact=SymbolFact(
                    kind=kind,
                    file=self.source.file,
                    module=self.source.module,
                    name=f"{frame.prefix}{name}",
                    line=line,
                    column=column,
                ),
                node=node,
                value=assignment.value if assignment is not None else None,
                annotation=assignment.annotation
                if assignment is not None
                else None,
            ),
        )

    def parameters(
        self,
        nodes: Iterable[type_param],
        *,
        frame: Frame,
    ) -> Iterator[Entry]:
        for node in nodes:
            match node:
                case TypeVar() | ParamSpec() | TypeVarTuple():
                    pass
                case _:
                    continue
            yield self.define(
                node.name,
                node,
                frame=frame,
                kind=SymbolKind.TYPE_PARAMETER,
            )
            yield from self.children(node, frame=frame)

    def arguments(self, args: arguments, *, frame: Frame) -> Iterator[Entry]:
        for argument in _arguments(args):
            yield self.define(
                argument.arg,
                argument,
                frame=frame,
                kind=SymbolKind.CONSTANT,
            )
            yield from self.children(argument, frame=frame)

    def target(
        self,
        target: expr,
        node: Assign | AnnAssign,
        *,
        frame: Frame,
        annotation: expr | None,
    ) -> Iterator[Entry]:
        match target:
            case Attribute() | Subscript():
                yield from self.entries(target, frame=frame)
            case _:
                pass
        end = (
            node.end_lineno or node.lineno,
            node.end_col_offset or node.col_offset,
        )
        for name in _targets(target):
            yield self.define(
                name.id,
                name,
                frame=frame,
                kind=SymbolKind.CONSTANT,
                assignment=Assignment(
                    end=end,
                    value=node.value if isinstance(target, Name) else None,
                    annotation=annotation,
                ),
            )

    def defaults(self, args: arguments, *, frame: Frame) -> Iterator[Entry]:
        return self.nodes((*args.defaults, *args.kw_defaults), frame=frame)

    def _lambda(self, node: Lambda, *, frame: Frame) -> Iterator[Entry]:
        yield from self.defaults(node.args, frame=frame)
        enclosed = frame.child(node, name="<lambda>")
        yield from self.arguments(node.args, frame=enclosed)
        yield from self.entries(node.body, frame=enclosed)

    def _comprehension(
        self,
        node: Comprehension,
        elements: Iterable[expr | None],
        *,
        frame: Frame,
    ) -> Iterator[Entry]:
        enclosed = frame.child(node, name="<comprehension>")
        for index, generator in enumerate(node.generators):
            yield from self.entries(
                generator.iter, frame=enclosed if index else frame
            )
            for name in _targets(generator.target):
                yield self.define(
                    name.id,
                    name,
                    frame=enclosed,
                    kind=SymbolKind.CONSTANT,
                    assignment=Assignment(
                        end=(0, 0), value=None, annotation=None
                    ),
                )
            yield from self.nodes(generator.ifs, frame=enclosed)
        yield from self.nodes(elements, frame=enclosed)

    def _expression(self, node: expr, *, frame: Frame) -> Iterator[Entry]:
        match node:
            case Name(ctx=Load()) | Attribute(ctx=Load()):
                yield Use(frame=frame, node=node)
                yield from self.children(node, frame=frame)
            case Name(id=name, ctx=Store()):
                yield self.define(
                    name, node, frame=frame, kind=SymbolKind.CONSTANT
                )
            case Lambda():
                yield from self._lambda(node, frame=frame)
            case (
                ListComp(elt=element)
                | SetComp(elt=element)
                | GeneratorExp(elt=element)
            ):
                yield from self._comprehension(node, (element,), frame=frame)
            case DictComp(key=key, value=value):
                yield from self._comprehension(node, (key, value), frame=frame)
            case _:
                yield from self.children(node, frame=frame)

    def _captured(
        self,
        node: pattern | ExceptHandler,
        name: str | None,
        *,
        frame: Frame,
    ) -> Iterator[Entry]:
        if name:
            yield self.define(name, node, frame=frame, kind=SymbolKind.CONSTANT)
        yield from self.children(node, frame=frame)

    def entries(self, node: AST, *, frame: Frame) -> Iterator[Entry]:
        match node:
            case Global() | Nonlocal():
                yield Directive(frame=frame, node=node)
            case stmt():
                yield from self._statements.statement(node, frame=frame)
            case expr():
                yield from self._expression(node, frame=frame)
            case pattern():
                yield from self._captured(node, _capture(node), frame=frame)
            case ExceptHandler(name=name):
                yield from self._captured(node, name, frame=frame)
            case _:
                yield from self.children(node, frame=frame)

    def nodes(
        self,
        nodes: Iterable[AST | None],
        *,
        frame: Frame,
    ) -> Iterator[Entry]:
        return chain.from_iterable(
            self.entries(node, frame=frame)
            for node in nodes
            if node is not None
        )

    def children(self, node: AST, *, frame: Frame) -> Iterator[Entry]:
        return self.nodes(iter_child_nodes(node), frame=frame)


def _exports(entries: Iterable[Declaration]) -> OrderedSet[str] | None:
    for entry in entries:
        match entry.binding:
            case Defined(value=List(elts=values) | Tuple(elts=values)):
                return FrozenOrderedSet.of(
                    value.value
                    for value in values
                    if isinstance(value, Constant)
                    and isinstance(value.value, str)
                )
            case _:
                pass
    return None


@final
@stateful
class ModuleBindings:
    source: ModuleSource
    root: Frame
    declarations: FrozenOrderedDict[
        Frame, FrozenOrderedDict[str, FrozenList[Declaration]]
    ]
    definitions: FrozenOrderedDict[Point, Declaration]
    uses: FrozenOrderedDict[Site, Use]
    classes: FrozenOrderedDict[Point, ClassBody]
    directives: FrozenOrderedDict[Frame, FrozenList[Directive]]

    def names(
        self,
        frame: Frame,
    ) -> FrozenOrderedDict[str, FrozenList[Declaration]]:
        return self.declarations.get(frame, FrozenOrderedDict())

    def exports(self, name: str) -> bool:
        names = self.names(self.root)
        found = names.get("__all__", FrozenList())
        backwards = reversed(found)
        exported = _exports(backwards)
        return (
            name in exported
            if exported is not None
            else not name.startswith("_")
        )


def _frame(entry: Declaration) -> Frame:
    return entry.frame


def _directive_frame(entry: Directive) -> Frame:
    return entry.frame


def _name(entry: Declaration) -> str:
    return entry.name


def _group_names(
    entries: Iterable[Declaration],
) -> Iterator[tuple[Frame, FrozenOrderedDict[str, FrozenList[Declaration]]]]:
    for frame, declarations in (entries ^ grouped(by=_frame)).items():
        yield frame, (declarations ^ grouped(by=_name))


def _indexed(source: ModuleSource) -> ModuleBindings:
    root = Frame(owner=source.tree)
    entries = FrozenList.of(
        _Collect(source=source).entries(source.tree, frame=root)
    )
    return ModuleBindings(
        source=source,
        root=root,
        declarations=FrozenOrderedDict.of_pairs(
            _group_names(
                entry for entry in entries if isinstance(entry, Declaration)
            )
        ),
        definitions=FrozenOrderedDict.of_pairs(
            (point(entry.binding.node), entry)
            for entry in entries
            if isinstance(entry, Declaration)
            and isinstance(entry.binding, Defined)
        ),
        uses=FrozenOrderedDict.of_pairs(
            (site(entry.node), entry)
            for entry in entries
            if isinstance(entry, Use)
        ),
        classes=FrozenOrderedDict.of_pairs(
            (point(entry.node), entry)
            for entry in entries
            if isinstance(entry, ClassBody)
        ),
        directives=(
            (entry for entry in entries if isinstance(entry, Directive))
            ^ grouped(by=_directive_frame)
        ),
    )


@final
@record
class ModuleImports:
    modules: FrozenOrderedSet[ModuleName]
    links: FrozenOrderedSet[tuple[ModuleName, ModuleName]]


def _imported_modules(
    source: ModuleSource,
    *,
    modules: OrderedSet[ModuleName],
) -> Iterator[ModuleName]:
    for node in walk(source.tree):
        match node:
            case Import():
                yield from (ModuleName(alias.name) for alias in node.names)
            case ImportFrom():
                base = _relative(node.level, node.module or "", source=source)
                if base is None:
                    continue
                for alias in node.names:
                    child = ModuleName(f"{base}.{alias.name}")
                    yield child if child in modules else ModuleName(base)
            case _:
                pass


def module_imports(sources: Iterable[ModuleSource]) -> ModuleImports:
    files = FrozenList.of(sources)
    modules = FrozenOrderedSet.of(source.module for source in files)
    return ModuleImports(
        modules=modules,
        links=FrozenOrderedSet.of(
            (source.module, target)
            for source in files
            for target in _imported_modules(source, modules=modules)
            if target in modules and target != source.module
        ),
    )
