from contextlib import contextmanager
from itertools import chain
from operator import attrgetter
from typing import Final, final
lazy from collections.abc import Generator, Iterable
lazy from pathlib import Path

from std.codec import Json
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record, stateful
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.closures import reachable
from librarian.core.digests import (
    Digest,
    Mode,
    SourceFile,
    content_digest,
)
from librarian.core.tree import RepoPath, parse_path
from librarian.shell.history_graph import (
    ANALYSIS,
    DEFINITION,
    Projection,
    project,
)
from librarian.shell.history_objects import (
    HistoryError,
    Object,
    Update,
    restored,
)
from librarian.shell.infrastructure.graph import SQLiteHistory
from librarian.shell.infrastructure.shared.database import connect
lazy from librarian.core.edges import Edge
lazy from librarian.core.indexers import IndexPlan
lazy from librarian.core.keys import Snapshot
lazy from librarian.core.symbols import SymbolId
lazy from librarian.shell.history_objects import Store
lazy from librarian.shell.infrastructure.history_git import GitHistory

BLOB: Final = b"librarian/blob/1\0"


@final
@record
class HistoricalView:
    id: Digest
    session: Snapshot
    plan: IndexPlan | None
    versions: FrozenOrderedDict[SymbolId, Digest]
    projection: Digest | None

    def version(self, name: SymbolId) -> Digest | None:
        return self.versions.get(name)

    def dependencies(self, name: SymbolId) -> OrderedSequence[Edge] | None:
        if name not in self.versions:
            return None
        return FrozenList.of(self.session.graph.uses.get(name, ()))

    def dependents(self, name: SymbolId) -> OrderedSequence[Edge] | None:
        if name not in self.versions:
            return None
        return FrozenList.of(self.session.graph.users.get(name, ()))


@final
@record
class Observation:
    context: str
    snapshot: Snapshot
    plan: IndexPlan | None = None
    projection: Digest | None = None

    def project(
        self,
        source: Digest,
        *,
        files: Iterable[SourceFile],
    ) -> Projection:
        if (
            FrozenOrderedDict.of_pairs(
                (file.path, file.digest()) for file in files
            )
            != self.snapshot.project_files
        ):
            raise HistoryError(
                reason="Analysis does not match the recorded source"
            )
        return project(
            self.snapshot,
            source=source,
            context=self.context,
            plan=self.plan,
            projection=self.projection,
        )


@final
@record
class RevisionInfo:
    author: str
    message: str


@final
@record
class Revision:
    source: Digest
    info: RevisionInfo
    parents: FrozenList[Digest]


@final
@record
class _Entry:
    path: RepoPath
    mode: Mode
    blob: Digest


@final
@record
class _Source:
    entries: FrozenList[_Entry]


SOURCE: Final = Json(_Source)
REVISION: Final = Json(Revision)


def _manifest(
    files: OrderedSequence[SourceFile],
    blobs: OrderedMapping[RepoPath, tuple[Mode, Object]],
) -> Object:
    if len(blobs) != len(files) or any(
        parse_path(str(path)) != path
        or "\0" in str(path)
        or any(
            RepoPath(parts=path.parts[:end]) in blobs
            for end in range(1, len(path.parts))
        )
        for path in blobs
    ):
        raise HistoryError(reason="Invalid or duplicate source path")
    entries = FrozenList.of(
        _Entry(path=path, mode=mode, blob=blob.id)
        for path, (mode, blob) in blobs.items()
    )
    return Object.encoded(_Source(entries=entries), codec=SOURCE)


@final
@record
class Advance:
    branch: str
    expected: Digest | None
    parents: FrozenList[Digest] = FrozenList()

    def ancestry(self) -> FrozenList[Digest]:
        if not self.parents and self.expected is not None:
            return FrozenList(self.expected)
        if self.expected is not None and self.expected not in self.parents:
            raise HistoryError(reason="The current tip must be a parent")
        if len(FrozenOrderedSet.of(self.parents)) != len(self.parents):
            raise HistoryError(reason="Duplicate revision parent")
        return self.parents


def _view(source: Digest, context: str) -> str:
    return f"views/{source}/{content_digest(context.encode())}"


def _head(branch: str) -> str:
    if not branch:
        raise HistoryError(reason="Missing branch name")
    return f"heads/{branch}"


