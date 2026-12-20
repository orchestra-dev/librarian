from dataclasses import replace
from itertools import chain
from typing import Final, final
lazy from collections.abc import Iterator

from pydantic import TypeAdapter
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    grouped,
)
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSet

from librarian.core.digests import (
    Digest,
    chunks_digest,
    content_digest,
    source_chunks,
)
from librarian.core.grouping import regrouped
from librarian.core.resolution import (
    Answers,
    Facts,
    Owners,
    Resolution,
    Source,
    answered,
    questions,
)
from librarian.core.scip import (
    IndexContents,
    IndexDocuments,
    ScipPath,
    resolved_edges,
)
from librarian.shell.history_objects import Object
from librarian.shell.index_wire import SNAPSHOT, wire_snapshot
lazy from librarian.core.edges import Edge
lazy from librarian.core.scip import Query, Snapshot, Use
lazy from librarian.shell.history_objects import Store

type Readers = FrozenOrderedDict[str, FrozenOrderedSet[str]]
type Definitions = FrozenList[tuple[Owners, Digest]]


@final
@record
class _Graph:
    inputs: FrozenOrderedDict[str, Digest]
    facts: FrozenOrderedDict[str, Digest]
    definitions: FrozenOrderedDict[str, Digest]
    readers: FrozenOrderedDict[str, Digest]


GRAPH: Final = TypeAdapter(_Graph)
FACTS: Final = TypeAdapter(Facts)
ANSWERS: Final = TypeAdapter(Answers)
DEFINITIONS: Final = TypeAdapter[Definitions](Definitions)
READERS: Final = TypeAdapter[Readers](Readers)


def _input(
    path: str, *, document: Digest | None, snapshot: Snapshot | None
) -> Digest:
    return chunks_digest(
        chain(
            source_chunks(
                path, data=document.encode() if document is not None else None
            ),
            source_chunks(
                "snapshot",
                data=SNAPSHOT.dump_json(wire_snapshot(snapshot))
                if snapshot is not None
                else None,
            ),
        )
    )


@final
@record
class _Inputs:
    documents: FrozenOrderedDict[str, Source]
    inputs: FrozenOrderedDict[str, Digest]

    @classmethod
    def of(cls, source: IndexDocuments) -> _Inputs | None:
        versions = FrozenOrderedDict(
            (str(version.document.relative_path), version)
            for version in source.versions
        )
        snapshots = source.meta.snapshots()
        if len(versions) != len(source.versions) or len(snapshots) != len(
            source.meta.files
        ):
            return None
        paths = FrozenOrderedSet(chain(versions, snapshots))
        return cls(
            documents=FrozenOrderedDict(
                (
                    path,
                    Source(
                        doc=version.document
                        if (version := versions.get(path)) is not None
                        else None,
                        snapshot=snapshots.get(path),
                    ),
                )
                for path in paths
            ),
            inputs=FrozenOrderedDict(
                (
                    path,
                    _input(
                        path,
                        document=item.digest
                        if (item := versions.get(path)) is not None
                        else None,
                        snapshot=snapshots.get(path),
                    ),
                )
                for path in paths
            ),
        )


def _bucket(key: str) -> str:
    return content_digest(key.encode())[:2]


def _partition(read: tuple[str, str]) -> str:
    key, _ = read
    return _bucket(key)


