from dataclasses import replace
from typing import Final, final

from std.codec import Json, Utf8
from std.collections import FrozenList
from std.record import record
from std.result import Ok, Steps, catching, do, raised
from std.schema import Malformed
lazy from std.collections import OrderedSequence

from librarian.core.columns import Columns
from librarian.core.dependencies import Dependency
from librarian.core.digests import Digest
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
    IndexManifest,
    IndexUpdate,
    Snapshot,
    SnapshotRef,
)
from librarian.core.symbols import Span
from librarian.shell.history_objects import HistoryError, Object
from librarian.shell.wire import WirePath, WireSymbol, wire_symbol


@final
@record
class WireElements:
    form: TypeRef
    arguments: FrozenList[WireDeclaredType]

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
    members: FrozenList[TypeRef]
    elements: FrozenList[WireElements]
    sources: FrozenList[Typed]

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
    parameters: FrozenList[str]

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
    declared: FrozenList[WireDeclared]
    returns: FrozenList[WireDeclared]
    aliases: FrozenList[WireTypeAlias]
    iterations: FrozenList[Iteration]
    accesses: FrozenList[Access]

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
    symbols: FrozenList[WireSymbol]
    imports: FrozenList[int]
    module_names: FrozenList[TypeRef]
    implicit: FrozenList[ImplicitCall]
    dispatch: WireDispatch
    bodies: FrozenList[Span]
    columns: Columns | None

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
            columns=self.columns,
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
        columns=snapshot.columns,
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
    files: FrozenList[DistributionFile]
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
                files=self.files,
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
        files=dependency.files,
        environment=dependency.environment,
        digest=indexed.digest,
    )


SNAPSHOT: Final = Json(WireSnapshot, preserve_type=False)
META: Final = Json(IndexManifest, preserve_type=False)
ENVELOPE: Final = Json(Object, preserve_type=False)


@final
@record
class EncodedMeta:
    manifest: IndexManifest
    additions: FrozenList[Object]

    @classmethod
    def of(cls, meta: IndexUpdate) -> EncodedMeta:
        encoded = FrozenList(
            _encoded(item) if isinstance(item, Snapshot) else (item, None)
            for item in meta.files
        )
        manifest = meta.with_files(FrozenList(ref for ref, _ in encoded))
        return cls(
            manifest=manifest,
            additions=FrozenList(
                node for _, node in encoded if node is not None
            ),
        )


def _encoded(snapshot: Snapshot) -> tuple[SnapshotRef, Object]:
    node = Object.encoded(_wire_snapshot(snapshot), codec=SNAPSHOT)
    return SnapshotRef(
        path=snapshot.path, hash=snapshot.hash, digest=node.id
    ), node


@final
@record
class StoredMeta:
    meta: IndexManifest
    snapshots: FrozenList[Object]


type WireDependencies = FrozenList[WireDependencyIndex]
DEPENDENCIES: Final = Json(WireDependencies, preserve_type=False)


def _wire_dependencies(
    mounted: OrderedSequence[DependencyIndex],
) -> WireDependencies:
    return FrozenList(_wire_dependency(index) for index in mounted)


def dependency_manifest(mounted: OrderedSequence[DependencyIndex]) -> bytes:
    dependencies = _wire_dependencies(mounted)
    return raised(DEPENDENCIES.render(dependencies)).encode()


def dependency_bytes(meta: IndexManifest) -> bytes:
    envelope = Object.encoded(meta, codec=META)
    return raised(ENVELOPE.render(envelope)).encode()


def decoded_meta(data: bytes | None) -> IndexManifest | None:
    if data is None:
        return None
    decoded = _validate_meta(data)
    return decoded.value if isinstance(decoded, Ok) else None


@do
def _validate_meta(
    data: bytes,
) -> Steps[IndexManifest, Malformed | HistoryError]:
    text = yield from Utf8.parse(data)
    envelope = yield from ENVELOPE.parse(text)
    payload = yield from catching(HistoryError)(envelope.checked)()
    document = yield from Utf8.parse(payload)
    meta = yield from META.parse(document)
    return meta


@final
@record
class WireAnalysis:
    identity: Digest
    meta: IndexManifest
    dependencies: WireDependencies


ANALYSIS: Final = Json(WireAnalysis, preserve_type=False)


def analysis_bytes(
    identity: Digest,
    *,
    meta: IndexManifest,
    dependencies: OrderedSequence[DependencyIndex],
) -> bytes:
    analysis = WireAnalysis(
        identity=identity,
        meta=replace(meta, commit=None),
        dependencies=_wire_dependencies(dependencies),
    )
    return raised(ANALYSIS.render(analysis)).encode()
