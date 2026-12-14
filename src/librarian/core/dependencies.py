from dataclasses import replace
from hashlib import sha256
from pathlib import PurePosixPath
from typing import Final, final
lazy from collections.abc import Sequence

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.core.lockfiles import distribution_name
from librarian.core.packages import PackageName
from librarian.core.scip import Document, IndexMeta
from librarian.core.tree import DEPENDENCIES, SEPARATOR, RepoPath, parse_path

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
    roots: FrozenList[PackageName]
    requires: FrozenList[Requires]


@final
@record
class Installed:
    name: PackageName
    version: str
    location: str
    files: FrozenList[str]


@final
@record
class Dependency:
    name: PackageName
    version: str
    pin: str
    location: str
    files: FrozenList[str]
    environment: str

    def mounted(self, path: str) -> str:
        return SEPARATOR.join((DEPENDENCIES, self.name, path))

    def mounts(self) -> FrozenOrderedDict[RepoPath, str]:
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


def _sources(files: Sequence[str]) -> FrozenList[str]:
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
        files=files,
        environment=environment,
    )


def environment_digest(installed: Sequence[Installed]) -> str:
    listed = sorted(f"{each.name}=={each.version}" for each in installed)
    return sha256("\n".join(listed).encode()).hexdigest()


def dependencies(
    locked: Sequence[Locked], *, installed: Sequence[Installed]
) -> FrozenList[Dependency]:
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
    documents: Sequence[Document], *, dependency: Dependency
) -> FrozenList[Document]:
    return FrozenList(
        replace(doc, relative_path=dependency.mounted(doc.relative_path))
        for doc in documents
    )


def merged(meta: IndexMeta, *, mounted: Sequence[IndexMeta]) -> IndexMeta:
    return replace(
        meta,
        files=FrozenList((
            *meta.files,
            *(snap for each in mounted for snap in each.files),
        )),
    )
