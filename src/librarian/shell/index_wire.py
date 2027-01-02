from typing import Final, final
lazy from collections.abc import Iterator

from std.codec import Json, Tags, Utf8
from std.collections import FrozenList, FrozenOrderedDict
from std.record import amend, record, to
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
    IndexMeta,
    IndexUpdate,
    Snapshot,
    SnapshotRef,
)
from librarian.core.symbols import NO_DIGEST, Position, Span
from librarian.shell.history_objects import HistoryError, Object
from librarian.shell.wire import (
    WireClass,
    WireConstant,
    WireFunction,
    WirePath,
    WireSymbol,
    WireTopLevel,
    wire_symbol,
)
lazy from librarian.core.symbols import Symbol


@final
@record
class WireElements:
    form: TypeRef
    arguments: FrozenList[WireDeclaredType]

    @property
    def elements(self) -> Elements:
        return Elements(
            form=self.form,
            arguments=FrozenList.of(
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
            elements=FrozenList.of(each.elements for each in self.elements),
            sources=self.sources,
        )


def _wire_declared_type(declared: DeclaredType) -> WireDeclaredType:
    return WireDeclaredType(
        members=declared.members,
        elements=FrozenList.of(
            WireElements(
                form=each.form,
                arguments=FrozenList.of(
                    map(_wire_declared_type, each.arguments)
                ),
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
            declared=FrozenList.of(each.found for each in self.declared),
            returns=FrozenList.of(each.found for each in self.returns),
            aliases=FrozenList.of(each.type_alias for each in self.aliases),
            iterations=self.iterations,
            accesses=self.accesses,
        )


def wire_dispatch(dispatch: Dispatch) -> WireDispatch:
    return WireDispatch(
        declared=FrozenList.of(map(_wire_declared, dispatch.declared)),
        returns=FrozenList.of(map(_wire_declared, dispatch.returns)),
        aliases=FrozenList.of(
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
class _Sites:
    imports: FrozenList[int]
    module_names: FrozenList[TypeRef]
    macro_sites: FrozenList[Position]
    implicit: FrozenList[ImplicitCall]
    dispatch: WireDispatch
    bodies: FrozenList[Span]
    columns: Columns | None


SITES: Final = Json(_Sites, tags=Tags.OMITTED)


@final
@record
class WireSnapshot:
    path: WirePath
    hash: str
    symbols: FrozenList[WireSymbol]
    sites: str

    def resolution(self) -> Digest:
        symbols = FrozenList.of(map(_binding, self.symbols))
        inputs = amend(self, to(WireSnapshot, hash="", symbols=symbols))
        return Object.encoded(inputs, codec=SNAPSHOT).id

    def definitions(self) -> Iterator[Symbol]:
        return (each.symbol for each in self.symbols)

    @property
    def snapshot(self) -> Snapshot:
        sites = raised(SITES.parse(self.sites))
        return Snapshot(
            path=self.path,
            hash=self.hash,
            symbols=FrozenList.of(self.definitions()),
            imports=sites.imports,
            module_names=sites.module_names,
            macro_sites=sites.macro_sites,
            implicit=sites.implicit,
            dispatch=sites.dispatch.dispatch,
            bodies=sites.bodies,
            columns=sites.columns,
        )


def _binding(symbol: WireSymbol) -> WireSymbol:
    match symbol:
        case WireFunction():
            return amend(symbol, to(WireFunction, body=NO_DIGEST))
        case WireClass():
            return amend(symbol, to(WireClass, body=NO_DIGEST))
        case WireConstant():
            return amend(symbol, to(WireConstant, body=NO_DIGEST))
        case WireTopLevel():
            return amend(symbol, to(WireTopLevel, body=NO_DIGEST))
        case _:
            return symbol


def _wire_snapshot(snapshot: Snapshot) -> WireSnapshot:
    sites = _Sites(
        imports=snapshot.imports,
        module_names=snapshot.module_names,
        macro_sites=snapshot.macro_sites,
        implicit=snapshot.implicit,
        dispatch=wire_dispatch(snapshot.dispatch),
        bodies=snapshot.bodies,
        columns=snapshot.columns,
    )
    return WireSnapshot(
        path=snapshot.path,
        hash=snapshot.hash,
        symbols=FrozenList.of(map(wire_symbol, snapshot.symbols)),
        sites=raised(SITES.render(sites)),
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


SNAPSHOT: Final = Json(WireSnapshot, tags=Tags.OMITTED)
META: Final = Json(IndexManifest, tags=Tags.OMITTED)
ENVELOPE: Final = Json(Object, tags=Tags.OMITTED)


@final
@record
class _WrittenSnapshot:
    node: Object
    source: Snapshot


@final
@record
class EncodedMeta:
    manifest: IndexManifest
    additions: FrozenList[Object]
    snapshots: FrozenOrderedDict[Digest, Snapshot]

    @classmethod
    def of(cls, meta: IndexUpdate) -> EncodedMeta:
        encoded = FrozenList.of(
            _encoded(item) if isinstance(item, Snapshot) else (item, None)
            for item in meta.files
        )
        manifest = meta.with_files(FrozenList.of(ref for ref, _ in encoded))
        written = FrozenList.of(item for _, item in encoded if item is not None)
        return cls(
            manifest=manifest,
            additions=FrozenList.of(item.node for item in written),
            snapshots=FrozenOrderedDict.of_pairs(
                (item.node.id, item.source) for item in written
            ),
        )


def _encoded(snapshot: Snapshot) -> tuple[SnapshotRef, _WrittenSnapshot]:
    wire = _wire_snapshot(snapshot)
    node = Object.encoded(wire, codec=SNAPSHOT)
    return SnapshotRef(
        path=snapshot.path,
        hash=snapshot.hash,
        digest=node.id,
        resolution=wire.resolution(),
    ), _WrittenSnapshot(node=node, source=snapshot)


@final
@record
class StoredMeta:
    meta: IndexManifest
    snapshots: FrozenList[Object]


type WireDependencies = FrozenList[WireDependencyIndex]
DEPENDENCIES: Final = Json(WireDependencies, tags=Tags.OMITTED)


def _wire_dependencies(
    mounted: OrderedSequence[DependencyIndex],
) -> WireDependencies:
    return FrozenList.of(_wire_dependency(index) for index in mounted)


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


ANALYSIS: Final = Json(WireAnalysis, tags=Tags.OMITTED)


def analysis_bytes(
    identity: Digest,
    *,
    meta: IndexManifest,
    dependencies: OrderedSequence[DependencyIndex],
) -> bytes:
    analysis = WireAnalysis(
        identity=identity,
        meta=amend(meta, to(IndexMeta[SnapshotRef], commit=None)),
        dependencies=_wire_dependencies(dependencies),
    )
    return raised(ANALYSIS.render(analysis)).encode()
