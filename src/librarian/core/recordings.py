from enum import Enum, auto
from typing import Final, assert_never, final
lazy from collections.abc import Iterable

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    grouped,
)
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSet

from librarian.core.collection import collected_name
from librarian.core.digests import Digest
from librarian.core.edges import ALL_KINDS, EdgeKind, of_kinds
from librarian.core.holds import Aspect, Read
from librarian.core.selection import (
    Closure,
    Defines,
    Exactly,
    Uses,
    all_symbols,
)
from librarian.core.symbols import (
    TOPLEVEL,
    Class,
    Constant,
    Declaration,
    Function,
    Name,
    SymbolId,
    body_of,
    declarations,
)
from librarian.core.tree import File, RepoPath
lazy from librarian.core.collection import CollectionSettings
lazy from librarian.core.holds import Commit
lazy from librarian.core.selection import Graph
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.tree import FileTree
lazy from librarian.core.units import UnknownTest

CONSTRUCTOR: Final = Name("__init__")


@final
@record
class ModuleStart:
    path: RepoPath


@final
@record
class CodeStart:
    path: RepoPath
    line: int


type Start = ModuleStart | CodeStart


@final
@record
class CaseRecording:
    test: SymbolId
    case: str | None
    body: Digest
    symbols: FrozenOrderedSet[SymbolId]
    opened: FrozenOrderedSet[RepoPath]


@final
@record
class ModuleRecording:
    path: RepoPath
    body: Digest
    symbols: FrozenOrderedSet[SymbolId]
    opened: FrozenOrderedSet[RepoPath]


@final
@record
class Recording:
    test: RepoPath
    content: Digest
    commit: Commit
    module: ModuleRecording
    cases: FrozenList[CaseRecording]


@final
@record
class ModuleName:
    path: RepoPath
    body: Digest


@final
@record
class CaseName:
    test: SymbolId
    case: str | None
    body: Digest
    module: Digest


def module_name(module: ModuleRecording) -> ModuleName:
    return ModuleName(path=module.path, body=module.body)


def case_names(
    recording: Recording,
) -> OrderedMapping[CaseName, CaseRecording]:
    return FrozenOrderedDict(
        (
            CaseName(
                test=each.test,
                case=each.case,
                body=each.body,
                module=recording.module.body,
            ),
            each,
        )
        for each in recording.cases
    )


def case_name(
    test: Symbol,
    *,
    case: str | None,
    graph: Graph,
) -> CaseName | None:
    match graph.by_id.get(_toplevel(test.id.path)):
        case None:
            return None
        case module:
            return CaseName(
                test=test.id,
                case=case,
                body=body_of(test),
                module=body_of(module),
            )


def _toplevel(path: RepoPath) -> SymbolId:
    return SymbolId(path=path, qualname=TOPLEVEL)


@final
@record
class UnparsableTest:
    path: RepoPath
    test: str


@final
@record
class UnknownModule:
    path: RepoPath


type Unrecorded = UnparsableTest | UnknownTest | UnknownModule


def unrecorded_reason(each: Unrecorded) -> str:
    match each:
        case UnparsableTest(path=path, test=test):
            return f"{path}::{test}: the test name does not parse"
        case UnknownTest(test=test):
            return f"{test}: the test is not in the symbol graph"
        case UnknownModule(path=path):
            return f"{path}: the module's import run is missing"
        case _:
            assert_never(each)


def _holds(declaration: Declaration, *, line: int) -> bool:
    return declaration.span.start.line <= line <= declaration.span.end.line


def _lines(declaration: Declaration) -> int:
    return declaration.span.end.line - declaration.span.start.line


def _enclosing(found: Iterable[Declaration], *, start: CodeStart) -> SymbolId:
    held = min(
        (each for each in found if _holds(each, line=start.line)),
        key=_lines,
        default=None,
    )
    return (
        held.id
        if held is not None
        else SymbolId(path=start.path, qualname=TOPLEVEL)
    )


def _module(
    path: RepoPath,
    *,
    found: Iterable[Declaration],
) -> FrozenList[SymbolId]:
    return FrozenList((
        SymbolId(path=path, qualname=TOPLEVEL),
        *(each.id for each in found if isinstance(each, Constant)),
    ))


type Declared = FrozenOrderedDict[RepoPath, FrozenList[Declaration]]


def _symbol_path(symbol: Symbol) -> RepoPath:
    return symbol.id.path


