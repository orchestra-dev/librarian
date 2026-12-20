from typing import NewType, final

from std.record import record
lazy from std.collections import FrozenOrderedDict, FrozenOrderedSet

lazy from librarian.core.digests import Digest, TreeId
lazy from librarian.core.keys import Invocation, Version
lazy from librarian.core.packages import PackageName
lazy from librarian.core.tree import RepoPath

CargoPackageId = NewType("CargoPackageId", str)
TargetTriple = NewType("TargetTriple", str)


@final
@record
class CargoCrate:
    id: CargoPackageId
    name: PackageName
    version: Version
    manifest: RepoPath
    root: RepoPath
    target_name: str
    target_kind: str


@final
@record
class CargoTools:
    cargo: str
    rustc: str
    analyzer: str


@final
@record
class CargoPackage:
    features: FrozenOrderedSet[str]
    dependencies: FrozenOrderedSet[CargoPackageId]


@final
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
