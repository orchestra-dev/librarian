import std.files
from os import stat_result
from pathlib import Path
from stat import S_ISREG
from typing import Final, Never, final
lazy from collections.abc import Callable

from std import effect
from std.collections import FrozenOrderedDict
from std.effect import do, settled
from std.files import file_stat
from std.record import record, stateful
from std.result import Ok
lazy from std.collections import OrderedMapping, OrderedSequence
lazy from std.effect import Effect, Steps

from librarian.core.graph import NO_INDEX
from librarian.core.indexers import dependency_identity
from librarian.shell.file_reads import (
    FILE_BYTES,
    FILE_STAT,
    file_stamp,
    observed,
)
from librarian.shell.history_objects import Object
from librarian.shell.index_wire import decoded_meta
from librarian.shell.infrastructure.index.snapshots import SnapshotFiles
lazy from librarian.core.dependencies import Dependency
lazy from librarian.shell.index_wire import DependencyIndex, StoredMeta
lazy from librarian.shell.infrastructure.index.analyses import Seen


@final
@record
class MountFiles:
    entry: Path
    data: Path
    meta: Path
    snapshots: Path
    dependency: Dependency


type Entries = OrderedMapping[Path, MountFiles]


@final
@record
class MountRead:
    stamp: str = NO_INDEX
    data: bytes | None = None
    stored: StoredMeta | None = None


NO_MOUNT_READS: Final = FrozenOrderedDict[Path, MountRead]()


@final
@stateful
class ViewRead:
    seen: Seen
    supplied: bytes | None = None
    mounts: OrderedMapping[Path, MountRead] = NO_MOUNT_READS


@final
@stateful
class _Node:
    node: Object
    snapshots: SnapshotFiles


@final
@stateful
class _Nodes:
    selected: OrderedMapping[Path, str]
    found: OrderedMapping[Path, _Node]


@final
class _Remembered:
    def __init__(self) -> None:
        self.nodes: _Nodes | None = None


_REMEMBERED: Final = _Remembered()


def _stamp(data: stat_result | None, meta: stat_result | None) -> str:
    match data, meta:
        case stat_result(st_mode=data_mode), stat_result(st_mode=meta_mode) if (
            S_ISREG(data_mode) and S_ISREG(meta_mode)
        ):
            return f"{file_stamp(meta)}:{file_stamp(data)}"
        case _:
            return NO_INDEX


@do
def _stamps(entries: Entries) -> Steps[FrozenOrderedDict[Path, str], Never]:
    data = yield from observed(
        FrozenOrderedDict.of_pairs(
            (str(entry), files.data) for entry, files in entries.items()
        ),
        read=FILE_STAT,
    )
    meta = yield from observed(
        FrozenOrderedDict.of_pairs(
            (str(entry), files.meta) for entry, files in entries.items()
        ),
        read=FILE_STAT,
    )
    return FrozenOrderedDict.of_pairs(
        (entry, _stamp(data.get(name), meta.get(name)))
        for entry in entries
        for name in (str(entry),)
    )


@do
def _nodes(
    entries: Entries,
    *,
    selected: OrderedMapping[Path, str],
) -> Steps[OrderedMapping[Path, _Node], Never]:
    known = _REMEMBERED.nodes
    if known is not None and known.selected == selected:
        return known.found
    present = FrozenOrderedDict.of_pairs(
        (str(entry), files.data)
        for entry, files in entries.items()
        if selected.get(entry, NO_INDEX) != NO_INDEX
    )
    data = yield from observed(present, read=FILE_BYTES)
    found = FrozenOrderedDict.of_pairs(
        (
            entry,
            _Node(
                node=Object.of(payload),
                snapshots=SnapshotFiles(files.snapshots),
            ),
        )
        for entry, files in entries.items()
        if (payload := data.get(str(entry))) is not None
    )
    _REMEMBERED.nodes = _Nodes(selected=selected, found=found)
    return found


@do
def _mount_read(
    node: _Node,
    *,
    stamp: str,
    meta: bytes | None,
    files: MountFiles,
) -> Steps[tuple[Path, MountRead], Never]:
    decoded = decoded_meta(meta)
    dependency = files.dependency
    found = MountRead(stamp=stamp, data=node.node.data)
    if (
        decoded is None
        or decoded.data != node.node.id
        or decoded.commands != dependency_identity(dependency)
    ):
        return files.entry, found
    stored = yield from node.snapshots.stored(decoded)
    return files.entry, MountRead(
        stamp=stamp, data=node.node.data, stored=stored
    )


@final
@stateful
class _Gathered:
    selected: OrderedMapping[Path, str]
    nodes: OrderedMapping[Path, _Node]
    metas: OrderedMapping[str, bytes]

    def read(self, files: MountFiles) -> Effect[tuple[Path, MountRead]]:
        entry = files.entry
        stamp = self.selected.get(entry, NO_INDEX)
        meta = self.metas.get(str(entry))
        match self.nodes.get(entry):
            case None:
                return settled(Ok((entry, MountRead(stamp=stamp))))
            case node:
                return _mount_read(node, stamp=stamp, meta=meta, files=files)


@do
def mount_reads(
    entries: Entries,
) -> Steps[OrderedMapping[Path, MountRead], Never]:
    if not entries:
        return NO_MOUNT_READS
    selected = yield from _stamps(entries)
    nodes = yield from _nodes(entries, selected=selected)
    metas = yield from observed(
        FrozenOrderedDict.of_pairs(
            (str(entry), files.meta)
            for entry, files in entries.items()
            if entry in nodes
        ),
        read=FILE_BYTES,
    )
    gathered = _Gathered(selected=selected, nodes=nodes, metas=metas)
    reading = map(gathered.read, entries.values())
    found = yield from effect.collected(reading)
    return FrozenOrderedDict.of_pairs(found)


@do
def view_read(
    seeing: Effect[Seen],
    *,
    supplied: Path | None,
    catalog: Path,
    entries: Callable[[OrderedSequence[DependencyIndex]], Entries],
) -> Steps[ViewRead, Never]:
    seen = yield from seeing
    if seen.found is not None:
        mounts = yield from mount_reads(entries(seen.found.dependencies))
        return ViewRead(seen=seen, mounts=mounts)
    if supplied is None:
        return ViewRead(seen=seen)
    published = yield from ((catalog >> file_stat) | Ok(None))
    if published is not None:
        return ViewRead(seen=seen)
    data = yield from ((supplied >> std.files.read) | Ok(None))
    return ViewRead(seen=seen, supplied=data)