@final
@stateful
class History:
    _store: Store

    @classmethod
    @contextmanager
    def sqlite(cls, path: Path) -> Generator[History]:
        with connect(path) as db:
            yield cls(_store=SQLiteHistory(db=db))

    @classmethod
    def git(cls, path: Path) -> History:
        return cls(_store=GitHistory.open(path))

    def tip(self, branch: str) -> Digest | None:
        return self._store.target(_head(branch))

    def revision(self, key: Digest) -> Revision:
        return restored(self._store, key, codec=REVISION)

    def _file(self, entry: _Entry) -> SourceFile:
        data = self._store.read(entry.blob)
        if not data.startswith(BLOB):
            raise HistoryError(reason="Expected file data")
        return SourceFile(
            path=entry.path, mode=entry.mode, data=data.removeprefix(BLOB)
        )

    def _source(self, source: Digest) -> _Source:
        return restored(self._store, source, codec=SOURCE)

    def files(self, key: Digest) -> OrderedSequence[SourceFile]:
        source = self._source(self.revision(key).source)
        return FrozenList.of(map(self._file, source.entries))

    def record(
        self,
        advance: Advance,
        *,
        info: RevisionInfo,
        files: Iterable[SourceFile],
        observation: Observation | None = None,
    ) -> Digest:
        ancestry = advance.ancestry()
        for parent in ancestry:
            _ = self.revision(parent)
        ordered_files = sorted(files, key=attrgetter("path"))
        ordered = FrozenList.of(ordered_files)
        blobs = FrozenOrderedDict.of_pairs(
            (file.path, (file.mode, Object.of(BLOB + file.data)))
            for file in ordered
        )
        source = _manifest(ordered, blobs)
        revision = Revision(source=source.id, info=info, parents=ancestry)
        commit = Object.encoded(revision, codec=REVISION)
        update = Update(
            name=_head(advance.branch),
            expected=advance.expected,
            target=commit.id,
        )
        objects = chain((blob for _, blob in blobs.values()), (source, commit))
        if observation is None:
            self._store.publish((update,), objects=objects)
        else:
            graph = observation.project(source.id, files=ordered)
            self._publish(
                graph,
                name=_view(source.id, observation.context),
                updates=(update,),
                objects=objects,
            )
        return commit.id

    def _publish(
        self,
        graph: Projection,
        *,
        name: str,
        updates: Iterable[Update] = (),
        objects: Iterable[Object] = (),
    ) -> None:
        if self._store.target(name) == graph.analysis.id:
            if updates:
                self._store.publish(updates, objects=objects)
            return
        attach = Update(name=name, expected=None, target=graph.analysis.id)
        self._store.publish(
            (*updates, attach),
            objects=chain(objects, graph.terms, (graph.analysis,)),
        )

    def analyze(self, key: Digest, observation: Observation) -> Digest:
        source = self.revision(key).source
        files = map(self._file, self._source(source).entries)
        graph = observation.project(source, files=files)
        self._publish(graph, name=_view(source, observation.context))
        return graph.analysis.id

    def current(self, branch: str, *, context: str) -> HistoricalView | None:
        tip = self.tip(branch)
        return self.view(tip, context=context) if tip is not None else None

    def view(self, key: Digest, *, context: str) -> HistoricalView | None:
        source = self.revision(key).source
        selected = self._store.target(_view(source, context))
        if selected is None:
            return None
        analysis = restored(self._store, selected, codec=ANALYSIS)
        if analysis.source != source or analysis.context != context:
            raise HistoryError(
                reason="Wrong analysis for source or build context"
            )
        items = FrozenList.of(
            restored(self._store, digest, codec=DEFINITION)
            for digest in analysis.definitions
        )
        return HistoricalView(
            id=selected,
            session=analysis.restore(items),
            plan=analysis.plan,
            projection=analysis.projection,
            versions=FrozenOrderedDict.of_pairs(
                (item.name, item.version) for item in items
            ),
        )

    def _parents(self, key: Digest) -> FrozenOrderedSet[Digest]:
        return FrozenOrderedSet.of(self.revision(key).parents)

    def _objects(self, heads: OrderedSet[Digest]) -> FrozenOrderedSet[Digest]:
        revisions = FrozenOrderedSet.of(
            key for key, _ in reachable(heads, links=self._parents)
        )
        sources = FrozenOrderedSet.of(
            self.revision(key).source for key in revisions
        )
        blobs = FrozenOrderedSet.of(
            entry.blob for key in sources for entry in self._source(key).entries
        )
        return revisions | sources | blobs

    def copy_to(self, destination: History) -> None:
        roots = self._store.roots()
        present = destination._store.roots()
        updates = FrozenList.of(
            Update(name=name, expected=None, target=key)
            for name, key in roots.items()
            if present.get(name) != key
        )
        if not updates:
            return
        sources = self._objects(
            FrozenOrderedSet.of(
                key for name, key in roots.items() if name.startswith("heads/")
            )
        )
        analyses = FrozenOrderedSet.of(
            key for name, key in roots.items() if name.startswith("views/")
        )
        terms = FrozenOrderedSet.of(
            term
            for key in analyses
            for term in restored(self._store, key, codec=ANALYSIS).definitions
        )
        ids = sources | analyses | terms
        destination._store.publish(
            updates,
            objects=(Object(id=key, data=self._store.read(key)) for key in ids),
        )
