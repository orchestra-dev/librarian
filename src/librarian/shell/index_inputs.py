from typing import Final, final
lazy from collections.abc import Callable

from std.collections import FrozenList, FrozenOrderedDict
from std.record import amend, record, stateful, to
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
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.sync import ParsedFiles
lazy from librarian.shell.index_wire import WireSnapshot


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
        return amend(doc, to(Document, relative_path=self.path(loaded)))


type Documents = FrozenOrderedDict[Digest, Document]
NO_DOCUMENTS: Final = FrozenOrderedDict[Digest, Document]()
type ReadDocuments = Callable[[OrderedSequence[Object]], Documents]


@final
@record
class ParsedInputs:
    documents: Documents = NO_DOCUMENTS
    snapshots: FrozenOrderedDict[Digest, Snapshot] = FrozenOrderedDict()
    working: ParsedFiles = FrozenOrderedDict()


NO_INPUTS: Final = ParsedInputs()


@final
@stateful
class IndexDocuments:
    versions: FrozenList[DocumentBlob]
    meta: IndexManifest
    stored: Callable[[Digest], WireSnapshot]
    read: ReadDocuments
    parsed: ParsedInputs = NO_INPUTS

    def snapshot(self, digest: Digest) -> Snapshot:
        match self.parsed.snapshots.get(digest):
            case None:
                return self.stored(digest).snapshot
            case snapshot:
                return snapshot

    def definitions(self, digest: Digest) -> FrozenList[Symbol]:
        match self.parsed.snapshots.get(digest):
            case None:
                return FrozenList.of(self.stored(digest).definitions())
            case snapshot:
                return snapshot.symbols

    def documents(
        self,
        versions: OrderedSequence[DocumentBlob],
        *,
        known: Documents = NO_DOCUMENTS,
    ) -> Documents:
        needed = FrozenOrderedDict.of_pairs(
            (version.node.id, version.node)
            for version in versions
            if version.node.id not in known
        )
        if not needed:
            return known
        parsed = self.parsed.documents
        missing = FrozenList.of(
            node for digest, node in needed.items() if digest not in parsed
        )
        available = known if len(missing) == len(needed) else known | parsed
        return available | self.read(missing) if missing else available

    def contents(
        self,
        *,
        known: Documents = NO_DOCUMENTS,
    ) -> IndexContents:
        loaded = self.documents(self.versions, known=known)
        documents = FrozenList.of(
            version.mounted(loaded) for version in self.versions
        )
        meta = self.meta.with_files(
            FrozenList.of(self.snapshot(ref.digest) for ref in self.meta.files)
        )
        return IndexContents(edges=scip_edges(documents, meta=meta), meta=meta)


type IndexInput = IndexDocuments | IndexContents
