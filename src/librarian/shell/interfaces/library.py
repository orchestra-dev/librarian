import os
from dataclasses import replace
from itertools import chain
from typing import Protocol, final
lazy from collections.abc import Iterable, Mapping, Sequence
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedSet

from librarian.core import holds, keys, selection, symbols
from librarian.core.holds import fingerprint, fingerprints
from librarian.core.keys import KeySession
from librarian.core.packages import DuplicatePackage
from librarian.core.reaches import (
    covered_symbols,
    recording_paths,
    unit_keys,
    wanted_recordings,
)
from librarian.core.recordings import (
    CaseRan,
    FileName,
    coverages,
    covered_keys,
    listed_names,
    noted_recording,
    reads_for_test,
)
from librarian.core.resync import Since, resync_paths
from librarian.core.tree import FileTree, InvalidPath
from librarian.shell.application import Librarian
lazy from librarian.core.affects import RecordedTest
lazy from librarian.core.digests import Digest
lazy from librarian.core.indexers import IndexPlan
lazy from librarian.core.outcomes import Noted, Observed
lazy from librarian.core.reaches import UnitKey
lazy from librarian.core.recordings import (
    CaseId,
    CaseName,
    CaseRecording,
    Coverages,
    ModuleName,
    ModuleRecording,
    Recording,
)
lazy from librarian.core.resync import Synced
lazy from librarian.core.sync import Refresh
lazy from librarian.core.tree import File, RepoPath, Untracked
lazy from librarian.core.units import Unit
lazy from librarian.shell.application import OutcomeStore


class Recordings(Protocol):
    def recording(self, test: RepoPath) -> Recording | None: ...

    def recorded_tests(
        self, symbol_ids: Iterable[symbols.SymbolId], /
    ) -> FrozenList[RecordedTest]: ...

    def synced(self) -> Synced: ...


class Notes(Protocol):
    def put(self, recordings: Sequence[Recording]) -> None: ...

    def case(self, name: CaseName) -> CaseRecording | None: ...

    def cases(self, name: FileName) -> FrozenList[CaseId] | None: ...

    def module(self, name: ModuleName) -> ModuleRecording | None: ...


class Application(Protocol):
    @property
    def graph(self) -> Recordings: ...

    @property
    def notes(self) -> Notes: ...

    @property
    def outcomes(self) -> OutcomeStore: ...

    def refresh(self) -> Refresh: ...

    def build_index(self) -> IndexPlan: ...

    def keys(
        self, *, since: Since | None = None
    ) -> KeySession | InvalidPath | DuplicatePackage: ...


class Opener(Protocol):
    def __call__(
        self, start: Path, *, environment: Mapping[str, str]
    ) -> Application | None: ...


