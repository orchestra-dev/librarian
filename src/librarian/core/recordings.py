from hashlib import sha256
from itertools import chain
from json import dumps
from typing import Final, assert_never, final
lazy from collections.abc import Iterable, Mapping, Sequence

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedSet

from librarian.core.digests import Digest
from librarian.core.edges import EdgeKind, of_kinds
from librarian.core.grouping import group
from librarian.core.holds import Aspect, Commit, Read
from librarian.core.selection import (
    Closure,
    Defines,
    Exactly,
    One,
    UsedBy,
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
    scope_of,
    signature_of,
)
from librarian.core.tree import File, RepoPath
from librarian.core.units import NamedTest, UnknownTest
lazy from librarian.core.keys import KeySession
lazy from librarian.core.selection import Graph
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.tree import FileTree

NOTED: Final = Commit("notes")
COLLECTED: Final = "test"
COLLECTED_CLASS: Final = "Test"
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
    fingerprint: Digest


@final
@record
class ModuleRecording:
    path: RepoPath
    body: Digest
    symbols: FrozenOrderedSet[SymbolId]
    opened: FrozenOrderedSet[RepoPath]
    fingerprint: Digest


type Ran = CaseRecording | ModuleRecording


@final
@record
class Recording:
    test: RepoPath
    content: Digest
    commit: Commit
    module: ModuleRecording
    cases: FrozenList[CaseRecording]

    def running(self, symbol: SymbolId) -> FrozenList[CaseRecording]:
        if symbol in self.module.symbols:
            return self.cases
        return FrozenList(each for each in self.cases if symbol in each.symbols)


def fingerprint(
    symbols: OrderedSet[SymbolId],
    *,
    opened: OrderedSet[RepoPath],
    by_id: Mapping[SymbolId, Symbol],
    contents: Mapping[RepoPath, Digest],
) -> Digest:
    read = sorted(
        (
            str(symbol_id),
            body_of(found) if found is not None else None,
            signature_of(found) if found is not None else None,
        )
        for symbol_id in symbols
        for found in (by_id.get(symbol_id),)
    )
    files = sorted((str(path), contents.get(path)) for path in opened)
    text = dumps((read, files))
    return Digest(sha256(text.encode()).hexdigest())


def session_fingerprint(ran: Ran, *, session: KeySession) -> Digest:
    return fingerprint(
        ran.symbols,
        opened=ran.opened,
        by_id=session.graph.by_id,
        contents=FrozenOrderedDict(
            (path, content)
            for path in ran.opened
            if (content := session.content(path)) is not None
        ),
    )


def _canonical(ran: Ran) -> str:
    return dumps((sorted(map(str, ran.symbols)), sorted(map(str, ran.opened))))


def current_run[T: Ran](found: Sequence[T], *, session: KeySession) -> T | None:
    return min(
        (
            each
            for each in found
            if each.fingerprint == session_fingerprint(each, session=session)
        ),
        key=_canonical,
        default=None,
    )


def is_current(recording: Recording, *, session: KeySession) -> bool:
    return all(
        each.fingerprint == session_fingerprint(each, session=session)
        for each in (recording.module, *recording.cases)
    )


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

    @property
    def module_name(self) -> ModuleName:
        return ModuleName(path=self.test.path, body=self.module)


def module_name(module: ModuleRecording) -> ModuleName:
    return ModuleName(path=module.path, body=module.body)


@final
@record
class CaseId:
    test: SymbolId
    case: str | None


@final
@record
class FileName:
    path: RepoPath
    content: Digest


def file_name(recording: Recording) -> FileName:
    return FileName(path=recording.test, content=recording.content)


def case_ids(recording: Recording) -> FrozenList[CaseId]:
    return FrozenList(
        CaseId(test=each.test, case=each.case) for each in recording.cases
    )


def listed_names(
    cases: Sequence[CaseId], *, graph: Graph
) -> FrozenList[CaseName] | None:
    named = FrozenList(
        case_name(test, case=each.case, graph=graph)
        if (test := graph.by_id.get(each.test)) is not None
        else None
        for each in cases
    )
    names = FrozenList(each for each in named if each is not None)
    return names if names and len(names) == len(named) else None


