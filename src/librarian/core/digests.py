from enum import StrEnum, auto
from functools import lru_cache
from hashlib import sha1, sha256
from operator import attrgetter
from struct import pack
from typing import Final, NewType, assert_never, final
lazy from collections.abc import Iterable

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
)
from std.consumers import related
from std.record import record

from librarian.core.tree import ROOT, RepoPath, Segment

Digest = NewType("Digest", str)
TreeId = NewType("TreeId", str)
TreeEntryOrder = NewType("TreeEntryOrder", str)

SNAPSHOTS: Final = 2


class Mode(StrEnum):
    REGULAR = auto()
    EXECUTABLE = auto()
    SYMLINK = auto()

    @property
    def git(self) -> str:
        match self:
            case Mode.REGULAR:
                return "100644"
            case Mode.EXECUTABLE:
                return "100755"
            case Mode.SYMLINK:
                return "120000"
            case _:
                assert_never(self)


@final
@record
class FileDigest:
    content: Digest
    mode: Mode


def content_digest(data: bytes) -> Digest:
    return Digest(sha256(data).hexdigest())


def chunks_digest(chunks: Iterable[bytes]) -> Digest:
    digest = sha256()
    for chunk in chunks:
        digest.update(chunk)
    return Digest(digest.hexdigest())


def source_chunks(file_name: str, *, data: bytes | None) -> FrozenList[bytes]:
    name = file_name.encode()
    size = len(data) if data is not None else -1
    return FrozenList(pack(">Qq", len(name), size), name, data or b"")


def blob_id(data: bytes) -> Digest:
    header = f"blob {len(data)}\0".encode()
    return Digest(sha1(header + data, usedforsecurity=False).hexdigest())


@final
@record
class SourceFile:
    path: RepoPath
    mode: Mode
    data: bytes

    def digest(self) -> FileDigest:
        return FileDigest(mode=self.mode, content=blob_id(self.data))


TREE_MODE: Final = "40000"


@final
@record
class _Entry:
    order: TreeEntryOrder
    mode: str
    name: Segment
    id: Digest | TreeId


@final
@record
class _Listing:
    files: FrozenOrderedDict[RepoPath, FrozenOrderedSet[_Entry]]
    directories: FrozenOrderedDict[RepoPath, FrozenOrderedSet[RepoPath]]


def _tree_id(entries: Iterable[_Entry]) -> TreeId:
    data = b"".join(
        f"{entry.mode} {entry.name}\0".encode() + bytes.fromhex(entry.id)
        for entry in sorted(entries, key=attrgetter("order"))
    )
    header = f"tree {len(data)}\0".encode()
    return TreeId(sha1(header + data, usedforsecurity=False).hexdigest())


def _trees(
    directory: RepoPath,
    *,
    listing: _Listing,
) -> FrozenOrderedDict[RepoPath, TreeId]:
    children = listing.directories.get(directory, FrozenOrderedSet())
    below = FrozenOrderedDict.of_pairs(
        found
        for child in children
        for found in _trees(child, listing=listing).items()
    )
    subtrees = FrozenList.of(
        _Entry(
            order=TreeEntryOrder(f"{name}/"), mode=TREE_MODE, name=name, id=tree
        )
        for child in children
        if (name := child.name) is not None
        and (tree := below.get(child)) is not None
    )
    own = _tree_id((*listing.files.get(directory, ()), *subtrees))
    return below | FrozenOrderedDict((directory, own))


@lru_cache(maxsize=SNAPSHOTS)
def tree_ids(
    files: OrderedMapping[RepoPath, FileDigest],
) -> FrozenOrderedDict[RepoPath, TreeId]:
    entries = (
        FrozenList.of(
            (
                path.parent,
                _Entry(
                    order=TreeEntryOrder(name),
                    mode=file.mode.git,
                    name=name,
                    id=file.content,
                ),
            )
            for path, file in files.items()
            if (name := path.name) is not None
        )
        ^ related()
    )
    directories = FrozenOrderedSet.of(
        RepoPath(parts=FrozenList.of(path.parts[:depth]))
        for path in (*entries, ROOT)
        for depth in range(len(path.parts) + 1)
    )
    grouped = (
        FrozenList.of(
            (directory.parent, directory)
            for directory in directories
            if directory.parts
        )
        ^ related()
    )
    new_directories = FrozenOrderedDict.of(grouped)
    return _trees(
        ROOT,
        listing=_Listing(
            files=FrozenOrderedDict.of(entries),
            directories=new_directories,
        ),
    )
