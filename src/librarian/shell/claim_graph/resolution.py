from typing import Final, final
lazy from collections.abc import Iterable, Iterator
lazy from pathlib import Path

from std.codec import Json, Tags
from std.collections import FrozenList, FrozenOrderedDict
from std.record import amend, record, stateful, to
from std.result import FailureError, Ok, catching

from librarian.core.digests import Digest
from librarian.core.scip import (
    IndexManifest,
    IndexMeta,
    IndexRevision,
    SnapshotRef,
)
from librarian.shell.claim_graph.object_archive import ObjectArchive
from librarian.shell.graph_nodes import index_for
from librarian.shell.history_objects import Object, Roots, Update
from librarian.shell.index_inputs import IndexDocuments
from librarian.shell.syntax import implementation_digest
lazy from librarian.shell.graph_nodes import Resolved
lazy from librarian.shell.history_objects import Store
lazy from librarian.shell.index_inputs import IndexInput


@final
@record
class _Inputs:
    location: str
    implementation: Digest
    parser: Digest
    files: IndexManifest
    sources: FrozenOrderedDict[str, Digest]
    settings: FrozenOrderedDict[str, Digest]
    documents: FrozenList[tuple[str, Digest]]


_INPUTS: Final = Json(_Inputs, tags=Tags.OMITTED)
_INDEX_AND_ANALYSIS: Final = 2
_MODULES: Final = FrozenList(
    __name__,
    ObjectArchive.__module__,
    "librarian.shell.history_objects",
    "librarian.shell.infrastructure.graph",
)


@final
@stateful
class _Recording:
    store: Store
    archive: ObjectArchive
    stamp: str

    def roots(self) -> Roots:
        return self.store.roots()

    def target(self, name: str) -> Digest | None:
        return self.store.target(name)

    def read(self, key: Digest) -> bytes:
        return self.store.read(key)

    def publish(
        self,
        updates: Iterable[Update],
        *,
        objects: Iterable[Object],
    ) -> None:
        batch = FrozenList.of(updates)
        nodes = FrozenList.of(objects)
        self.store.publish(batch, objects=nodes)
        roots = FrozenOrderedDict.of_pairs(
            (item.name.removesuffix(self.stamp), item.target)
            for item in batch
            if item.expected is None and item.name.endswith(f"/{self.stamp}")
        )
        if len(roots) != _INDEX_AND_ANALYSIS or len(roots) != len(batch):
            return
        saved = FrozenOrderedDict.of_pairs((node.id, node) for node in nodes)
        _ = self.archive.save(roots, objects=saved)


@final
@record
class ClaimResolution:
    path: Path
    parser: Digest

    @catching(FailureError)
    def _archive(self, source: IndexInput) -> ObjectArchive | None:
        match source:
            case IndexDocuments(
                meta=IndexMeta(revision=IndexRevision() as revision) as meta
            ):
                pass
            case _:
                return None
        implementation = implementation_digest(_MODULES)
        if (
            implementation is None
            or revision.context.parser != self.parser
            or meta.syntax_errors
            or not source.versions
        ):
            return None
        inputs = _Inputs(
            location=str(self.path),
            implementation=implementation,
            parser=self.parser,
            files=amend(
                meta, to(IndexMeta[SnapshotRef], revision=None, data=None)
            ),
            sources=revision.sources,
            settings=revision.settings,
            documents=FrozenList.of(
                (item.prefix, item.node.id) for item in source.versions
            ),
        )
        identity = Object.encoded(inputs, codec=_INPUTS).id
        return ObjectArchive(path=self.path, identity=identity)

    def _history(
        self,
        store: Store,
        *,
        stamp: str,
        source: IndexInput,
    ) -> tuple[Store, str | None]:
        match self._archive(source):
            case Ok(ObjectArchive() as archive):
                pass
            case _:
                return store, None

        def restore(roots: Roots, objects: Iterator[Object]) -> str | None:
            if len(roots) != _INDEX_AND_ANALYSIS:
                return None
            previous = f"resolution/{archive.identity}"
            updates = (
                Update(name=prefix + previous, expected=None, target=digest)
                for prefix, digest in roots.items()
            )
            store.publish(updates, objects=objects)
            return previous

        match archive.read(restore):
            case str() as restored:
                return store, restored
            case _:
                return _Recording(
                    store=store, stamp=stamp, archive=archive
                ), None

    def resolve(
        self,
        store: Store,
        *,
        stamp: str,
        source: IndexInput,
    ) -> Resolved:
        def contents() -> IndexInput:
            return source

        history, previous = self._history(store, stamp=stamp, source=source)
        return index_for(history, stamp, contents=contents, previous=previous)
