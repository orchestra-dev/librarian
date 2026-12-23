from enum import Enum, auto
from typing import Final, final
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSet

from librarian.core import selection
from librarian.core.analyzers import subject_path
from librarian.core.declared_reads import Reach
from librarian.core.edges import ALL_SITES, EdgeKind
from librarian.core.grouping import group
from librarian.core.holds import Aspect, Read, read_digests
from librarian.core.python_bindings import ModuleName
from librarian.core.reaches import candidates, keying, test_subjects
from librarian.core.symbols import QualName, parse_qualname
from librarian.core.tree import File, Role
from librarian.core.units import NamedTest, TestCase
lazy from librarian.core.keys import Key, Part, Snapshot
lazy from librarian.core.recordings import Recording
lazy from librarian.core.symbols import Symbol, SymbolId
lazy from librarian.core.tree import RepoPath

CALLS: Final = FrozenOrderedSet[EdgeKind]((EdgeKind.CALL,))


class CoverageEvidence(Enum):
    DIRECT_CALL = auto()
    RECORDED = auto()


@final
@record
class TestCoverage:
    subject: NamedTest | TestCase
    evidence: FrozenOrderedSet[CoverageEvidence]


def _recorded(
    subject: NamedTest | TestCase,
    *,
    symbol: SymbolId,
    recording: Recording,
) -> bool:
    return symbol in recording.module.symbols or any(
        symbol in case.symbols
        and (isinstance(subject, NamedTest) or case.test == subject.test.id)
        for case in recording.cases
    )


def _inside(path: RepoPath, *, part: Part) -> bool:
    return path.parts[: len(part.path.parts)] == part.path.parts


@final
@record
class Codebase:
    snapshot: Snapshot

    @property
    def all_symbols(self) -> selection.Defines:
        return selection.all_symbols(self.snapshot.tree)

    def files_in(self, part: Part) -> Iterator[File]:
        return (
            node
            for node in selection.tree_files(self.snapshot.tree)
            if node.role is not Role.DEPENDENCY
            and _inside(node.path, part=part)
        )

    def changed(
        self,
        after: Codebase,
        *,
        paths: Iterable[RepoPath] | None = None,
    ) -> bool:
        before = self.snapshot.files
        current = after.snapshot.files
        if paths is None:
            return before != current
        return any(before.get(path) != current.get(path) for path in paths)

    def body_digest(self, file: File) -> Key:
        read = Read(selection=selection.Exactly(file=file), aspect=Aspect.BODY)
        (digest,) = read_digests((read,), snapshot=self.snapshot).values()
        return digest

    def symbol(self, module: str, *, qualname: str) -> Symbol | None:
        match parse_qualname(qualname):
            case QualName() as name:
                query = selection.Named(
                    module=ModuleName(module), qualname=name
                )
                found = selection.select(
                    query, tree=self.snapshot.tree, graph=self.snapshot.graph
                )
                symbols = selection.symbols_of(found)
                return next(iter(symbols), None)
            case _:
                return None

    def dependencies_of(self, file: File) -> OrderedSet[File]:
        tree = self.snapshot.tree
        own = selection.Exactly(file=file)
        imports = selection.Imports(
            of=own, within=selection.Under(directory=tree.root)
        )
        targets = selection.Reached(of=selection.Defines(of=own))
        query = selection.Union(
            parts=FrozenList((
                selection.Closure(step=imports),
                selection.DefinedIn(of=targets),
            ))
        )
        return selection.files_of(
            selection.select(query, tree=tree, graph=self.snapshot.graph)
        )

    def consumers(
        self,
        files: Iterable[File],
    ) -> OrderedMapping[RepoPath, FrozenOrderedSet[File]]:
        return group(
            (source.path, consumer)
            for consumer in files
            for source in self.dependencies_of(consumer)
        )

    def tests_in(self, file: File) -> Iterator[NamedTest | TestCase]:
        return test_subjects(file, snapshot=self.snapshot)

    def covering_tests(
        self,
        symbols: Iterable[Symbol],
        *,
        part: Part,
    ) -> OrderedMapping[Symbol, FrozenList[TestCase | NamedTest]]:
        indexed = keying(Reach(self.snapshot))
        return FrozenOrderedDict(
            (
                symbol,
                FrozenList(
                    test
                    for test in candidates(symbol, keying=indexed)
                    if _inside(subject_path(test), part=part)
                ),
            )
            for symbol in FrozenOrderedSet(symbols)
        )

    def evidence(
        self,
        subject: NamedTest | TestCase,
        *,
        symbol: SymbolId,
        recordings: OrderedMapping[RepoPath, Recording | None],
    ) -> Iterator[CoverageEvidence]:
        calls = selection.used_symbols(
            kinds=CALLS, sites=ALL_SITES, graph=self.snapshot.graph
        )
        match subject:
            case TestCase(test=test) if symbol in calls(test.id):
                yield CoverageEvidence.DIRECT_CALL
            case _:
                pass
        path = subject_path(subject)
        recording = recordings.get(path)
        if (
            recording is not None
            and self.snapshot.content(path) == recording.content
            and _recorded(subject, symbol=symbol, recording=recording)
        ):
            yield CoverageEvidence.RECORDED
