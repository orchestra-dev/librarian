from dataclasses import replace
from typing import Final, final

from pydantic import ConfigDict, TypeAdapter, ValidationError, with_config
from std.collections import FrozenList, FrozenOrderedDict
from std.record import record
from std.result import Ok, catching
lazy from std.collections import OrderedSequence

from librarian.core.dependencies import Dependency
from librarian.core.digests import Digest, content_digest
from librarian.core.implicit import (
    Access,
    Declared,
    DeclaredType,
    Dispatch,
    Elements,
    ImplicitCall,
    Iteration,
    TypeAlias,
    Typed,
    TypeRef,
)
from librarian.core.lockfiles import DistributionFile
from librarian.core.packages import PackageName
from librarian.core.scip import (
    IndexerPin,
    IndexMeta,
    IndexRevision,
    Snapshot,
    SnapshotVersion,
)
from librarian.core.symbols import Span
from librarian.shell.wire import Listed, WirePath, WireSymbol, wire_symbol


@final
@record
class WireElements:
    form: TypeRef
    arguments: Listed[WireDeclaredType]

    @property
    def elements(self) -> Elements:
        return Elements(
            form=self.form,
            arguments=FrozenList(
                argument.declared_type for argument in self.arguments
            ),
        )


@final
@record
class WireDeclaredType:
    members: Listed[TypeRef]
    elements: Listed[WireElements]
    sources: Listed[Typed]

    @property
    def declared_type(self) -> DeclaredType:
        return DeclaredType(
            members=self.members,
            elements=FrozenList(each.elements for each in self.elements),
            sources=self.sources,
        )


def _wire_declared_type(declared: DeclaredType) -> WireDeclaredType:
    return WireDeclaredType(
        members=declared.members,
        elements=FrozenList(
            WireElements(
                form=each.form,
                arguments=FrozenList(map(_wire_declared_type, each.arguments)),
            )
            for each in declared.elements
        ),
        sources=declared.sources,
    )


@final
@record
class WireDeclared:
    name: Span
    declared: WireDeclaredType

    @property
    def found(self) -> Declared:
        return Declared(name=self.name, declared=self.declared.declared_type)


def _wire_declared(declared: Declared) -> WireDeclared:
    return WireDeclared(
        name=declared.name, declared=_wire_declared_type(declared.declared)
    )


@final
@record
class WireTypeAlias:
    alias: TypeRef
    aliased: WireDeclaredType
    parameters: Listed[str]

    @property
    def type_alias(self) -> TypeAlias:
        return TypeAlias(
            alias=self.alias,
            aliased=self.aliased.declared_type,
            parameters=self.parameters,
        )


@final
@record
class WireDispatch:
    declared: Listed[WireDeclared]
    returns: Listed[WireDeclared]
    aliases: Listed[WireTypeAlias]
    iterations: Listed[Iteration]
    accesses: Listed[Access]

    @property
    def dispatch(self) -> Dispatch:
        return Dispatch(
            declared=FrozenList(each.found for each in self.declared),
            returns=FrozenList(each.found for each in self.returns),
            aliases=FrozenList(each.type_alias for each in self.aliases),
            iterations=self.iterations,
            accesses=self.accesses,
        )


def wire_dispatch(dispatch: Dispatch) -> WireDispatch:
    return WireDispatch(
        declared=FrozenList(map(_wire_declared, dispatch.declared)),
        returns=FrozenList(map(_wire_declared, dispatch.returns)),
        aliases=FrozenList(
            WireTypeAlias(
                alias=each.alias,
                aliased=_wire_declared_type(each.aliased),
                parameters=each.parameters,
            )
            for each in dispatch.aliases
        ),
        iterations=dispatch.iterations,
        accesses=dispatch.accesses,
    )


@final
@record
class WireSnapshot:
    path: WirePath
    hash: str
    symbols: Listed[WireSymbol]
    imports: Listed[int]
    module_names: Listed[TypeRef]
    implicit: Listed[ImplicitCall]
    dispatch: WireDispatch
    bodies: Listed[Span]

    @property
    def snapshot(self) -> Snapshot:
        return Snapshot(
            path=self.path,
            hash=self.hash,
            symbols=FrozenList(each.symbol for each in self.symbols),
            imports=self.imports,
            module_names=self.module_names,
            implicit=self.implicit,
            dispatch=self.dispatch.dispatch,
            bodies=self.bodies,
        )


def _wire_snapshot(snapshot: Snapshot) -> WireSnapshot:
    return WireSnapshot(
        path=snapshot.path,
        hash=snapshot.hash,
        symbols=FrozenList(map(wire_symbol, snapshot.symbols)),
        imports=snapshot.imports,
        module_names=snapshot.module_names,
        implicit=snapshot.implicit,
        dispatch=wire_dispatch(snapshot.dispatch),
        bodies=snapshot.bodies,
    )