@final
@record
class Keys:
    session: KeySession
    synced: Synced
    librarian: Application

    @classmethod
    def at(
        cls, repo: Path, *, open_application: Opener = Librarian.at
    ) -> Keys | InvalidPath | DuplicatePackage | None:
        match open_application(repo, environment=os.environ):
            case None:
                return None
            case librarian:
                return cls.opened(librarian)

    @classmethod
    def opened(
        cls, librarian: Application
    ) -> Keys | InvalidPath | DuplicatePackage:
        _ = librarian.build_index()
        _ = librarian.refresh()
        synced = librarian.graph.synced()
        match librarian.keys():
            case InvalidPath() | DuplicatePackage() as failed:
                return failed
            case session:
                return cls(session=session, synced=synced, librarian=librarian)

    def refreshed(self) -> Keys | InvalidPath | DuplicatePackage:
        librarian = self.librarian
        _ = librarian.build_index()
        _ = librarian.refresh()
        synced = librarian.graph.synced()
        match resync_paths(self.synced, after=synced):
            case FrozenOrderedSet() as changed:
                since = Since(session=self.session, changed=changed)
            case _:
                since = None
        match librarian.keys(since=since):
            case InvalidPath() | DuplicatePackage() as failed:
                return failed
            case session:
                return replace(self, session=session, synced=synced)

    @property
    def key_format(self) -> str:
        return self.session.provenance.key_format

    @property
    def tree(self) -> FileTree:
        return self.session.tree

    @property
    def all_symbols(self) -> selection.Defines:
        return selection.all_symbols(self.tree)

    def symbols_in(self, file: File) -> FrozenList[symbols.Symbol] | Untracked:
        return self.session.symbols_in(file)

    def owner(self, file: File, *, line: int) -> symbols.Symbol | Untracked:
        return self.session.owner(file, line=line)

    def _recordings(
        self, paths: Iterable[RepoPath]
    ) -> FrozenOrderedDict[RepoPath, Recording]:
        graph = self.librarian.graph
        contents = FrozenOrderedDict(
            (path, content)
            for path in paths
            if (content := self.session.content(path)) is not None
        )
        current = (
            each.test
            for each in graph.recorded_tests(())
            if contents.get(each.test) == each.content
        )
        local = FrozenOrderedDict(
            (path, found)
            for path in current
            if (found := graph.recording(path)) is not None
        )
        noted = FrozenOrderedDict(
            (path, self._noted(path, content=content))
            for path, content in contents.items()
            if path not in local
        )
        return local | FrozenOrderedDict(
            (path, found) for path, found in noted.items() if found is not None
        )

    def recording(self, path: RepoPath) -> Recording | None:
        return self._recordings((path,)).get(path)

    def _noted(self, path: RepoPath, *, content: Digest) -> Recording | None:
        listed = self.librarian.notes.cases(
            FileName(path=path, content=content)
        )
        names = (
            listed_names(listed, graph=self.session.graph)
            if listed is not None
            else None
        )
        return (
            noted_recording(
                path, content=content, ran=FrozenList(map(self._ran, names))
            )
            if names is not None
            else None
        )

    def _covering_recordings(
        self, covered: OrderedSet[symbols.SymbolId]
    ) -> FrozenOrderedDict[RepoPath, Recording]:
        graph = self.librarian.graph
        digests = self.session.digests
        recorded = graph.recorded_tests(covered)
        current = FrozenOrderedSet(
            each.test
            for each in recorded
            if self.session.content(each.test) == each.content
        )
        local = FrozenOrderedDict(
            (path, found)
            for path in recording_paths(
                covered,
                recorded=FrozenList(
                    each for each in recorded if each.test in current
                ),
            )
            if (found := graph.recording(path)) is not None
        )
        noted = (
            (path, self._noted(path, content=content))
            for path in digests
            if path not in current
            and (content := self.session.content(path)) is not None
        )
        return local | FrozenOrderedDict(
            (path, found)
            for path, found in noted
            if found is not None
            and any(found.running(symbol) for symbol in covered)
        )

    def _ran(self, name: CaseName) -> CaseRan | None:
        notes = self.librarian.notes
        match notes.case(name), notes.module(name.module_name):
            case (None, _) | (_, None):
                return None
            case case, module:
                return CaseRan(module=module, case=case)

    def outcomes(
        self, wanted: Iterable[keys.Key]
    ) -> FrozenOrderedDict[keys.Key, Noted | None]:
        return self.librarian.outcomes.noted(wanted)

    def outcome(self, key: keys.Key) -> Noted | None:
        return self.outcomes((key,)).get(key)

    def observe(self, key: keys.Key, *, observed: Observed) -> None:
        self.observe_all(FrozenOrderedDict(((key, observed),)))

    def observe_all(self, observed: Mapping[keys.Key, Observed]) -> None:
        self.librarian.outcomes.put(observed)

    def test_key(self, run: holds.CheckRun, *, test: File) -> keys.Key:
        recording = self._recordings((test.path,)).get(test.path)
        return self._fingerprint(
            run,
            reads=reads_for_test(
                test, recording=recording, session=self.session
            ),
        )

    def coverages(self, subjects: Iterable[symbols.Symbol]) -> Coverages:
        wanted = FrozenList(subjects)
        ids = FrozenOrderedSet(each.id for each in wanted)
        found = self._recordings(self.session.digests).values()
        return coverages(
            wanted,
            recordings=FrozenList(
                each for each in found if not ids.isdisjoint(each.symbols)
            ),
            tree=self.tree,
        )

    def covered_keys(
        self, run: holds.CheckRun, *, coverages: Coverages
    ) -> FrozenOrderedDict[symbols.Symbol, keys.Key]:
        return covered_keys(run, coverages=coverages, session=self.session)

    def key(
        self, run: holds.CheckRun, *, reads: Sequence[holds.Read]
    ) -> keys.Key | selection.UnknownName:
        claimed = holds.Claimed(run=run, reads=FrozenList(reads))
        (found,) = self.keys((claimed,)).values()
        return found

    def _fingerprint(
        self, run: holds.CheckRun, *, reads: Sequence[holds.Read]
    ) -> keys.Key:
        claimed = holds.Claimed(run=run, reads=FrozenList(reads))
        return fingerprint(claimed.claim, session=self.session)

    def _unknown(
        self, reads: Iterable[holds.Read]
    ) -> selection.UnknownName | None:
        unknown = (
            missing
            for read in reads
            for missing in selection.unknown_names(
                read.selection, graph=self.session.graph
            )
        )
        return next(unknown, None)

    def keys(
        self, claims: Iterable[holds.Claimed]
    ) -> FrozenOrderedDict[holds.Claimed, keys.Key | selection.UnknownName]:
        unknown = FrozenOrderedDict(
            (claimed, self._unknown(claimed.reads)) for claimed in claims
        )
        known = fingerprints(
            FrozenList(
                claimed
                for claimed, missing in unknown.items()
                if missing is None
            ),
            session=self.session,
        )
        unresolved = (
            (claimed, missing)
            for claimed, missing in unknown.items()
            if missing is not None
        )
        return FrozenOrderedDict(chain(known.items(), unresolved))

    def unit_keys(
        self, units: Iterable[Unit]
    ) -> FrozenOrderedDict[Unit, UnitKey]:
        wanted = FrozenList(units)
        covered = covered_symbols(wanted)
        recordings = (
            self._covering_recordings(covered)
            if covered
            else FrozenOrderedDict[RepoPath, Recording]()
        )
        names = wanted_recordings(
            wanted, recordings=recordings, session=self.session
        )
        return unit_keys(
            wanted,
            recordings=recordings,
            ran=FrozenOrderedDict(
                (name, ran)
                for name in names
                if (ran := self._ran(name)) is not None
            ),
            session=self.session,
        )
