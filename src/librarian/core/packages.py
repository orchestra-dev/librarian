from itertools import accumulate
from typing import Final, NewType, final, override
lazy from collections.abc import Mapping

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedCollection

from librarian.core.globs import Reading, globbed
from librarian.core.grouping import group
from librarian.core.tree import (
    ROOT,
    SEPARATOR,
    Directory,
    File,
    FileTree,
    RepoPath,
    Role,
    normalized,
    parse_path,
)

PackageName = NewType("PackageName", str)

NO_NAMES: Final = FrozenOrderedSet[PackageName]()

type Entries = FrozenOrderedDict[str, FrozenList[str]]

NO_ENTRIES: Final = FrozenOrderedDict[str, FrozenList[str]]()


@final
@record
class Package:
    name: PackageName
    manifest: File
    root: Directory
    entries: Entries


@final
@record
class PackageGraph:
    packages: FrozenOrderedDict[PackageName, Package]
    depends: FrozenOrderedDict[PackageName, FrozenOrderedSet[PackageName]]


NO_PACKAGES: Final = PackageGraph(
    packages=FrozenOrderedDict(), depends=FrozenOrderedDict()
)


@final
@record
class ByPath:
    path: str


@final
@record
class ByName:
    name: PackageName


@final
@record
class Inherited:
    name: str


type Requirement = ByPath | ByName | Inherited


@final
@record
class Workspace:
    members: FrozenList[str]
    exclude: FrozenList[str]
    provides: FrozenOrderedDict[str, Requirement]


@final
@record
class Manifest:
    path: RepoPath
    name: PackageName | None
    requires: FrozenList[Requirement]
    workspace: Workspace | None
    entries: Entries


NO_MANIFESTS: Final = FrozenOrderedDict[RepoPath, Manifest]()


@final
@record
class DuplicatePackage:
    name: PackageName
    manifests: FrozenList[RepoPath]

    @override
    def __str__(self) -> str:
        declared = ", ".join(map(str, self.manifests))
        return f"package {self.name} is declared by {declared}"


def _directory_of(path: RepoPath) -> RepoPath:
    return RepoPath(parts=FrozenList(path.parts[:-1]))


def _declares(root: Manifest, *, member: Manifest) -> bool:
    base = str(_directory_of(root.path))
    parts = _directory_of(member.path).parts
    match root.workspace:
        case Workspace(members=members, exclude=exclude) if (
            member.path.name == root.path.name
        ):
            return member == root or (
                globbed(
                    parts, base=base, globs=members, reading=Reading.SEGMENTS
                )
                and not globbed(
                    parts, base=base, globs=exclude, reading=Reading.SEGMENTS
                )
            )
        case _:
            return False


def _joined(directory: RepoPath, *, relative: str) -> RepoPath | None:
    text = normalized(f"{directory}{SEPARATOR}{relative}")
    match parse_path(text):
        case RepoPath() as found:
            return found
        case _:
            return ROOT if not text else None


def _resolve(
    requirement: Requirement,
    *,
    member: tuple[Manifest, Manifest],
    packages: Mapping[PackageName, Package],
) -> Package | None:
    manifest, root = member
    match (requirement, root.workspace):
        case (ByPath(path=path), _):
            target = _joined(_directory_of(manifest.path), relative=path)
            found = (p for p in packages.values() if p.root.path == target)
            return next(found, None)
        case (ByName(name=name), _):
            return packages.get(name)
        case (Inherited(name=name), Workspace(provides=provides)):
            match provides.get(name):
                case ByPath() | ByName() as inherited:
                    return _resolve(
                        inherited, member=(root, root), packages=packages
                    )
                case _:
                    return None
        case _:
            return None


def _package(manifest: Manifest, *, tree: FileTree) -> Package | None:
    match (
        manifest.name,
        tree.file(manifest.path),
        tree.directory(_directory_of(manifest.path)),
    ):
        case (str() as name, File() as file, Directory() as root) if (
            file.role is not Role.DEPENDENCY
        ):
            return Package(
                name=name, manifest=file, root=root, entries=manifest.entries
            )
        case _:
            return None


def _depends(
    member: tuple[Manifest, Manifest],
    *,
    packages: Mapping[PackageName, Package],
) -> FrozenOrderedSet[PackageName]:
    manifest, _ = member
    found = (
        _resolve(requirement, member=member, packages=packages)
        for requirement in manifest.requires
    )
    return FrozenOrderedSet(
        package.name for package in found if package is not None
    )


def package_graph(
    manifests: OrderedCollection[Manifest], *, tree: FileTree
) -> PackageGraph | DuplicatePackage:
    members = FrozenOrderedDict(
        (package, (manifest, root))
        for root in manifests
        for manifest in manifests
        if _declares(root, member=manifest)
        and (package := _package(manifest, tree=tree)) is not None
    )
    named = group(FrozenList((package.name, package) for package in members))
    duplicates = (
        DuplicatePackage(
            name=name, manifests=FrozenList(p.manifest.path for p in found)
        )
        for name, found in named.items()
        if len(found) > 1
    )
    packages = FrozenOrderedDict((p.name, p) for p in members)
    return next(duplicates, None) or PackageGraph(
        packages=packages,
        depends=FrozenOrderedDict(
            (package.name, _depends(member, packages=packages))
            for package, member in members.items()
        ),
    )


def _owners(
    path: RepoPath, *, roots: Mapping[RepoPath, FrozenOrderedSet[PackageName]]
) -> FrozenOrderedSet[PackageName]:
    enclosing = accumulate(path.parts[:-1], RepoPath.child, initial=ROOT)
    match FrozenList(
        owned for found in enclosing if (owned := roots.get(found)) is not None
    ):
        case [*_, nearest]:
            return nearest
        case _:
            return NO_NAMES


def owners(
    packages: PackageGraph, *, tree: FileTree
) -> FrozenOrderedDict[File, FrozenOrderedSet[PackageName]]:
    roots = group(
        FrozenList(
            (package.root.path, name)
            for name, package in packages.packages.items()
        )
    )
    return FrozenOrderedDict(
        (node, _owners(node.path, roots=roots))
        for node in tree.nodes.values()
        if isinstance(node, File)
    )