def case_names(
    recording: Recording,
) -> FrozenOrderedDict[CaseName, CaseRecording]:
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
    test: Symbol, *, case: str | None, graph: Graph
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


def named_case(file: File, *, name: str, graph: Graph) -> CaseName | None:
    match graph.by_id.get(_toplevel(file.path)):
        case None:
            return None
        case toplevel:
            return case_name(toplevel, case=name, graph=graph)


def named_test(
    case: CaseRecording, *, tree: FileTree
) -> NamedTest | UnknownTest | None:
    match case:
        case CaseRecording(test=test, case=str() as name) if (
            test.qualname == TOPLEVEL
        ):
            pass
        case _:
            return None
    match tree.file(test.path):
        case File() as file:
            return NamedTest(file=file, name=name)
        case _:
            return UnknownTest(test=test)


@final
@record
class CaseRan:
    module: ModuleRecording
    case: CaseRecording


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


def _enclosing(found: Sequence[Declaration], *, start: CodeStart) -> SymbolId:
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
    path: RepoPath, *, found: Sequence[Declaration]
) -> FrozenList[SymbolId]:
    return FrozenList((
        SymbolId(path=path, qualname=TOPLEVEL),
        *(each.id for each in found if isinstance(each, Constant)),
    ))


type Declared = FrozenOrderedDict[RepoPath, FrozenList[Declaration]]


def declared(symbols: Sequence[Symbol]) -> Declared:
    return FrozenOrderedDict(
        (path, declarations(FrozenList(found)))
        for path, found in group(
            FrozenList((each.id.path, each) for each in symbols)
        ).items()
    )


@final
@record
class Started:
    enclosing: FrozenOrderedDict[CodeStart, SymbolId]
    modules: FrozenOrderedDict[RepoPath, FrozenList[SymbolId]]