@final
@record
class _Previous:
    graph: _Graph
    facts: FrozenOrderedDict[str, Facts]

    @classmethod
    def load(cls, store: Store, *, stamp: str | None) -> _Previous:
        if stamp is None or not (root := store.target(f"analysis/2/{stamp}")):
            return cls(
                graph=_Graph(
                    inputs=FrozenOrderedDict(),
                    facts=FrozenOrderedDict(),
                    definitions=FrozenOrderedDict(),
                    readers=FrozenOrderedDict(),
                ),
                facts=FrozenOrderedDict(),
            )
        graph = GRAPH.validate_json(store.read(root))
        return cls(
            graph=graph,
            facts=FrozenOrderedDict(
                (path, FACTS.validate_json(store.read(node)))
                for path, node in graph.facts.items()
            ),
        )

    def answers(self, store: Store, *, path: str) -> _Saved:
        if not (node := self.graph.definitions.get(path)):
            return _Saved(links=FrozenOrderedDict(), values=FrozenOrderedDict())
        links = FrozenOrderedDict(DEFINITIONS.validate_json(store.read(node)))
        return _Saved(
            links=links,
            values=FrozenOrderedDict(
                (owners, ANSWERS.validate_json(store.read(key)))
                for owners, key in links.items()
            ),
        )

    def bucket(self, store: Store, *, name: str) -> Readers:
        if key := self.graph.readers.get(name):
            return READERS.validate_json(store.read(key))
        return FrozenOrderedDict()

    def affected(
        self, store: Store, *, changed: OrderedSet[str]
    ) -> Iterator[str]:
        for name, keys in grouped(changed, by=_bucket).items():
            readers = self.bucket(store, name=name)
            yield from (path for key in keys for path in readers.get(key, ()))


@final
@record
class _Saved:
    links: FrozenOrderedDict[Owners, Digest]
    values: FrozenOrderedDict[Owners, Answers]


@final
@record
class _File:
    uses: FrozenList[Use]
    answers: FrozenOrderedDict[Owners, Answers]
    prior: _Saved

    def edges(self) -> Iterator[Edge]:
        return answered(self.uses, answers=self.answers)

    def recomputed(self) -> Iterator[Owners]:
        return (
            owners
            for owners, node in self.answers.items()
            if node is not self.prior.values.get(owners)
        )


def _answer(
    keys: OrderedSet[Query], *, previous: Answers | None, resolution: Resolution
) -> Answers:
    if previous is not None and previous.reusable(
        keys, changed=resolution.changed
    ):
        return previous
    return Answers.of(keys, scope=resolution.scope)


def _file(source: Source, *, previous: _Saved, resolution: Resolution) -> _File:
    queries = source.queries()
    uses = queries.direct + queries.typed
    return _File(
        uses=uses,
        answers=FrozenOrderedDict(
            (
                owners,
                _answer(
                    keys,
                    previous=previous.values.get(owners),
                    resolution=resolution,
                ),
            )
            for owners, keys in questions(uses).items()
        ),
        prior=previous,
    )


def _reads(
    path: str, *, answers: OrderedMapping[Owners, Answers]
) -> Iterator[tuple[str, str]]:
    return ((key, path) for node in answers.values() for key in node.reads)


@final
@record
class _Stored:
    node: Object
    added: FrozenList[Object]


def _stored(file: _File) -> _Stored:
    added = FrozenOrderedDict(
        (owners, Object.of(ANSWERS.dump_json(node)))
        for owners in file.recomputed()
        if (node := file.answers.get(owners)) is not None
    )
    links = file.prior.links | FrozenOrderedDict(
        (owners, node.id) for owners, node in added.items()
    )
    current = FrozenList(
        (owners, key)
        for owners in file.answers
        if (key := links.get(owners)) is not None
    )
    return _Stored(
        node=Object.of(DEFINITIONS.dump_json(current)),
        added=FrozenList(added.values()),
    )


@final
@record
class Analysis:
    contents: IndexContents
    graph: Object | None = None
    objects: FrozenList[Object] = FrozenList()
    recomputed: FrozenOrderedSet[str] = FrozenOrderedSet()

    def roots(
        self, stamp: str, *, index: Object
    ) -> Iterator[tuple[str, Object]]:
        yield f"indexes/1/{stamp}", index
        if self.graph is not None:
            yield f"analysis/2/{stamp}", self.graph


