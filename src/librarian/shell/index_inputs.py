from dataclasses import replace
from typing import Final, final
lazy from collections.abc import Callable

from std.collections import FrozenList, FrozenOrderedDict
from std.record import record, stateful
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core.digests import Digest
from librarian.core.scip import (
    Document,
    IndexContents,
    IndexManifest,
    ScipPath,
    Snapshot,
    scip_edges,
)
from librarian.shell.history_objects import HistoryError, Object


@final
@record
class DocumentBlob:
    node: Object
    prefix: str

    def _original(self, loaded: OrderedMapping[Digest, Document]) -> Document:
        match loaded.get(self.node.id):
            case None:
                raise HistoryError(
                    reason=f"Missing SCIP document {self.node.id}"
                )
            case doc:
                return doc

    def path(self, loaded: OrderedMapping[Digest, Document]) -> ScipPath:
        return ScipPath(self.prefix + self._original(loaded).relative_path)

    def mounted(self, loaded: OrderedMapping[Digest, Document]) -> Document:
        doc = self._original(loaded)
        if not self.prefix:
            return doc
        return replace(doc, relative_path=self.path(loaded))


type Documents = FrozenOrderedDict[Digest, Document]
NO_DOCUMENTS: Final = FrozenOrderedDict[Digest, Document]()
type ReadDocuments = Callable[[OrderedSequence[Object]], Documents]


@final
@stateful
class IndexDocuments:
    versions: FrozenList[DocumentBlob]
    meta: IndexManifest
    snapshot: Callable[[Digest], Snapshot]
    read: ReadDocuments

    def documents(
        self,
        versions: OrderedSequence[DocumentBlob],
        *,
        known: OrderedMapping[Digest, Document] = NO_DOCUMENTS,
    ) -> Documents:
        needed = FrozenOrderedDict(
            (version.node.id, version.node)
            for version in versions
            if version.node.id not in known
        )
        if not needed:
            return FrozenOrderedDict.of(known)
        return FrozenOrderedDict.of(known) | self.read(
            FrozenList(needed.values())
        )

    def contents(
        self,
        *,
        known: OrderedMapping[Digest, Document] = NO_DOCUMENTS,
    ) -> IndexContents:
        loaded = self.documents(self.versions, known=known)
        documents = FrozenList(
            version.mounted(loaded) for version in self.versions
        )
        meta = self.meta.with_files(
            FrozenList(self.snapshot(ref.digest) for ref in self.meta.files)
        )
        return IndexContents(edges=scip_edges(documents, meta=meta), meta=meta)


type IndexInput = IndexDocuments | IndexContents


def resolved_contents(source: IndexInput) -> IndexContents:
    return source.contents() if isinstance(source, IndexDocuments) else source