@final
@record
class DependencyIndex:
    dependency: Dependency
    digest: Digest


@final
@record
class WireDependencyIndex:
    name: str
    version: str
    pin: str
    location: str
    files: Listed[str]
    environment: str
    digest: Digest

    @property
    def indexed(self) -> DependencyIndex:
        return DependencyIndex(
            dependency=Dependency(
                name=PackageName(self.name),
                version=self.version,
                pin=self.pin,
                location=self.location,
                files=FrozenList(map(DistributionFile, self.files)),
                environment=self.environment,
            ),
            digest=self.digest,
        )


def _wire_dependency(indexed: DependencyIndex) -> WireDependencyIndex:
    dependency = indexed.dependency
    return WireDependencyIndex(
        name=dependency.name,
        version=dependency.version,
        pin=dependency.pin,
        location=dependency.location,
        files=FrozenList(map(str, dependency.files)),
        environment=dependency.environment,
        digest=indexed.digest,
    )


@final
@record
class StoredMeta:
    meta: IndexMeta
    snapshots: FrozenOrderedDict[str, SnapshotVersion]


@final
@record
class _WireVersion:
    value: WireSnapshot
    digest: Digest

    @classmethod
    def of(
        cls, snapshot: Snapshot, *, previous: StoredMeta | None
    ) -> _WireVersion:
        wire = _wire_snapshot(snapshot)
        prior = (
            previous.snapshots.get(str(snapshot.path))
            if previous is not None
            else None
        )
        digest = (
            prior.digest
            if prior is not None and prior.snapshot is snapshot
            else _fingerprint(wire)
        )
        return cls(value=wire, digest=digest)


def _fingerprint(snapshot: WireSnapshot) -> Digest:
    return content_digest(SNAPSHOT.dump_json(snapshot))


@final
@with_config(ConfigDict(defer_build=True))
@record
class WireIndexMeta:
    commit: str | None
    files: Listed[_WireVersion]
    commands: Listed[str]
    syntax_errors: Listed[WirePath]
    revision: IndexRevision | None
    data: Digest | None
    indexers: Listed[IndexerPin]

    def stored(self) -> StoredMeta:
        versions = FrozenList(
            SnapshotVersion(snapshot=item.value.snapshot, digest=item.digest)
            for item in self.files
        )
        return StoredMeta(
            meta=IndexMeta(
                commit=self.commit,
                files=FrozenList(version.snapshot for version in versions),
                commands=self.commands,
                syntax_errors=self.syntax_errors,
                revision=self.revision,
                data=self.data,
                indexers=self.indexers,
            ),
            snapshots=FrozenOrderedDict(
                (str(version.snapshot.path), version) for version in versions
            ),
        )


def wire_index_meta(
    meta: IndexMeta, *, previous: StoredMeta | None = None
) -> WireIndexMeta:
    return WireIndexMeta(
        commit=meta.commit,
        files=FrozenList(
            _WireVersion.of(snap, previous=previous) for snap in meta.files
        ),
        commands=meta.commands,
        syntax_errors=meta.syntax_errors,
        revision=meta.revision,
        data=meta.data,
        indexers=meta.indexers,
    )


SNAPSHOT: Final = TypeAdapter(WireSnapshot)
META: Final = TypeAdapter(WireIndexMeta)
type WireDependencies = Listed[WireDependencyIndex]
DEPENDENCIES: Final = TypeAdapter[WireDependencies](WireDependencies)


def dependency_manifest(mounted: OrderedSequence[DependencyIndex]) -> bytes:
    return DEPENDENCIES.dump_json(FrozenList(map(_wire_dependency, mounted)))


def decoded_meta(data: bytes | None) -> StoredMeta | None:
    if data is None:
        return None
    decoded = _validate_meta(data)
    return decoded.value if isinstance(decoded, Ok) else None


@catching(ValidationError)
def _validate_meta(data: bytes) -> StoredMeta | None:
    wire = META.validate_json(data)
    if any(item.digest != _fingerprint(item.value) for item in wire.files):
        return None
    return wire.stored()


@final
@record
class WireAnalysis:
    identity: Digest
    meta: WireIndexMeta
    dependencies: WireDependencies


ANALYSIS: Final = TypeAdapter(WireAnalysis)


def analysis_bytes(
    identity: Digest,
    *,
    meta: IndexMeta,
    dependencies: OrderedSequence[DependencyIndex],
    previous: StoredMeta | None,
) -> bytes:
    return ANALYSIS.dump_json(
        WireAnalysis(
            identity=identity,
            meta=wire_index_meta(replace(meta, commit=None), previous=previous),
            dependencies=FrozenList(map(_wire_dependency, dependencies)),
        )
    )
