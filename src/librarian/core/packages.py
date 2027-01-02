from itertools import accumulate
from typing import Final, NewType, final, override
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.consumers import related
from std.record import record
lazy from std.collections import (
    OrderedCollection,
    OrderedMapping,
    OrderedSequence,
    OrderedSet,
)

from librarian.core.closures import connected
from librarian.core.globs import Reading, globbed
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
RelativePackagePath = NewType("RelativePackagePath", str)

NO_ROOTS: Final = FrozenList[RepoPath]()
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
    python_roots: FrozenList[RepoPath] = NO_ROOTS


NO_PACKAGES: Final = PackageGraph(
    packages=FrozenOrderedDict(), depends=FrozenOrderedDict()
)


@final
@record
class ByPath:
    path: RelativePackagePath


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


def _declares(root: Manifest, *, member: Manifest) -> bool:
    base = str(root.path.parent)
    parts = member.path.parent.parts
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
    packages: OrderedMapping[PackageName, Package],
) -> Package | None:
    manifest, root = member
    match (requirement, root.workspace):
        case (ByPath(path=path), _):
            target = _joined(manifest.path.parent, relative=path)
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
        tree.directory(manifest.path.parent),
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
    packages: OrderedMapping[PackageName, Package],
) -> Iterator[PackageName]:
    manifest, _ = member
    found = (
        _resolve(requirement, member=member, packages=packages)
        for requirement in manifest.requires
    )
    yield from (package.name for package in found if package is not None)


def package_graph(
    manifests: OrderedCollection[Manifest],
    *,
    tree: FileTree,
    python_roots: OrderedSequence[RepoPath] = NO_ROOTS,
) -> PackageGraph | DuplicatePackage:
    members = FrozenOrderedDict.of_pairs(
        (package, (manifest, root))
        for root in manifests
        for manifest in manifests
        if _declares(root, member=manifest)
        and (package := _package(manifest, tree=tree)) is not None
    )
    named = (
        FrozenList.of((package.name, package) for package in members)
        ^ related()
    )
    duplicates = (
        DuplicatePackage(
            name=name, manifests=FrozenList.of(p.manifest.path for p in found)
        )
        for name, found in named.items()
        if len(found) > 1
    )
    packages = FrozenOrderedDict.of_pairs((p.name, p) for p in members)
    return next(duplicates, None) or PackageGraph(
        python_roots=FrozenList.of(python_roots),
        packages=packages,
        depends=FrozenOrderedDict.of_pairs(
            (
                package.name,
                FrozenOrderedSet.of(_depends(member, packages=packages)),
            )
            for package, member in members.items()
        ),
    )


def _owners(
    path: RepoPath,
    *,
    roots: OrderedMapping[RepoPath, FrozenOrderedSet[PackageName]],
) -> FrozenOrderedSet[PackageName]:
    enclosing = accumulate(path.parts[:-1], RepoPath.child, initial=ROOT)
    match FrozenList.of(
        owned for found in enclosing if (owned := roots.get(found)) is not None
    ):
        case [*_, nearest]:
            return nearest
        case _:
            return NO_NAMES


def owners(
    packages: PackageGraph,
    *,
    tree: FileTree,
) -> OrderedMapping[File, FrozenOrderedSet[PackageName]]:
    roots = (
        FrozenList.of(
            (package.root.path, name)
            for name, package in packages.packages.items()
        )
        ^ related()
    )
    return FrozenOrderedDict.of_pairs(
        (node, _owners(node.path, roots=roots))
        for node in tree.nodes.values()
        if isinstance(node, File)
    )


def consumers[K](
    requires: OrderedMapping[K, FrozenOrderedSet[K]],
) -> OrderedMapping[K, FrozenOrderedSet[K]]:
    return (
        (target, name)
        for name, targets in requires.items()
        for target in targets
    ) ^ related()


@final
@record
class PackageLinks:
    requires: FrozenOrderedDict[str, FrozenOrderedSet[str]]

    @classmethod
    def of(cls, packages: Iterable[tuple[str, Iterable[str]]]) -> PackageLinks:
        return cls(
            requires=FrozenOrderedDict.of_pairs(
                (name, FrozenOrderedSet.of(targets))
                for name, targets in packages
            )
        )

    def dependencies(self, names: OrderedSet[str]) -> OrderedSet[str]:
        return connected(names, edges=self.requires)

    def dependents(self, names: OrderedSet[str]) -> OrderedSet[str]:
        return connected(names, edges=consumers(self.requires))
