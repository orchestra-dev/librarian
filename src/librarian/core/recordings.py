from itertools import chain
from typing import assert_never, final
lazy from collections.abc import Iterable, Mapping, Sequence

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedSet

from librarian.core.digests import Digest
from librarian.core.edges import EdgeKind
from librarian.core.grouping import group
from librarian.core.holds import (
    Aspect,
    CheckRun,
    Commit,
    Read,
    digested,
    keyed,
    read_digests,
)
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
    SymbolId,
    body_of,
    declarations,
    scope_of,
)
from librarian.core.tree import File, RepoPath
lazy from librarian.core.keys import Key, KeySession
lazy from librarian.core.selection import Graph
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.tree import FileTree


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
class Recording:
    test: RepoPath
    content: Digest
    commit: Commit
    cases: FrozenList[CaseRecording]

    @property
    def symbols(self) -> FrozenOrderedSet[SymbolId]:
        return FrozenOrderedSet(
            symbol for each in self.cases for symbol in each.symbols
        )

    @property
    def opened(self) -> FrozenOrderedSet[RepoPath]:
        return FrozenOrderedSet(
            path for each in self.cases for path in each.opened
        )

    def case(self, test: SymbolId, *, case: str | None) -> CaseRecording | None:
        return next(
            (
                each
                for each in self.cases
                if each.test == test and each.case == case
            ),
            None,
        )

    @property
    def module(self) -> CaseRecording | None:
        return self.case(SymbolId(path=self.test, qualname=TOPLEVEL), case=None)

    @property
    def tests(self) -> FrozenList[CaseRecording]:
        return FrozenList(
            each for each in self.cases if each.test.qualname != TOPLEVEL
        )

    def running(self, symbol: SymbolId) -> FrozenList[CaseRecording]:
        module = self.module
        if module is not None and symbol in module.symbols:
            return self.tests
        return FrozenList(each for each in self.tests if symbol in each.symbols)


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


def _file_ran(
    path: RepoPath, *, found: Sequence[Declaration], starts: Sequence[Start]
) -> FrozenList[SymbolId]:
    if not starts:
        return FrozenList()
    return FrozenList((
        *(
            _enclosing(found, start=start)
            for start in starts
            if isinstance(start, CodeStart)
        ),
        *_module(path, found=found),
    ))


type Declared = FrozenOrderedDict[RepoPath, FrozenList[Declaration]]


def declared(symbols: Sequence[Symbol]) -> Declared:
    return FrozenOrderedDict(
        (path, declarations(FrozenList(found)))
        for path, found in group(
            FrozenList((each.id.path, each) for each in symbols)
        ).items()
    )


