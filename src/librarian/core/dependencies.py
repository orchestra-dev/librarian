from dataclasses import replace
from hashlib import sha256
from json import dumps
from pathlib import PurePosixPath
from typing import Final, final, override

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.record import record

from librarian.core.grouping import group
from librarian.core.lockfiles import DistributionFile, distribution_name
from librarian.core.packages import PackageName
from librarian.core.scip import DocumentVersion, IndexMeta, ScipPath
from librarian.core.tree import (
    DEPENDENCIES,
    SEPARATOR,
    RepoPath,
    Segment,
    parse_path,
)
lazy from librarian.core.digests import FileDigest
lazy from librarian.core.scip import IndexManifest

INSTALLER_WRITTEN: Final = FrozenOrderedSet((
    ".dist-info",
    "__pycache__",
    ".pth",
))


@final
@record
class Registry:
    pass


@final
@record
class Git:
    commit: str


@final
@record
class Local:
    pass


type Source = Registry | Git | Local


@final
@record
class Locked:
    name: PackageName
    version: str | None
    source: Source


@final
@record
class Requires:
    package: PackageName
    extra: str | None
    needs: PackageName
    extras: FrozenList[str]
    marker: str | None


@final
@record
class LockGraph:
    roots: FrozenOrderedSet[PackageName]
    requires: FrozenList[Requires]


@final
@record
class Installed:
    name: PackageName
    version: str
    location: str
    files: FrozenList[DistributionFile]
    source: Source


@final
@record
class Dependency:
    name: PackageName
    version: str
    pin: str
    location: str
    files: FrozenList[DistributionFile]
    environment: str

    def mounted(self, path: str) -> str:
        return SEPARATOR.join((DEPENDENCIES, self.name, path))

    def mounts(self) -> OrderedMapping[RepoPath, str]:
        return FrozenOrderedDict(
            (found, path)
            for path in self.files
            if isinstance(found := parse_path(self.mounted(path)), RepoPath)
        )


def _pin(source: Source, *, version: str) -> str | None:
    match source:
        case Git(commit=commit):
            return commit
        case Local():
            return version
        case _:
            return None


def _shipped(path: str) -> bool:
    return not any(
        PurePosixPath(part).suffix in INSTALLER_WRITTEN
        or part in INSTALLER_WRITTEN
        for part in PurePosixPath(path).parts
    )


def _sources(
    files: OrderedSequence[DistributionFile],
) -> OrderedSequence[DistributionFile]:
    return FrozenList(
        path
        for path in files
        if _shipped(path) and isinstance(parse_path(path), RepoPath)
    )


def _dependency(
    locked: Locked, *, installed: Installed, environment: str
) -> Dependency | None:
    pin = _pin(locked.source, version=installed.version)
    files = _sources(installed.files)
    if pin is None or not files:
        return None
    return Dependency(
        name=locked.name,
        version=installed.version,
        pin=pin,
        location=installed.location,
        files=FrozenList(files),
        environment=environment,
    )


def environment_digest(installed: OrderedSequence[Installed]) -> str:
    listed = sorted(
        (each.name, each.version, sorted(each.files)) for each in installed
    )
    return sha256(dumps(listed, separators=(",", ":")).encode()).hexdigest()


def dependencies(
    locked: OrderedSequence[Locked], *, installed: OrderedSequence[Installed]
) -> OrderedSequence[Dependency]:
    by_name = FrozenOrderedDict(
        (distribution_name(found.name), found) for found in installed
    )
    environment = environment_digest(installed)
    return FrozenList(
        dependency
        for each in locked
        if (found := by_name.get(distribution_name(each.name))) is not None
        and (
            dependency := _dependency(
                each, installed=found, environment=environment
            )
        )
        is not None
    )


def mounted(
    versions: OrderedSequence[DocumentVersion], *, dependency: Dependency
) -> OrderedSequence[DocumentVersion]:
    return FrozenList(
        replace(
            version,
            document=replace(
                version.document,
                relative_path=ScipPath(
                    dependency.mounted(version.document.relative_path)
                ),
            ),
        )
        for version in versions
    )


def _from(source: Source) -> str:
    match source:
        case Git(commit=commit):
            return f"git {commit}"
        case Local():
            return "a local path"
        case _:
            return "a package index"


@final
@record
class Reinstalled:
    package: PackageName
    version: str
    source: Source
    locked: FrozenOrderedSet[Source]

    @override
    def __str__(self) -> str:
        pinned = ", ".join(map(_from, self.locked))
        return (
            f"{self.package} {self.version} is installed from"
            f" {_from(self.source)} but the lock pins it from {pinned}"
        )


def reinstalled(
    installed: OrderedSequence[Installed], *, locked: OrderedSequence[Locked]
) -> Reinstalled | None:
    sources = group(
        FrozenList(
            (distribution_name(each.name), each.source) for each in locked
        )
    )
    found = (
        Reinstalled(
            package=name,
            version=each.version,
            source=each.source,
            locked=pinned,
        )
        for each in installed
        if (pinned := sources.get(name := distribution_name(each.name)))
        and each.source not in pinned
    )
    return next(found, None)


@final
@record
class DependencyUnindexed:
    package: PackageName
    pin: str

    @override
    def __str__(self) -> str:
        return f"the index of {self.package} at {self.pin} is missing"


@final
@record
class DependencyBehind:
    package: Segment
    paths: FrozenList[RepoPath]

    @override
    def __str__(self) -> str:
        listed = ", ".join(map(str, self.paths))
        return f"the index of {self.package} was built from other contents than {listed}"


type DependencyRefused = DependencyUnindexed | DependencyBehind
type IndexedDependencies = FrozenOrderedDict[PackageName, IndexManifest]


def _package(path: RepoPath) -> Segment | None:
    match path.parts:
        case [first, name, *_] if first == DEPENDENCIES:
            return name
        case _:
            return None


def dependency_refused(
    wanted: OrderedSequence[Dependency],
    *,
    indexes: OrderedMapping[PackageName, IndexManifest],
    files: OrderedMapping[RepoPath, FileDigest],
) -> DependencyRefused | None:
    missing = (
        DependencyUnindexed(package=each.name, pin=each.pin)
        for each in wanted
        if each.name not in indexes
    )
    if unindexed := next(missing, None):
        return unindexed
    hashes = FrozenOrderedDict(
        (snap.path, snap.hash)
        for meta in indexes.values()
        for snap in meta.files
    )
    mounted = FrozenOrderedSet(
        path for path in files if _package(path) is not None
    )
    behind = group(
        FrozenList(
            (package, path)
            for path in mounted | FrozenOrderedSet(hashes)
            if (
                (digest := files.get(path)) is None
                or hashes.get(path) != digest.content
            )
            and (package := _package(path)) is not None
        )
    )
    return next(
        (
            DependencyBehind(package=package, paths=FrozenList(paths))
            for package, paths in behind.items()
        ),
        None,
    )


def merged(
    meta: IndexMeta, *, mounted: OrderedSequence[IndexMeta]
) -> IndexMeta:
    return replace(
        meta,
        files=FrozenList((
            *meta.files,
            *(snap for each in mounted for snap in each.files),
        )),
    )