def declared(symbols: Iterable[Symbol]) -> Declared:
    return FrozenOrderedDict(
        (path, FrozenList(declarations(found)))
        for path, found in grouped(symbols, by=_symbol_path).items()
    )


@final
@record
class Started:
    enclosing: FrozenOrderedDict[CodeStart, SymbolId]
    modules: FrozenOrderedDict[RepoPath, FrozenList[SymbolId]]


def started(
    found: Declared,
    *,
    starts: OrderedSet[Start],
) -> Started:
    return Started(
        enclosing=FrozenOrderedDict(
            (start, _enclosing(held, start=start))
            for start in starts
            if isinstance(start, CodeStart)
            and (held := found.get(start.path)) is not None
        ),
        modules=FrozenOrderedDict(
            (path, _module(path, found=held))
            for path in FrozenOrderedSet(start.path for start in starts)
            if (held := found.get(path)) is not None
        ),
    )


class ModuleVisit(Enum):
    FIRST = auto()
    REPEATED = auto()


def _start_ran(
    start: Start,
    *,
    by: Started,
    visit: ModuleVisit,
) -> FrozenList[SymbolId]:
    enclosing = (
        (by.enclosing.get(start),) if isinstance(start, CodeStart) else ()
    )
    return FrozenList((
        *(each for each in enclosing if each is not None),
        *(by.modules.get(start.path, ()) if visit is ModuleVisit.FIRST else ()),
    ))


def ran_by(by: Started, *, starts: OrderedSet[Start]) -> OrderedSet[SymbolId]:
    firsts = FrozenOrderedDict(
        (start.path, start) for start in reversed(starts)
    )
    return FrozenOrderedSet(
        symbol_id
        for start in starts
        for symbol_id in _start_ran(
            start,
            by=by,
            visit=ModuleVisit.FIRST
            if firsts.get(start.path) == start
            else ModuleVisit.REPEATED,
        )
    )


def static_reads(test: File, *, tree: FileTree) -> FrozenList[Read]:
    uses = Uses(
        kinds=ALL_KINDS,
        of=Defines(of=Exactly(file=test)),
        within=all_symbols(tree),
    )
    return FrozenList((
        Read(selection=Exactly(file=test), aspect=Aspect.BODY),
        Read(selection=Closure(step=uses), aspect=Aspect.BODY),
    ))


def _in_classes(
    scope: SymbolId | None,
    *,
    symbols: OrderedMapping[SymbolId, Symbol],
    collection: CollectionSettings,
) -> bool:
    return scope is None or _in_class(
        symbols.get(scope), symbols=symbols, collection=collection
    )


def _in_class(
    symbol: Symbol | None,
    *,
    symbols: OrderedMapping[SymbolId, Symbol],
    collection: CollectionSettings,
) -> bool:
    match symbol:
        case Class(id=symbol_id, parent=parent) if (
            collected_name(symbol_id.name, patterns=collection.classes)
            and _constructor(symbol_id) not in symbols
        ):
            return _in_classes(parent, symbols=symbols, collection=collection)
        case _:
            return False


def _constructor(owner: SymbolId) -> SymbolId:
    return SymbolId(path=owner.path, qualname=owner.qualname.child(CONSTRUCTOR))


def collected_definition(
    symbol: Symbol,
    *,
    symbols: OrderedMapping[SymbolId, Symbol],
    collection: CollectionSettings,
) -> bool:
    match symbol:
        case Function(id=symbol_id, parent=parent):
            return collected_name(
                symbol_id.name, patterns=collection.functions
            ) and _in_classes(parent, symbols=symbols, collection=collection)
        case _:
            return False


def _inherits(symbol: Symbol, *, graph: Graph) -> bool:
    match symbol:
        case Class():
            edges = FrozenList(graph.uses.get(symbol.id, ()))
            implementations = of_kinds(
                edges, kinds=FrozenList((EdgeKind.IMPLEMENTS,))
            )
            return bool(implementations)
        case _:
            return False


def file_cases(
    test: RepoPath,
    *,
    graph: Graph,
    collection: CollectionSettings,
) -> FrozenList[CaseName] | None:
    defined = graph.defines.get(test, FrozenOrderedSet())
    if any(_inherits(each, graph=graph) for each in defined):
        return None
    named = FrozenList(
        case_name(each, case=None, graph=graph)
        for each in defined
        if collected_definition(
            each, symbols=graph.by_id, collection=collection
        )
    )
    names = FrozenList(each for each in named if each is not None)
    return names if names and len(names) == len(named) else None
