import os
from dataclasses import replace
from itertools import chain
from typing import Protocol, final
lazy from collections.abc import Iterable, Mapping, Sequence
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.core import holds, keys, selection, symbols
from librarian.core.holds import fingerprint, fingerprints
from librarian.core.keys import KeySession
from librarian.core.packages import DuplicatePackage
from librarian.core.reaches import covering, unit_keys, unit_reads
from librarian.core.recordings import coverages, covered_keys, reads_for_test
from librarian.core.resync import Since, resync_paths
from librarian.core.tree import FileTree, InvalidPath
from librarian.core.units import (
    Composed,
    InFile,
    Recorded,
    TestCase,
    Unsupported,
)
from librarian.shell.application import Librarian
lazy from librarian.core.affects import RecordedTest
lazy from librarian.core.digests import Digest
lazy from librarian.core.indexers import IndexPlan
lazy from librarian.core.outcomes import Noted, Observed
lazy from librarian.core.recordings import Coverages, Recording
lazy from librarian.core.resync import Synced
lazy from librarian.core.sync import Refresh
lazy from librarian.core.tree import File, RepoPath, Untracked
lazy from librarian.core.units import Subject, Unit
lazy from librarian.shell.wire import WireRecording


class Recordings(Protocol):
    def recording(self, test: RepoPath) -> Recording | None: ...

    def recorded_tests(
        self, symbol_ids: Iterable[symbols.SymbolId], /
    ) -> FrozenList[RecordedTest]: ...

    def synced(self) -> Synced: ...


class Notes(Protocol):
    def get(self, about: Digest) -> WireRecording | None: ...


class Outcomes(Protocol):
    def put(self, key: keys.Key, *, observed: Observed) -> None: ...

    def get(self, key: keys.Key) -> Noted | None: ...


class Application(Protocol):
    @property
    def graph(self) -> Recordings: ...

    @property
    def notes(self) -> Notes: ...

    @property
    def outcomes(self) -> Outcomes: ...

    def refresh(self) -> Refresh: ...

    def build_index(self) -> IndexPlan: ...

    def keys(
        self, *, since: Since | None = None
    ) -> KeySession | InvalidPath | DuplicatePackage: ...


class Opener(Protocol):
    def __call__(
        self, start: Path, *, environment: Mapping[str, str]
    ) -> Application | None: ...


def _recorded_path(subject: Subject) -> RepoPath | None:
    match subject:
        case InFile(file=file):
            return file.path
        case TestCase(test=test):
            return test.id.path
        case _:
            return None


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

    def _shared(self, content: Digest) -> Recording | None:
        found = self.librarian.notes.get(content)
        return found.recording if found is not None else None

    def _recordings(
        self, paths: Iterable[RepoPath]
    ) -> FrozenOrderedDict[RepoPath, Recording]:
        graph = self.librarian.graph
        contents = FrozenOrderedDict(
            (path, content)
            for path in paths
            if (content := self.session.content(path)) is not None
        )
        local = FrozenOrderedSet(
            each.test
            for each in graph.recorded_tests(())
            if contents.get(each.test) == each.content
        )
        found = (
            (
                path,
                graph.recording(path)
                if path in local
                else self._shared(content),
            )
            for path, content in contents.items()
        )
        return FrozenOrderedDict(
            (path, each)
            for path, each in found
            if each is not None and each.test == path
        )

    def _case_recordings(
        self, paths: Iterable[RepoPath]
    ) -> FrozenOrderedDict[RepoPath, Recording]:
        wanted = FrozenList(paths)
        current = self._recordings(wanted)
        graph = self.librarian.graph
        found = (
            (path, current.get(path) or graph.recording(path))
            for path in wanted
        )
        return FrozenOrderedDict(
            (path, each) for path, each in found if each is not None
        )

    def outcome(self, key: keys.Key) -> Noted | None:
        return self.librarian.outcomes.get(key)

    def observe(self, key: keys.Key, *, observed: Observed) -> None:
        self.librarian.outcomes.put(key, observed=observed)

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
                read.selection, tree=self.tree, graph=self.session.graph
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

    def _unit_reads(
        self, unit: Unit, *, recordings: Mapping[RepoPath, Recording]
    ) -> FrozenList[holds.Read] | Unsupported | selection.UnknownName:
        match unit_reads(unit, recordings=recordings, session=self.session):
            case Unsupported() as unsupported:
                return unsupported
            case reads:
                missing = self._unknown(reads)
                return missing if missing is not None else reads

    def _recorded_paths(
        self, units: Sequence[Unit]
    ) -> FrozenOrderedSet[RepoPath]:
        if any(isinstance(unit.check.reach, Composed) for unit in units):
            return FrozenOrderedSet(self.session.digests)
        return FrozenOrderedSet(
            path
            for unit in units
            if isinstance(unit.check.reach, Recorded)
            and (path := _recorded_path(unit.subject)) is not None
        )

    def unit_keys(
        self, units: Iterable[Unit]
    ) -> FrozenOrderedDict[
        Unit, keys.Key | Unsupported | selection.UnknownName
    ]:
        wanted = FrozenList(units)
        recordings = self._case_recordings(self._recorded_paths(wanted))
        covered = covering(
            wanted, recordings=recordings, graph=self.session.graph
        )
        tests = FrozenOrderedSet(
            test for each in covered.values() for test in each
        )
        found = FrozenOrderedDict(
            (unit, self._unit_reads(unit, recordings=recordings))
            for unit in FrozenOrderedSet((*wanted, *tests))
        )
        known = unit_keys(
            FrozenOrderedDict(
                (unit, reads)
                for unit, reads in found.items()
                if isinstance(reads, FrozenList)
            ),
            covered=covered,
            session=self.session,
        )
        failed = (
            (unit, reads)
            for unit, reads in found.items()
            if not isinstance(reads, FrozenList)
        )
        asked = FrozenOrderedSet(wanted)
        return FrozenOrderedDict(
            (unit, each)
            for unit, each in chain(known.items(), failed)
            if unit in asked
        )