@final
@record
class _Refresh:
    inputs: _Inputs
    previous: _Previous
    resolution: Resolution
    files: FrozenOrderedDict[ScipPath, _File]

    def _removed(self, store: Store) -> Iterator[tuple[str, str]]:
        for path, file in self.files.items():
            yield from _reads(path, answers=file.prior.values)
        for removed in (
            self.previous.graph.inputs.keys() - self.inputs.inputs.keys()
        ):
            prior = self.previous.answers(store, path=removed)
            yield from _reads(removed, answers=prior.values)

    def readers(self, store: Store) -> OrderedMapping[str, Object]:
        before = FrozenOrderedSet(self._removed(store))
        after = FrozenOrderedSet(
            pair
            for path, file in self.files.items()
            for pair in _reads(path, answers=file.answers)
        )
        removed = grouped(before - after, by=_partition)
        added = grouped(after - before, by=_partition)
        return FrozenOrderedDict(
            (
                name,
                Object.of(
                    READERS.dump_json(
                        regrouped(
                            self.previous.bucket(store, name=name),
                            removed=removed.get(name, ()),
                            added=added.get(name, ()),
                        )
                    )
                ),
            )
            for name in removed.keys() | added.keys()
        )

    def contents(self, source: IndexDocuments) -> IndexContents:
        implementations = self.resolution.scope.symbols.implementations
        return IndexContents(
            meta=replace(
                source.meta,
                files=FrozenList(
                    snap
                    for snap in source.meta.files
                    if str(snap.path) in self.files
                ),
            ),
            edges=FrozenList(
                resolved_edges(
                    chain(
                        (
                            edge
                            for edge in implementations
                            if str(edge.src.path) in self.files
                        ),
                        (
                            edge
                            for file in self.files.values()
                            for edge in file.edges()
                        ),
                    )
                )
            ),
        )

    def analysis(self, source: IndexDocuments, *, store: Store) -> Analysis:
        prior = self.previous.graph
        facts = FrozenOrderedDict(
            (path, Object.of(FACTS.dump_json(node)))
            for path, node in self.resolution.facts.items()
            if node is not self.previous.facts.get(path)
        )
        stored = FrozenOrderedDict(
            (str(path), _stored(file)) for path, file in self.files.items()
        )
        readers = self.readers(store)
        graph = _Graph(
            inputs=self.inputs.inputs,
            facts=FrozenOrderedDict(
                _updated(
                    prior.facts, changed=facts, paths=self.inputs.inputs.keys()
                )
            ),
            definitions=FrozenOrderedDict(
                _updated(
                    prior.definitions,
                    changed=FrozenOrderedDict(
                        (path, file.node) for path, file in stored.items()
                    ),
                    paths=self.inputs.inputs.keys(),
                )
            ),
            readers=prior.readers
            | FrozenOrderedDict(
                (name, node.id) for name, node in readers.items()
            ),
        )
        recomputed = chain.from_iterable(
            file.recomputed() for file in self.files.values()
        )
        return Analysis(
            contents=self.contents(source),
            graph=Object.of(GRAPH.dump_json(graph)),
            objects=FrozenList(
                chain(
                    facts.values(),
                    (item for file in stored.values() for item in file.added),
                    (file.node for file in stored.values()),
                    readers.values(),
                )
            ),
            recomputed=FrozenOrderedSet(
                str(owner) for group in recomputed for owner in group
            ),
        )


def _updated(
    previous: OrderedMapping[str, Digest],
    *,
    changed: OrderedMapping[str, Object],
    paths: OrderedSet[str],
) -> Iterator[tuple[str, Digest]]:
    links = FrozenOrderedDict.of(previous) | FrozenOrderedDict(
        (path, node.id) for path, node in changed.items()
    )
    return (
        (path, key) for path in paths if (key := links.get(path)) is not None
    )


def analyze(
    store: Store, source: IndexDocuments, *, previous: str | None
) -> Analysis:
    inputs = _Inputs.of(source)
    if inputs is None:
        return Analysis(contents=source.contents())
    prior = _Previous.load(store, stamp=previous)
    edited = FrozenOrderedSet(
        path
        for path, key in inputs.inputs.items()
        if prior.graph.inputs.get(path) != key
    )
    resolution = Resolution.of(
        inputs.documents, previous=prior.facts, edited=edited
    )
    selected = (
        edited
        | resolution.relations
        | FrozenOrderedSet(prior.affected(store, changed=resolution.changed))
    )

    return _Refresh(
        inputs=inputs,
        previous=prior,
        resolution=resolution,
        files=FrozenOrderedDict(
            (
                ScipPath(path),
                _file(
                    document,
                    previous=prior.answers(store, path=path),
                    resolution=resolution,
                ),
            )
            for path, document in inputs.documents.items()
            if path in selected
        ),
    ).analysis(source, store=store)
