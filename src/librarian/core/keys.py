from typing import Final, NewType, final

from std.collections import FrozenList, FrozenOrderedDict
from std.record import record

from librarian.core import symbols
from librarian.core.packages import NO_MANIFESTS
from librarian.core.symbols import owner_of
from librarian.core.tree import Untracked
lazy from librarian.core.digests import Digest, FileDigest
lazy from librarian.core.packages import DuplicatePackage, Manifest
lazy from librarian.core.selection import Graph
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.tree import File, FileTree, RepoPath

CheckName = NewType("CheckName", str)
Tool = NewType("Tool", str)
Version = NewType("Version", str)
InputName = NewType("InputName", str)
Key = NewType("Key", str)

KEY_FORMAT: Final = "1"


@final
@record
class Part:
    path: RepoPath


@final
@record
class Scope:
    path: RepoPath
    part: Part | None


@final
@record
class Indexed:
    commands: FrozenList[str]


@final
@record
class NameMatched:
    pass


@final
@record
class Provenance:
    key_format: str
    indexers: FrozenList[str]
    index: Indexed | NameMatched


@final
@record
class KeySession:
    tree: FileTree
    graph: Graph
    digests: FrozenOrderedDict[RepoPath, FileDigest]
    provenance: Provenance
    manifests: FrozenOrderedDict[RepoPath, Manifest] = NO_MANIFESTS

    def content(self, path: RepoPath) -> Digest | None:
        found = self.digests.get(path)
        return found.content if found is not None else None

    def symbols_in(self, file: File) -> FrozenList[Symbol] | Untracked:
        found = self.graph.defines.get(file.path)
        if found is not None:
            return FrozenList(found)
        match self.content(file.path):
            case None:
                return Untracked(path=file.path)
            case content:
                return FrozenList((
                    symbols.File(path=file.path, content=content),
                ))

    def owner(self, file: File, *, line: int) -> Symbol | Untracked:
        match self.symbols_in(file):
            case Untracked() as untracked:
                return untracked
            case found:
                held = owner_of(found, line=line)
                return held if held is not None else Untracked(path=file.path)


@final
@record
class Opened:
    session: KeySession
    unlinked: DuplicatePackage | None
