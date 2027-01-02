from itertools import accumulate, chain, pairwise
from typing import Final, final
lazy from collections.abc import Callable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
from std.result import Ok, collected
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.digests import Digest, content_digest
from librarian.core.incremental import IndexProducts, index_products
from librarian.core.indexers import (
    RUST_ANALYZER,
    compatible_index,
    indexer_pins,
)
from librarian.core.scip import (
    EncodedDocument,
    IndexOutput,
    decoded_document,
    document_blobs,
    index_fields,
)
from librarian.core.sync import WorktreePath, parse_identity
lazy from librarian.core.incremental import AnalysisIdentity, IndexPublication
lazy from librarian.core.indexers import IndexPlan
lazy from librarian.core.scip import IndexManifest, IndexRevision

type ReadRegion = Callable[[int, int], bytes | None]
type ValidatedDocuments = FrozenOrderedDict[Digest, str]
NO_VALIDATIONS: Final = FrozenOrderedDict[Digest, str]()


def supports_documents(plan: IndexPlan) -> bool:
    pins = indexer_pins(plan.commands)
    return len(pins) == len(plan.commands) and RUST_ANALYZER in pins


@final
@record
class CheckedProducts:
    products: IndexProducts
    retained: ValidatedDocuments = NO_VALIDATIONS

    def distinct_paths(self) -> bool:
        paths = (doc.relative_path for doc in self.products.documents())
        names = chain(self.retained.values(), paths)
        return len(FrozenOrderedSet.of(names)) == len(
            self.products.decoded
        ) + len(self.retained)

    @classmethod
    def of(
        cls,
        outputs: OrderedSequence[bytes],
        *,
        plan: IndexPlan,
        identity: AnalysisIdentity,
        verified: OrderedMapping[Digest, str],
    ) -> CheckedProducts | None:
        if (
            verified
            and not identity.context.isolated
            and not identity.context.scripts
            and len(outputs) == len(plan.commands)
        ):
            changed = cls._changed(outputs, verified=verified)
            if changed is not None and changed.distinct_paths():
                return changed
        products = index_products(outputs, plan=plan, identity=identity)
        return cls(products=products) if products is not None else None

    @classmethod
    def _changed(
        cls,
        outputs: OrderedSequence[bytes],
        *,
        verified: OrderedMapping[Digest, str],
    ) -> CheckedProducts | None:
        match collected(map(document_blobs, outputs)):
            case Ok(parts):
                payloads = chain.from_iterable(parts)
            case _:
                return None
        blobs = FrozenOrderedDict.of_pairs(
            (content_digest(blob), blob) for blob in payloads
        )
        if len(blobs) != sum(map(len, parts)):
            return None
        retained = FrozenOrderedDict.of_pairs(
            (key, path)
            for key in blobs
            if (path := verified.get(key)) is not None
        )
        fresh = (
            decoded_document(data)
            for key, data in blobs.items()
            if key not in retained
        )
        match collected(fresh):
            case Ok(decoded):
                products = IndexProducts(
                    decoded=decoded,
                    outputs=FrozenList.of(
                        IndexOutput(size=len(data), complete=None)
                        for data in outputs
                    ),
                )
                return cls(products=products, retained=retained)
            case _:
                return None


def _complete(data: bytes, *, expected: OrderedSet[str]) -> bool:
    match index_fields(data):
        case Ok(fields):
            paths = FrozenList.of(
                str(doc.path)
                for doc in fields
                if isinstance(doc, EncodedDocument)
            )
            return (
                len(paths) == len(expected)
                and FrozenOrderedSet.of(paths) == expected
            )
        case _:
            return False


@final
@record
class _Region:
    command: str
    start: int
    stop: int
    digest: Digest

    def verified(self, read: ReadRegion) -> bytes | None:
        data = read(self.start, self.stop)
        if data is None or len(data) != self.stop - self.start:
            return None
        return data if content_digest(data) == self.digest else None


@final
@record
class CommandProofs:
    generation: Digest
    regions: FrozenOrderedDict[Digest, _Region]
    documents: ValidatedDocuments

    def verified(
        self,
        recorded: IndexManifest,
        *,
        commands: OrderedSequence[str],
        parser: Digest | None,
        sources: OrderedMapping[str, bytes],
    ) -> ValidatedDocuments:
        match recorded.revision:
            case None:
                return NO_VALIDATIONS
            case revision:
                pass
        if (
            parser is None
            or revision.context.parser != parser
            or recorded.commands != commands
            or recorded.syntax_errors
            or not compatible_index(recorded)
        ):
            return NO_VALIDATIONS
        return FrozenOrderedDict.of_pairs(
            (key, name)
            for key, name in self.documents.items()
            if (source := sources.get(name)) is not None
            and revision.sources.get(name)
            == parse_identity(WorktreePath(name), data=source)
        )

    def matching(
        self,
        generation: Digest,
        *,
        read: ReadRegion,
        inputs: OrderedMapping[str, Digest],
    ) -> Iterator[tuple[str, bytes]]:
        if generation != self.generation:
            return
        for command, key in inputs.items():
            region = self.regions.get(key)
            if (
                region is not None
                and region.command == command
                and (part := region.verified(read)) is not None
            ):
                yield command, part

    @classmethod
    def published(
        cls,
        generation: Digest,
        *,
        product: IndexPublication,
        selection: OrderedMapping[str, FrozenOrderedSet[str]],
        inputs: OrderedMapping[str, Digest],
        retained: OrderedMapping[Digest, str] = NO_VALIDATIONS,
    ) -> CommandProofs | None:
        match product.meta.revision:
            case None:
                return None
            case revision:
                pass
        distinct = FrozenOrderedSet.of(inputs.values())
        if revision.context.parser is None or product.meta.syntax_errors:
            return None
        if (
            any(part.size < 0 for part in revision.outputs)
            or len(distinct) != len(inputs)
            or len(revision.outputs) != len(product.meta.commands)
            or sum(part.size for part in revision.outputs) != len(product.data)
        ):
            return None
        regions = _regions(
            product, revision=revision, selection=selection, inputs=inputs
        )
        snapshots = product.meta.snapshots()
        validated = FrozenList.of(
            (key, name)
            for key, name in chain(
                retained.items(),
                (
                    (item.digest, str(item.document.relative_path))
                    for item in product.decoded
                ),
            )
            if name in snapshots and name in revision.sources
        )
        paths = FrozenOrderedSet.of(name for _, name in validated)
        documents = (
            FrozenOrderedDict.of_pairs(validated)
            if len(paths) == len(validated)
            else NO_VALIDATIONS
        )
        return cls(
            generation=generation,
            regions=FrozenOrderedDict.of_pairs(regions),
            documents=documents,
        )


def _regions(
    product: IndexPublication,
    *,
    revision: IndexRevision,
    selection: OrderedMapping[str, FrozenOrderedSet[str]],
    inputs: OrderedMapping[str, Digest],
) -> Iterator[tuple[Digest, _Region]]:
    sizes = (part.size for part in revision.outputs)
    spans = pairwise(accumulate(sizes, initial=0))
    for command in product.meta.commands:
        start, stop = next(spans)
        sources = selection.get(command)
        key = inputs.get(command)
        if not sources or key is None:
            continue
        data = product.data[start:stop]
        if _complete(data, expected=sources):
            yield (
                key,
                _Region(
                    command=command,
                    start=start,
                    stop=stop,
                    digest=content_digest(data),
                ),
            )
