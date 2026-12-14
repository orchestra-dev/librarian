from enum import StrEnum, auto
from hashlib import sha256
from itertools import accumulate
from json import dumps
from typing import Final, assert_never, final
lazy from collections.abc import Container, Sequence

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedSet

from librarian.core.imports import CURRENT, search_roots
from librarian.core.keys import Key
from librarian.core.selection import (
    PACKAGE_INIT,
    files_of,
    select,
    symbols_of,
)
from librarian.core.tree import ROOT, Directory, RepoPath, Segment
lazy from librarian.core.imports import ModuleLayout
lazy from librarian.core.keys import Snapshot
lazy from librarian.core.selection import Selection

MODULE_SUFFIXES: Final = (".py", ".pyi")
NO_NAMES: Final = FrozenOrderedSet[Segment]()


@final
@record
class Probe:
    paths: FrozenOrderedSet[RepoPath]


@final
@record
class Listing:
    directory: RepoPath


@final
@record
class Beside:
    name: Segment


@final
@record
class ImportProbes:
    of: Selection


type Scan = Beside | Listing
type Lookup = Probe | Listing | ImportProbes

NO_SCANS: Final = FrozenList[Scan]()


class Presence(StrEnum):
    FILE = auto()
    TREE = auto()
    ABSENT = auto()


def _upward(directory: RepoPath) -> FrozenList[RepoPath]:
    return FrozenList(
        RepoPath(parts=FrozenList(directory.parts[:depth]))
        for depth in range(len(directory.parts), -1, -1)
    )


def config_probe(directory: RepoPath, *, names: OrderedSet[Segment]) -> Probe:
    return Probe(
        paths=FrozenOrderedSet(
            each.child(name) for each in _upward(directory) for name in names
        )
    )


def scanned(scan: Scan, *, directory: RepoPath) -> Lookup:
    match scan:
        case Beside(name=name):
            return Probe(paths=FrozenOrderedSet((directory.child(name),)))
        case Listing():
            return scan
        case _:
            assert_never(scan)


def _root(root: str) -> RepoPath:
    if root == CURRENT:
        return ROOT
    return RepoPath(parts=FrozenList(Segment(part) for part in root.split("/")))


def _under(path: RepoPath, *, root: RepoPath) -> bool:
    return path.parts[: len(root.parts)] == root.parts


def _module(path: RepoPath, *, root: RepoPath) -> FrozenList[Segment]:
    *packages, name = path.parts[len(root.parts) :]
    match next(
        (
            name.removesuffix(suffix)
            for suffix in MODULE_SUFFIXES
            if name.endswith(suffix)
        ),
        None,
    ):
        case None:
            return FrozenList()
        case "__init__":
            return FrozenList(packages)
        case str() as stem:
            return FrozenList((*packages, Segment(stem)))


def _forms(path: RepoPath) -> FrozenList[RepoPath]:
    return FrozenList((
        path,
        path.child(PACKAGE_INIT),
        *(
            path.parent.child(Segment(f"{path.name}{suffix}"))
            for suffix in MODULE_SUFFIXES
        ),
    ))


def _shadows(
    importer: RepoPath, *, target: RepoPath, layout: ModuleLayout
) -> FrozenList[RepoPath]:
    roots = FrozenList(
        _root(each) for each in search_roots(str(importer), layout=layout)
    )
    matched = FrozenList(root for root in roots if _under(target, root=root))
    if not matched:
        return FrozenList()
    root = max(matched, key=lambda each: len(each.parts))
    module = _module(target, root=root)
    if not module:
        return FrozenList()
    top, *_ = module
    earlier = roots[: roots.index(root)]
    return FrozenList((
        *(path for each in earlier for path in _forms(each.child(top))),
        *(
            path
            for prefix in accumulate(module, RepoPath.child, initial=root)
            if prefix != root
            for path in _forms(prefix)
        ),
    ))


def _imported(selection: Selection, *, snapshot: Snapshot) -> Probe:
    graph = snapshot.graph
    nodes = select(selection, tree=snapshot.tree, graph=graph)
    importers = FrozenOrderedSet((
        *(symbol.id.path for symbol in symbols_of(nodes)),
        *(file.path for file in files_of(nodes)),
    ))
    return Probe(
        paths=FrozenOrderedSet(
            path
            for importer in importers
            for path in _import_shadows(importer, snapshot=snapshot)
        )
    )


def _import_shadows(
    importer: RepoPath, *, snapshot: Snapshot
) -> FrozenList[RepoPath]:
    files = snapshot.graph.files
    return FrozenList(
        path
        for target in files.imports.get(importer, ())
        for path in _shadows(importer, target=target, layout=files.modules)
    )


def _presence(
    path: RepoPath, *, files: Container[RepoPath], trees: Container[RepoPath]
) -> Presence:
    if path in files:
        return Presence.FILE
    elif path in trees:
        return Presence.TREE
    return Presence.ABSENT


def _listed(directory: RepoPath, *, snapshot: Snapshot) -> Probe:
    match snapshot.tree.directory(directory):
        case Directory(children=children):
            return Probe(
                paths=FrozenOrderedSet(child.path for child in children)
            )
        case _:
            return Probe(paths=FrozenOrderedSet((directory,)))


def _probe(lookup: Lookup, *, snapshot: Snapshot) -> Probe:
    match lookup:
        case Probe():
            return lookup
        case Listing(directory=directory):
            return _listed(directory, snapshot=snapshot)
        case ImportProbes(of=of):
            return _imported(of, snapshot=snapshot)
        case _:
            assert_never(lookup)


def _lookup_digest(
    lookup: Lookup, *, trees: Container[RepoPath], snapshot: Snapshot
) -> Key:
    found = sorted(
        (str(path), _presence(path, files=snapshot.files, trees=trees))
        for path in _probe(lookup, snapshot=snapshot).paths
    )
    encoded = dumps(found, separators=(",", ":")).encode()
    return Key(sha256(encoded).hexdigest())


def lookup_digests(
    lookups: Sequence[Lookup], *, snapshot: Snapshot
) -> FrozenOrderedDict[Lookup, Key]:
    trees = snapshot.trees
    return FrozenOrderedDict(
        (lookup, _lookup_digest(lookup, trees=trees, snapshot=snapshot))
        for lookup in FrozenOrderedSet(lookups)
    )
