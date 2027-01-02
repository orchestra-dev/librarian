from functools import partial
from re import fullmatch
from stat import S_ISREG
from typing import Final, final
lazy from collections.abc import Iterable
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.effect import do
from std.files import write
from std.record import record
from std.result import Err, Ok, catching, raised
from std.schema import Malformed
lazy from std.collections import OrderedMapping, OrderedSequence
lazy from std.effect import Effect, Steps

from librarian.core.digests import Digest
from librarian.shell.file_reads import (
    FILE_BYTES,
    FILE_LSTAT,
    file_stamp,
    observed_below,
)
from librarian.shell.history_objects import Object
from librarian.shell.index_wire import EncodedMeta, StoredMeta
from librarian.shell.infrastructure.index.payload import InvalidAnalysisError
from librarian.shell.infrastructure.index.proofs import GENERATION
from librarian.shell.infrastructure.shared.files import directories_below
lazy from librarian.core.scip import IndexManifest, IndexUpdate

type Unsaved = OSError | Malformed


@final
@record
class _Verified:
    stamp: str
    node: Object


type VerifiedFiles = OrderedMapping[str, _Verified]


@catching(OSError)
def _snapshot_file(path: Path, *, previous: VerifiedFiles) -> _Verified:
    found = raised(FILE_LSTAT(path))
    if not S_ISREG(found.st_mode):
        raise InvalidAnalysisError(path)
    stamp = file_stamp(found)
    known = previous.get(path.name)
    if known is not None and known.stamp == stamp:
        return known
    data = raised(FILE_BYTES(path))
    node = Object.of(data)
    after = raised(FILE_LSTAT(path))
    if node.id != path.name or file_stamp(after) != stamp:
        raise InvalidAnalysisError(path)
    return _Verified(stamp=stamp, node=node)


@final
class SnapshotFiles:
    def __init__(self, root: Path) -> None:
        self.root: Final = root
        self.previous: VerifiedFiles = FrozenOrderedDict()

    def _observed(self, keys: Iterable[Digest]) -> Effect[VerifiedFiles]:
        read_file = partial(_snapshot_file, previous=self.previous)
        return observed_below(self.root, keys, read=read_file)

    @do
    def required(
        self,
        meta: IndexManifest,
    ) -> Steps[StoredMeta, InvalidAnalysisError]:
        keys = FrozenOrderedSet.of(ref.digest for ref in meta.files)
        if not all(fullmatch(GENERATION, key) for key in keys):
            refused = yield from Err(InvalidAnalysisError(self.root))
            return refused
        found = yield from self._observed(keys)
        self.previous = found
        snapshots = FrozenList.of(
            file.node
            for ref in meta.files
            if (file := found.get(ref.digest)) is not None
        )
        if len(snapshots) != len(meta.files):
            refused = yield from Err(InvalidAnalysisError(self.root))
            return refused
        return StoredMeta(meta=meta, snapshots=snapshots)

    def stored(self, meta: IndexManifest) -> Effect[StoredMeta | None]:
        return self.required(meta) | Ok(None)

    @do
    def install(self, items: OrderedSequence[Object]) -> Steps[None, Unsaved]:
        if not items:
            return None
        parent = self.root.parent
        _ = yield from directories_below(parent.parent, parent)
        _ = yield from directories_below(parent, self.root)
        additions = FrozenOrderedSet.of(item.id for item in items)
        found = yield from self._observed(additions)
        for item in FrozenList.of(
            each for each in items if each.id not in found
        ):
            path = self.root / item.id
            yield from (item.data >> write(bytes, mode="replace") >> path)
        if found:
            self.previous = FrozenOrderedDict.of(self.previous) | found
        return None

    @do
    def publish(self, meta: IndexUpdate) -> Steps[EncodedMeta, Unsaved]:
        encoded = EncodedMeta.of(meta)
        yield from self.install(encoded.additions)
        _ = yield from self.required(encoded.manifest)
        return encoded
