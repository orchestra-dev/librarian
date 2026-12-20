from dataclasses import replace
from itertools import accumulate, chain, islice
from typing import final
lazy from collections.abc import Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.closures import connected
from librarian.core.components import callers_of
from librarian.core.grouping import group
from librarian.core.scip import (
    LOCAL,
    IndexContents,
    module_member,
    module_name,
    names_of,
    rust_implementations,
    scip_edges,
    scoped,
)
lazy from librarian.core.digests import Digest
lazy from librarian.core.scip import Document, IndexDocuments, Snapshot


@final
@record
class _Names:
    provides: FrozenOrderedSet[str]
    uses: FrozenOrderedSet[str]


def _aliases(doc: Document, *, snapshot: Snapshot | None) -> Iterator[str]:
    if snapshot is None or not snapshot.dispatch.aliases:
        return
    names = names_of(doc)
    for alias in snapshot.dispatch.aliases:
        symbol = names.named(alias.alias.name)
        if not symbol:
            continue
        yield symbol
        if member := module_member(symbol, ref=alias.alias):
            yield member


def _names(doc: Document, *, snapshot: Snapshot | None) -> _Names:
    provides = FrozenOrderedSet(
        chain(
            (
                scoped(found, path=doc.relative_path)
                for found in doc.occurrences
                if found.is_definition
            ),
            (pair.implementer for pair in doc.implementations),
            _aliases(doc, snapshot=snapshot),
        )
    )
    return _Names(
        provides=provides,
        uses=provides
        | FrozenOrderedSet(
            chain(
                (
                    scoped(found, path=doc.relative_path)
                    for found in doc.occurrences
                    if not found.is_definition
                ),
                (pair.implemented for pair in doc.implementations),
            )
        ),
    )


def _prefixes(parents: OrderedSequence[str], key: str) -> FrozenList[str]:
    return FrozenList((
        *(parent for parent in parents if key.startswith(parent)),
        key,
    ))


def _members(
    keys: OrderedSet[str], *, lookups: OrderedSet[str]
) -> Iterator[tuple[str, str]]:
    modules = group(
        (f"{module}.", key)
        for key in lookups
        if (module := module_name(key)) is not None
    )
    ordered = sorted(FrozenOrderedSet(chain(lookups, modules)))
    families = accumulate(ordered, _prefixes, initial=FrozenList[str]())
    for *parents, member in islice(families, 1, None):
        if member not in keys:
            continue
        yield from ((parent, member) for parent in parents)
        yield from (
            (module, member)
            for name in (*parents, member)
            for module in modules.get(name, ())
        )


type Links = FrozenOrderedDict[str, FrozenOrderedSet[str]]


def _providers(names: OrderedMapping[str, _Names]) -> Links:
    direct = group(
        (key, path) for path, found in names.items() for key in found.provides
    )
    keys = FrozenOrderedSet(direct)
    lookups = FrozenOrderedSet(
        key for found in names.values() for key in found.uses
    )
    derived = chain(
        _members(keys, lookups=lookups),
        (
            (pair.implementer, pair.implemented)
            for pair in rust_implementations(FrozenList(keys))
        ),
    )
    return FrozenOrderedDict.of(
        group(
            chain(
                (
                    (key, path)
                    for key, paths in direct.items()
                    for path in paths
                ),
                (
                    (owner, path)
                    for owner, key in derived
                    for path in direct.get(key, ())
                ),
            )
        )
    )


def _dependencies(source: IndexDocuments) -> Links | None:
    snapshots = source.meta.snapshots()
    names = FrozenOrderedDict(
        (
            str(doc.relative_path),
            _names(doc, snapshot=snapshots.get(doc.relative_path)),
        )
        for doc in source.documents
    )
    if len(names) != len(source.versions) or any(
        "" in found.uses for found in names.values()
    ):
        return None
    providers = _providers(names)
    return FrozenOrderedDict(
        (
            path,
            FrozenOrderedSet(
                target
                for key in found.uses
                for target in providers.get(key, ())
                if target != path
            ),
        )
        for path, found in names.items()
    )


@final
@record
class ResolutionGraph:
    inputs: FrozenOrderedDict[str, Digest]
    dependencies: Links

    @classmethod
    def of(
        cls, source: IndexDocuments, *, inputs: OrderedMapping[str, Digest]
    ) -> ResolutionGraph | None:
        if len(source.meta.snapshots()) != len(source.meta.files) or any(
            found.symbol.startswith(LOCAL) and found.names_module
            for doc in source.documents
            for found in doc.occurrences
        ):
            return None
        dependencies = _dependencies(source)
        return (
            cls(inputs=FrozenOrderedDict.of(inputs), dependencies=dependencies)
            if dependencies is not None
            else None
        )

    def affected(self, previous: ResolutionGraph) -> OrderedSet[str]:
        if not self._same_order(previous):
            return FrozenOrderedSet(self.inputs)
        changed = FrozenOrderedSet(
            path
            for path, digest in self.inputs.items()
            if previous.inputs.get(path) != digest
            or previous.dependencies.get(path) != self.dependencies.get(path)
        )
        return connected(changed, edges=callers_of(self.dependencies))

    def _same_order(self, previous: ResolutionGraph) -> bool:
        before, after = previous.dependencies, self.dependencies
        return FrozenList(
            path for path in before if path in after
        ) == FrozenList(path for path in after if path in before)

    def resolve(
        self, source: IndexDocuments, *, selected: OrderedSet[str]
    ) -> IndexContents:
        needed = connected(selected, edges=self.dependencies)
        documents = FrozenList(
            doc for doc in source.documents if doc.relative_path in needed
        )
        return IndexContents(
            meta=replace(
                source.meta,
                files=FrozenList(
                    snap
                    for snap in source.meta.files
                    if str(snap.path) in selected
                ),
            ),
            edges=scip_edges(documents, meta=source.meta, selected=selected),
        )
