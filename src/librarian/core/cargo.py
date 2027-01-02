from typing import NewType

from std.record import record
lazy from std.collections import FrozenOrderedDict, FrozenOrderedSet

lazy from librarian.core.digests import Digest, TreeId
lazy from librarian.core.keys import Invocation, Version
lazy from librarian.core.packages import PackageName
lazy from librarian.core.tree import RepoPath

CargoPackageId = NewType("CargoPackageId", str)
TargetTriple = NewType("TargetTriple", str)


@record
class CargoCrate:
    id: CargoPackageId
    name: PackageName
    version: Version
    manifest: RepoPath
    root: RepoPath
    target_name: str
    target_kind: str


@record
class CargoTools:
    cargo: str
    rustc: str
    analyzer: str


@record
class CargoPackage:
    features: FrozenOrderedSet[str]
    dependencies: FrozenOrderedSet[CargoPackageId]


@record
class CargoBuild:
    crate: CargoCrate
    target: TargetTriple
    cfg: FrozenOrderedSet[str]
    tools: CargoTools
    resolution: FrozenOrderedDict[CargoPackageId, CargoPackage]
    invocation: Invocation
    analyzer: Invocation
    package_tree: TreeId
    index_digest: Digest | None = None
