from itertools import accumulate, pairwise
from typing import final
lazy from collections.abc import Callable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
from std.result import Ok
lazy from std.collections import OrderedMapping, OrderedSet

from librarian.core.digests import content_digest
from librarian.core.scip import EncodedDocument, index_fields
lazy from librarian.core.digests import Digest
lazy from librarian.core.incremental import IndexPublication
lazy from librarian.core.scip import IndexRevision

type ReadRegion = Callable[[int, int], bytes | None]


def _complete(data: bytes, *, expected: OrderedSet[str]) -> bool:
    match index_fields(data):
        case Ok(fields):
            paths = FrozenList(
                str(doc.path)
                for doc in fields
                if isinstance(doc, EncodedDocument)
            )
            return (
                len(paths) == len(expected)
                and FrozenOrderedSet(paths) == expected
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
    ) -> CommandProofs | None:
        match product.meta.revision:
            case None:
                return None
            case revision:
                pass
        distinct = FrozenOrderedSet(inputs.values())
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
        return cls(generation=generation, regions=FrozenOrderedDict(regions))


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