def ran(
    found: Mapping[RepoPath, Sequence[Declaration]], *, starts: Sequence[Start]
) -> FrozenOrderedSet[SymbolId]:
    started = group(FrozenList((start.path, start) for start in starts))
    return FrozenOrderedSet(
        symbol_id
        for path, held in found.items()
        for symbol_id in _file_ran(
            path, found=held, starts=FrozenList(started.get(path, ()))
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


def _static(test: File, *, tree: FileTree) -> FrozenList[Read]:
    uses = Uses(of=Defines(of=Exactly(file=test)), within=all_symbols(tree))
    return FrozenList((
        Read(selection=Exactly(file=test), aspect=Aspect.BODY),
        Read(selection=Closure(step=uses), aspect=Aspect.BODY),
    ))


def reads_for_test(
    test: File, *, recording: Recording | None, session: KeySession
) -> FrozenList[Read]:
    match recording:
        case Recording(content=content) if content == session.content(
            test.path
        ):
            return _recorded(
                (Read(selection=Exactly(file=test), aspect=Aspect.BODY),),
                symbols=recording.symbols,
                opened=recording.opened,
                session=session,
            )
        case _:
            return _static(test, tree=session.tree)


def _own(test: Symbol) -> FrozenList[Read]:
    return FrozenList((
        Read(selection=One(symbol=test), aspect=Aspect.SIGNATURE),
        Read(selection=One(symbol=test), aspect=Aspect.BODY),
    ))


def _static_case(test: Symbol, *, tree: FileTree) -> FrozenList[Read]:
    uses = Uses(of=One(symbol=test), within=all_symbols(tree))
    return FrozenList((
        *_own(test),
        Read(selection=Closure(step=uses), aspect=Aspect.BODY),
    ))


def _fresh(recorded: CaseRecording, *, graph: Graph) -> bool:
    current = graph.by_id.get(recorded.test)
    return current is not None and body_of(current) == recorded.body


def _ran(
    recording: Recording | None,
    *,
    test: SymbolId,
    case: str | None,
    graph: Graph,
) -> FrozenList[CaseRecording] | None:
    if recording is None:
        return None
    own, module = recording.case(test, case=case), recording.module
    found = FrozenList(each for each in (module, own) if each is not None)
    if own is None or not all(_fresh(each, graph=graph) for each in found):
        return None
    return found


def reads_for_case(
    test: Symbol,
    *,
    case: str | None,
    recording: Recording | None,
    session: KeySession,
) -> FrozenList[Read]:
    found = _ran(recording, test=test.id, case=case, graph=session.graph)
    if found is None:
        return _static_case(test, tree=session.tree)
    return _recorded(
        _own(test),
        symbols=(symbol for each in found for symbol in each.symbols),
        opened=(path for each in found for path in each.opened),
        session=session,
    )


@final
@record
class Covered:
    symbol: Symbol
    tests: FrozenOrderedSet[File]


@final
@record
class Uncovered:
    symbol: Symbol


type Coverage = Covered | Uncovered


@final
@record
class Coverages:
    recordings: FrozenOrderedDict[File, Recording]
    symbols: FrozenList[Coverage]


def _coverage(symbol: Symbol, *, tests: OrderedSet[File]) -> Coverage:
    if not tests:
        return Uncovered(symbol=symbol)
    return Covered(symbol=symbol, tests=FrozenOrderedSet(tests))


def coverages(
    symbols: Sequence[Symbol],
    *,
    recordings: Sequence[Recording],
    tree: FileTree,
) -> Coverages:
    tests = FrozenOrderedDict(
        (test, recording)
        for recording in recordings
        if isinstance(test := tree.file(recording.test), File)
    )
    ran = group(
        FrozenList(
            (symbol_id, test)
            for test, recording in tests.items()
            for symbol_id in recording.symbols
        )
    )
    return Coverages(
        recordings=tests,
        symbols=FrozenList(
            _coverage(symbol, tests=ran.get(symbol.id, FrozenOrderedSet()))
            for symbol in symbols
        ),
    )


def _tests(coverage: Coverage) -> OrderedSet[File]:
    match coverage:
        case Covered(tests=tests):
            return tests
        case Uncovered():
            return FrozenOrderedSet()
        case _:
            assert_never(coverage)


def covered_keys(
    run: CheckRun, *, coverages: Coverages, session: KeySession
) -> FrozenOrderedDict[Symbol, Key]:
    tested = FrozenOrderedDict(
        (test, reads_for_test(test, recording=recording, session=session))
        for test, recording in coverages.recordings.items()
    )
    owned = FrozenOrderedDict(
        (each, Read(selection=One(symbol=each.symbol), aspect=Aspect.BODY))
        for each in coverages.symbols
    )
    digests = read_digests(
        FrozenList(chain(owned.values(), *tested.values())), session=session
    )
    tests = FrozenOrderedDict(
        (
            test,
            keyed(
                run,
                reads=digested(reads, digests=digests),
                provenance=session.provenance,
            ),
        )
        for test, reads in tested.items()
    )
    return FrozenOrderedDict(
        (
            each.symbol,
            keyed(
                run,
                reads=FrozenList((
                    *digested((own,), digests=digests),
                    *(
                        key
                        for test in _tests(each)
                        if (key := tests.get(test)) is not None
                    ),
                )),
                provenance=session.provenance,
            ),
        )
        for each, own in owned.items()
    )