def started(
    found: Mapping[RepoPath, Sequence[Declaration]], *, starts: Sequence[Start]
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


def _start_ran(
    start: Start, *, by: Started, first: bool
) -> FrozenList[SymbolId]:
    enclosing = (
        (by.enclosing.get(start),) if isinstance(start, CodeStart) else ()
    )
    return FrozenList((
        *(each for each in enclosing if each is not None),
        *(by.modules.get(start.path, ()) if first else ()),
    ))


def ran_by(
    by: Started, *, starts: Sequence[Start]
) -> FrozenOrderedSet[SymbolId]:
    firsts = FrozenOrderedDict(
        (start.path, start) for start in reversed(starts)
    )
    return FrozenOrderedSet(
        symbol_id
        for start in starts
        for symbol_id in _start_ran(
            start, by=by, first=firsts.get(start.path) == start
        )
    )


def _owners(
    ran: OrderedSet[Symbol], *, graph: Graph
) -> FrozenOrderedSet[Class]:
    scopes = FrozenOrderedSet(scope_of(symbol) for symbol in ran)
    return FrozenOrderedSet(
        owner
        for scope in scopes
        if isinstance(owner := graph.by_id.get(scope), Class)
    )


def _subclasses(owner: Class, *, tree: FileTree) -> Closure:
    return Closure(
        step=UsedBy(
            of=One(symbol=owner),
            within=all_symbols(tree),
            kinds=FrozenOrderedSet((EdgeKind.IMPLEMENTS,)),
        )
    )


def _owned(owner: Class, *, tree: FileTree) -> FrozenList[Read]:
    return FrozenList((
        Read(selection=One(symbol=owner), aspect=Aspect.BODY),
        Read(selection=One(symbol=owner), aspect=Aspect.MEMBERS),
        Read(selection=_subclasses(owner, tree=tree), aspect=Aspect.MEMBERS),
    ))


def _opened(path: RepoPath, *, tree: FileTree) -> FrozenList[Read]:
    match tree.file(path):
        case File() as file:
            return FrozenList((
                Read(selection=Exactly(file=file), aspect=Aspect.BODY),
            ))
        case _:
            return FrozenList()


def _recorded(
    own: Sequence[Read],
    *,
    symbols: Iterable[SymbolId],
    opened: Iterable[RepoPath],
    session: KeySession,
) -> FrozenList[Read]:
    graph = session.graph
    ran = FrozenOrderedSet(
        symbol
        for symbol_id in symbols
        if (symbol := graph.by_id.get(symbol_id)) is not None
    )
    return FrozenList((
        *(
            Read(selection=One(symbol=symbol), aspect=Aspect.BODY)
            for symbol in ran
        ),
        *(
            read
            for owner in _owners(ran, graph=graph)
            for read in _owned(owner, tree=session.tree)
        ),
        *own,
        *(read for path in opened for read in _opened(path, tree=session.tree)),
    ))


def static_reads(test: File, *, tree: FileTree) -> FrozenList[Read]:
    uses = Uses(of=Defines(of=Exactly(file=test)), within=all_symbols(tree))
    return FrozenList((
        Read(selection=Exactly(file=test), aspect=Aspect.BODY),
        Read(selection=Closure(step=uses), aspect=Aspect.BODY),
    ))


def _in_classes(scope: SymbolId | None, *, graph: Graph) -> bool:
    return scope is None or _in_class(graph.by_id.get(scope), graph=graph)


def _in_class(symbol: Symbol | None, *, graph: Graph) -> bool:
    match symbol:
        case Class(id=symbol_id, parent=parent) if (
            symbol_id.name.startswith(COLLECTED_CLASS)
            and _constructor(symbol_id) not in graph.by_id
        ):
            return _in_classes(parent, graph=graph)
        case _:
            return False


def _constructor(owner: SymbolId) -> SymbolId:
    return SymbolId(path=owner.path, qualname=owner.qualname.child(CONSTRUCTOR))


def _collected(symbol: Symbol, *, graph: Graph) -> bool:
    match symbol:
        case Function(id=symbol_id, parent=parent):
            return symbol_id.name.startswith(COLLECTED) and _in_classes(
                parent, graph=graph
            )
        case _:
            return False


def _inherits(symbol: Symbol, *, graph: Graph) -> bool:
    return isinstance(symbol, Class) and bool(
        of_kinds(
            FrozenList(graph.uses.get(symbol.id, ())),
            kinds=(EdgeKind.IMPLEMENTS,),
        )
    )


def file_cases(test: RepoPath, *, graph: Graph) -> FrozenList[CaseName] | None:
    defined = graph.defines.get(test, FrozenOrderedSet())
    if any(_inherits(each, graph=graph) for each in defined):
        return None
    named = FrozenList(
        case_name(each, case=None, graph=graph)
        for each in defined
        if _collected(each, graph=graph)
    )
    names = FrozenList(each for each in named if each is not None)
    return names if names and len(names) == len(named) else None


def noted_recording(
    test: RepoPath, *, content: Digest, ran: Sequence[CaseRan | None]
) -> Recording | None:
    match found := FrozenList(each for each in ran if each is not None):
        case [first, *_] if len(found) == len(ran):
            return Recording(
                test=test,
                content=content,
                commit=NOTED,
                module=first.module,
                cases=FrozenList(each.case for each in found),
            )
        case _:
            return None


def _own(test: Symbol) -> FrozenList[Read]:
    return FrozenList((Read(selection=One(symbol=test), aspect=Aspect.BODY),))


def _static_case(test: Symbol, *, tree: FileTree) -> FrozenList[Read]:
    uses = Uses(of=One(symbol=test), within=all_symbols(tree))
    return FrozenList((
        *_own(test),
        Read(selection=Closure(step=uses), aspect=Aspect.BODY),
    ))


def reads_for_case(
    test: Symbol, *, ran: CaseRan | None, session: KeySession
) -> FrozenList[Read]:
    if ran is None:
        return _static_case(test, tree=session.tree)
    module, case = ran.module, ran.case
    return _recorded(
        _own(test),
        symbols=chain(module.symbols, case.symbols),
        opened=chain(module.opened, case.opened),
        session=session,
    )


def reads_for_named(
    file: File, *, ran: CaseRan | None, session: KeySession
) -> FrozenList[Read]:
    match ran, session.graph.by_id.get(_toplevel(file.path)):
        case (None, _) | (_, None):
            return static_reads(file, tree=session.tree)
        case found, toplevel:
            return reads_for_case(toplevel, ran=found, session=session)
