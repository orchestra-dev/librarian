from functools import partial
from sqlite3 import DatabaseError
from typing import Final, final
lazy from collections.abc import Callable, Iterator
lazy from pathlib import Path

from std.codec import Json, Tags, Utf8
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
from std.result import FailureError, catching, raised
lazy from std.collections import OrderedSequence

from librarian.core.digests import Digest
from librarian.shell.claim_graph.object_archive import ObjectArchive
from librarian.shell.history_objects import Object, Roots, Update
from librarian.shell.index_wire import META
from librarian.shell.infrastructure.graph import SQLiteHistory
from librarian.shell.infrastructure.shared.database import connect
from librarian.shell.syntax import implementation_digest
lazy from librarian.core.scip import IndexManifest, IndexRevision
lazy from librarian.shell.index_wire import StoredMeta

MANIFEST: Final = "manifest"
_MODULES: Final = FrozenList(
    __name__,
    ObjectArchive.__module__,
    "librarian.shell.history_objects",
    "librarian.shell.infrastructure.graph",
    "librarian.shell.infrastructure.index.analyses",
    "librarian.shell.infrastructure.index.catalog",
    "librarian.shell.infrastructure.index.snapshots",
    "librarian.shell.infrastructure.index.store",
)
type Install = Callable[[OrderedSequence[Object]], None]


@final
@record
class _Inputs:
    location: str
    commit: str
    parser: Digest
    implementation: Digest
    sources: FrozenOrderedDict[str, Digest]
    settings: FrozenOrderedDict[str, Digest]

    def names(self) -> Iterator[str]:
        return (
            f"parses/{self.parser}/{identity}"
            for identity in self.sources.values()
        )

    def matches(self, meta: IndexManifest) -> bool:
        prior = meta.revision
        return (
            prior is not None
            and not meta.syntax_errors
            and meta.commit == self.commit
            and prior.context.parser == self.parser
            and prior.sources == self.sources
            and prior.settings == self.settings
        )


_INPUTS: Final = Json(_Inputs, tags=Tags.OMITTED)


@final
@record
class _Parses:
    inputs: _Inputs
    archive: ObjectArchive
    nodes: Path

    def _rows(self, roots: Roots) -> Roots:
        names = FrozenOrderedSet.of(self.inputs.names())
        return FrozenOrderedDict.of_pairs(
            (name, key) for name, key in roots.items() if name in names
        )

    def save(self, stored: StoredMeta) -> None:
        if not self.inputs.matches(stored.meta):
            return
        manifest = Object.encoded(stored.meta, codec=META)
        with connect(self.nodes) as db:
            store = SQLiteHistory(db=db)
            rows = self._rows(store.roots())
            if not rows:
                return
            files = FrozenOrderedDict.of_pairs(
                (key, Object(id=key, data=store.read(key)))
                for key in rows.values()
            )
        roots = rows | FrozenOrderedDict((MANIFEST, manifest.id))
        snapshots = FrozenOrderedDict.of_pairs(
            (item.id, item) for item in (*stored.snapshots, manifest)
        )
        _ = self.archive.save(roots, objects=files | snapshots)

    def restore(
        self,
        roots: Roots,
        objects: Iterator[Object],
        *,
        install: Install,
    ) -> IndexManifest | None:
        key = roots.get(MANIFEST)
        rows = self._rows(roots)
        if key is None or not rows or len(rows) + 1 != len(roots):
            return None
        payload = FrozenOrderedDict.of_pairs(
            (node.id, node.checked()) for node in objects
        )
        match payload.get(key):
            case None:
                return None
            case raw:
                text = raised(Utf8.parse(raw))
        meta = raised(META.parse(text))
        if not self.inputs.matches(meta):
            return None
        files = FrozenOrderedSet.of(rows.values())
        snapshots = FrozenOrderedSet.of(ref.digest for ref in meta.files)
        if files | snapshots | FrozenOrderedSet(key) != FrozenOrderedSet.of(
            payload
        ):
            return None
        install(
            FrozenList.of(
                Object(id=d, data=data)
                for d, data in payload.items()
                if d in snapshots
            )
        )
        with connect(self.nodes) as db:
            store = SQLiteHistory(db=db)
            store.publish(
                (
                    Update(name=name, expected=None, target=target)
                    for name, target in rows.items()
                ),
                objects=(
                    Object(id=d, data=data)
                    for d, data in payload.items()
                    if d in files
                ),
            )
        return meta


@final
@record
class ClaimSources:
    path: Path
    nodes: Path
    commit: str

    def _parses(self, revision: IndexRevision) -> _Parses | None:
        parser = revision.context.parser
        if parser is None:
            return None
        implementation = implementation_digest(_MODULES)
        if implementation is None:
            return None
        inputs = _Inputs(
            location=str(self.path),
            commit=self.commit,
            parser=parser,
            implementation=implementation,
            sources=revision.sources,
            settings=revision.settings,
        )
        identity = Object.encoded(inputs, codec=_INPUTS).id
        archive = ObjectArchive(path=self.path, identity=identity)
        return _Parses(inputs=inputs, archive=archive, nodes=self.nodes)

    @catching(OSError, FailureError, ValueError, DatabaseError)
    def save(self, stored: StoredMeta) -> None:
        revision = stored.meta.revision
        if (
            revision is not None
            and (parses := self._parses(revision)) is not None
        ):
            parses.save(stored)

    @catching(OSError, FailureError, ValueError, DatabaseError)
    def restore(
        self,
        revision: IndexRevision,
        *,
        install: Install,
    ) -> IndexManifest | None:
        parses = self._parses(revision)
        if parses is None:
            return None
        load = partial(parses.restore, install=install)
        return parses.archive.read(load)
