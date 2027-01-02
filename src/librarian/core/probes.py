from enum import StrEnum, auto
from functools import cache
from hashlib import sha256
from itertools import accumulate
from json import dumps
from typing import Final, assert_never, final
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.imports import CURRENT, search_roots
from librarian.core.keys import Key
from librarian.core.selection import PACKAGE_INIT
from librarian.core.settings import LOCKFILES
from librarian.core.tree import ROOT, Directory, RepoPath, Segment
lazy from librarian.core.digests import FileDigest
lazy from librarian.core.keys import Snapshot
lazy from librarian.core.symbols import SymbolId

LOCK_NAMES: Final = FrozenOrderedSet.of(Segment(name) for name in LOCKFILES)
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
    importers: FrozenOrderedSet[SymbolId]
    observed: FrozenOrderedSet[RepoPath]


type Scan = Beside | Listing
type Lookup = Probe | Listing | ImportProbes

NO_SCANS: Final = FrozenList[Scan]()


class Presence(StrEnum):
    FILE = auto()
    TREE = auto()
    ABSENT = auto()


def _upward(directory: RepoPath) -> OrderedSequence[RepoPath]:
    return FrozenList.of(
        RepoPath(parts=FrozenList.of(directory.parts[:depth]))
        for depth in range(len(directory.parts), -1, -1)
    )


def config_probe(directory: RepoPath, *, names: OrderedSet[Segment]) -> Probe:
    return Probe(
        paths=FrozenOrderedSet.of(
            each.child(name) for each in _upward(directory) for name in names
        )
    )


def scanned(scan: Scan, *, directory: RepoPath) -> Lookup:
    match scan:
        case Beside(name=name):
            return Probe(paths=FrozenOrderedSet(directory.child(name)))
        case Listing():
            return scan
        case _:
            assert_never(scan)


def _root(root: str) -> RepoPath:
    if root == CURRENT:
        return ROOT
    return RepoPath(
        parts=FrozenList.of(Segment(part) for part in root.split("/"))
    )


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
            return FrozenList.of(packages)
        case stem:
            return FrozenList(*packages, Segment(stem))


def _forms(path: RepoPath) -> FrozenList[RepoPath]:
    return FrozenList(
        path,
        path.child(PACKAGE_INIT),
        *(
            path.parent.child(Segment(f"{path.name}{suffix}"))
            for suffix in MODULE_SUFFIXES
        ),
    )


def _depth(path: RepoPath) -> int:
    return len(path.parts)


def _shadows(
    target: RepoPath,
    *,
    roots: OrderedSequence[RepoPath],
) -> FrozenList[RepoPath]:
    matched = FrozenList.of(root for root in roots if _under(target, root=root))
    if not matched:
        return FrozenList()
    root = max(matched, key=_depth)
    module = _module(target, root=root)
    if not module:
        return FrozenList()
    top, *_ = module
    earlier = roots[: roots.index(root)]
    return FrozenList(
        *(path for each in earlier for path in _forms(each.child(top))),
        *(
            path
            for prefix in accumulate(module, RepoPath.child, initial=root)
            if prefix != root
            for path in _forms(prefix)
        ),
    )


@final
@record
class _Shadow:
    target: RepoPath
    paths: FrozenList[RepoPath]


@final
@record
class _Imports:
    shadows: FrozenList[_Shadow]


def _import_shadows(
    importers: Iterable[SymbolId],
    *,
    snapshot: Snapshot,
) -> OrderedMapping[SymbolId, _Imports]:
    files = snapshot.graph.files

    @cache
    def roots(importer: RepoPath) -> OrderedSequence[RepoPath]:
        return FrozenList.of(
            _root(each)
            for each in search_roots(
                str(importer),
                layout=files.modules,
                python_roots=snapshot.graph.packages.python_roots,
            )
        )

    @cache
    def shadow(target: RepoPath, search: OrderedSequence[RepoPath]) -> _Shadow:
        return _Shadow(target=target, paths=_shadows(target, roots=search))

    @cache
    def imports(shadows: OrderedSequence[_Shadow]) -> _Imports:
        return _Imports(shadows=FrozenList.of(shadows))

    def imported(importer: SymbolId) -> _Imports:
        search = roots(importer.path)
        return imports(
            FrozenList.of(
                shadow(target, search) for target in files.targets(importer)
            )
        )

    return FrozenOrderedDict.of_pairs(
        (importer, imported(importer)) for importer in importers
    )


def _observed(
    importers: Iterable[SymbolId],
    *,
    shadows: OrderedMapping[SymbolId, _Imports],
    observed: OrderedSet[RepoPath],
) -> Iterator[RepoPath]:
    shared = FrozenOrderedSet.of(
        imports
        for importer in importers
        if (imports := shadows.get(importer)) is not None
    )
    seen = FrozenOrderedSet.of(
        shadow
        for imports in shared
        for shadow in imports.shadows
        if shadow.target in observed
    )
    return (path for shadow in seen for path in shadow.paths)


def _presence(
    path: RepoPath,
    *,
    files: OrderedMapping[RepoPath, FileDigest],
    trees: OrderedSet[RepoPath],
) -> Presence:
    if path in files:
        return Presence.FILE
    return Presence.TREE if path in trees else Presence.ABSENT


def _listed(directory: RepoPath, *, snapshot: Snapshot) -> Probe:
    match snapshot.tree.directory(directory):
        case Directory(children=children):
            return Probe(
                paths=FrozenOrderedSet.of(child.path for child in children)
            )
        case _:
            return Probe(paths=FrozenOrderedSet(directory))


def _probe(
    lookup: Lookup,
    *,
    shadows: OrderedMapping[SymbolId, _Imports],
    snapshot: Snapshot,
) -> Probe:
    match lookup:
        case Probe():
            return lookup
        case Listing(directory=directory):
            return _listed(directory, snapshot=snapshot)
        case ImportProbes(importers=importers, observed=observed):
            return Probe(
                paths=FrozenOrderedSet.of(
                    _observed(importers, shadows=shadows, observed=observed)
                )
            )
        case _:
            assert_never(lookup)


def _lookup_digest(paths: OrderedMapping[RepoPath, Presence]) -> Key:
    found = sorted((str(path), presence) for path, presence in paths.items())
    encoded = dumps(found, separators=(",", ":")).encode()
    return Key(sha256(encoded).hexdigest())


def lookup_presences(
    lookups: Iterable[Lookup],
    *,
    snapshot: Snapshot,
) -> OrderedMapping[Lookup, FrozenOrderedDict[RepoPath, Presence]]:
    unique = FrozenOrderedSet.of(lookups)
    if not unique:
        return FrozenOrderedDict()
    importers = FrozenOrderedSet.of(
        importer
        for lookup in unique
        if isinstance(lookup, ImportProbes)
        for importer in lookup.importers
    )
    shadows = _import_shadows(importers, snapshot=snapshot)
    trees = snapshot.trees.keys()
    return FrozenOrderedDict.of_pairs(
        (
            lookup,
            FrozenOrderedDict.of_pairs(
                (path, _presence(path, files=snapshot.files, trees=trees))
                for path in _probe(
                    lookup, shadows=shadows, snapshot=snapshot
                ).paths
            ),
        )
        for lookup in unique
    )


def lookup_digests(
    lookups: Iterable[Lookup],
    *,
    snapshot: Snapshot,
) -> OrderedMapping[Lookup, Key]:
    return FrozenOrderedDict.of_pairs(
        (lookup, _lookup_digest(paths))
        for lookup, paths in lookup_presences(
            lookups, snapshot=snapshot
        ).items()
    )
