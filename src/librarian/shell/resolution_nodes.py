from dataclasses import replace
from functools import partial
from itertools import accumulate, chain
from typing import Final, final
lazy from collections.abc import Iterable, Iterator

from pydantic import TypeAdapter
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    grouped,
)
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.digests import (
    Digest,
    chunks_digest,
    content_digest,
    source_chunks,
)
from librarian.core.grouping import regrouped
from librarian.core.resolution import (
    Answers,
    Context,
    Facts,
    Owners,
    Resolution,
    Source,
    answered,
    questions,
    scope_for,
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

type Links = FrozenOrderedDict[str, FrozenOrderedSet[str]]
type Definitions = FrozenList[tuple[Owners, Digest]]
NO_FACTS: Final = FrozenOrderedDict[str, Facts]()


@final
@record
class _Changes:
    parts: FrozenOrderedDict[str, Digest]
    added: FrozenList[Object]


@final
@record
class _Directory:
    parts: FrozenOrderedDict[str, Digest] = FrozenOrderedDict()

    def bucket(self, store: Store, *, name: str) -> Links:
        if key := self.parts.get(name):
            return LINKS.validate_json(store.read(key))
        return FrozenOrderedDict()

    def paths(self, store: Store, *, names: OrderedSet[str]) -> Iterator[str]:
        for name, keys in grouped(names, by=_bucket).items():
            links = self.bucket(store, name=name)
            yield from (path for key in keys for path in links.get(key, ()))

    def updated(
        self,
        store: Store,
        *,
        before: Iterable[tuple[str, str]],
        after: Iterable[tuple[str, str]],
    ) -> _Changes:
        old, new = FrozenOrderedSet(before), FrozenOrderedSet(after)
        removed = grouped(old - new, by=_partition)
        added = grouped(new - old, by=_partition)
        nodes = FrozenOrderedDict(
            (
                name,
                Object.of(
                    LINKS.dump_json(
                        regrouped(
                            self.bucket(store, name=name),
                            removed=removed.get(name, ()),
                            added=added.get(name, ()),
                        )
                    )
                ),
            )
            for name in removed.keys() | added.keys()
        )
        return _Changes(
            parts=self.parts
            | FrozenOrderedDict(
                (name, node.id) for name, node in nodes.items()
            ),
            added=FrozenList(nodes.values()),
        )


@final
@record
class _Graph:
    inputs: FrozenOrderedDict[str, Digest] = FrozenOrderedDict()
    facts: FrozenOrderedDict[str, Digest] = FrozenOrderedDict()
    definitions: FrozenOrderedDict[str, Digest] = FrozenOrderedDict()
    readers: _Directory = _Directory()
    providers: _Directory = _Directory()
    context: Digest | None = None

    @classmethod
    def load(cls, store: Store, *, stamp: str | None) -> _Graph:
        if stamp is not None and (root := store.target(f"analysis/3/{stamp}")):
            return GRAPH.validate_json(store.read(root))
        return cls()

    def ordered_like(self, paths: OrderedSet[str]) -> bool:
        previous = self.inputs.keys()
        return FrozenList(previous & paths) == FrozenList(paths & previous)

    def read(
        self,
        store: Store,
        *,
        paths: OrderedSet[str],
        known: OrderedMapping[str, Facts] = NO_FACTS,
    ) -> Iterator[tuple[str, Facts]]:
        return (
            (path, known.get(path) or FACTS.validate_json(store.read(node)))
            for path in paths
            if (node := self.facts.get(path)) is not None
        )


GRAPH: Final = TypeAdapter(_Graph)
FACTS: Final = TypeAdapter(Facts)
ANSWERS: Final = TypeAdapter(Answers)
DEFINITIONS: Final = TypeAdapter[Definitions](Definitions)
LINKS: Final = TypeAdapter[Links](Links)
CONTEXT: Final = TypeAdapter(Context)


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
    def of(
        cls,
        store: Store,
        *,
        graph: _Graph,
        inputs: _Inputs,
        edited: OrderedSet[str],
    ) -> tuple[_Previous, Resolution]:
        paths = inputs.inputs.keys()
        touched = edited | (graph.inputs.keys() - paths)
        facts = FrozenOrderedDict(graph.read(store, paths=touched))
        if (
            graph.context is not None
            and graph.ordered_like(paths)
            and (
                local := Resolution.local(
                    FrozenOrderedDict(
                        (path, source)
                        for path, source in inputs.documents.items()
                        if path in edited
                    ),
                    previous=facts,
                    context=CONTEXT.validate_json(store.read(graph.context)),
                )
            )
        ):
            return cls(graph=graph, facts=facts), local
        all_facts = FrozenOrderedDict(
            graph.read(store, paths=graph.facts.keys(), known=facts)
        )
        return cls(graph=graph, facts=all_facts), Resolution.of(
            inputs.documents, previous=all_facts, edited=edited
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

    @classmethod
    def of(
        cls, source: Source, *, previous: _Saved, resolution: Resolution
    ) -> _File:
        queries = source.queries()
        return _file(
            queries.direct + queries.typed,
            previous=previous,
            resolution=resolution,
        )

    def reads(self) -> Iterator[str]:
        return (
            key
            for owners in self.recomputed()
            if (node := self.answers.get(owners)) is not None
            for key in node.reads
        )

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


def _file(
    uses: OrderedSequence[Use], *, previous: _Saved, resolution: Resolution
) -> _File:
    return _File(
        uses=FrozenList(uses),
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
            yield f"analysis/3/{stamp}", self.graph


@final
@record
class _Step:
    facts: FrozenOrderedDict[str, Facts]
    files: FrozenOrderedDict[ScipPath, _File]
    remaining: FrozenOrderedSet[str]
    seen: FrozenOrderedSet[str] = FrozenOrderedSet()


@final
@record
class _Refresh:
    inputs: _Inputs
    previous: _Previous
    resolution: Resolution
    files: FrozenOrderedDict[ScipPath, _File]

    def complete(self, store: Store) -> _Refresh:
        if len(self.resolution.facts) == len(self.inputs.documents):
            return self
        steps = accumulate(
            range(len(self.inputs.documents) + 1),
            partial(self._expand, store=store),
            initial=_Step(
                facts=self.resolution.facts,
                files=self.files,
                remaining=self.inputs.documents.keys()
                - self.resolution.facts.keys(),
            ),
        )
        done = next(step for step in steps if not step.remaining)
        return replace(self, files=done.files)

    def _expand(self, step: _Step, _: int, *, store: Store) -> _Step:
        names = FrozenOrderedSet(
            key
            for file in step.files.values()
            for key in file.reads()
            if key not in step.seen
        )
        required = FrozenOrderedSet(
            path
            for path in self.previous.graph.providers.paths(store, names=names)
            if path in step.remaining
        )
        if not required:
            return replace(step, remaining=FrozenOrderedSet())
        known = step.facts | FrozenOrderedDict(
            self.previous.graph.read(store, paths=required)
        )
        facts = FrozenOrderedDict(
            (path, fact)
            for path in self.inputs.documents
            if (fact := known.get(path)) is not None
        )
        resolution = replace(self.resolution, scope=scope_for(facts))
        return _Step(
            facts=facts,
            remaining=step.remaining - required,
            seen=step.seen | names,
            files=FrozenOrderedDict(
                (
                    path,
                    _file(
                        file.uses, previous=file.prior, resolution=resolution
                    ),
                )
                for path, file in step.files.items()
            ),
        )

    def _removed(self, store: Store) -> Iterator[tuple[str, str]]:
        for path, file in self.files.items():
            yield from _reads(path, answers=file.prior.values)
        for removed in (
            self.previous.graph.inputs.keys() - self.inputs.inputs.keys()
        ):
            prior = self.previous.answers(store, path=removed)
            yield from _reads(removed, answers=prior.values)

    def readers(self, store: Store) -> _Changes:
        return self.previous.graph.readers.updated(
            store,
            before=self._removed(store),
            after=(
                pair
                for path, file in self.files.items()
                for pair in _reads(path, answers=file.answers)
            ),
        )

    def providers(self, store: Store) -> _Changes:
        return self.previous.graph.providers.updated(
            store,
            before=(
                (name, path)
                for path, fact in self.previous.facts.items()
                for name in fact.provides()
            ),
            after=(
                (name, path)
                for path, fact in self.resolution.facts.items()
                for name in fact.provides()
            ),
        )

    def contents(self, source: IndexDocuments) -> IndexContents:
        implementations = self.resolution.context.implementations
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
        providers = self.providers(store)
        context = Object.of(CONTEXT.dump_json(self.resolution.context))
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
            readers=_Directory(parts=readers.parts),
            providers=_Directory(parts=providers.parts),
            context=context.id,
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
                    readers.added,
                    providers.added,
                    (context,) if context.id != prior.context else (),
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
    graph = _Graph.load(store, stamp=previous)
    edited = FrozenOrderedSet(
        path
        for path, key in inputs.inputs.items()
        if graph.inputs.get(path) != key
    )
    prior, resolution = _Previous.of(
        store, graph=graph, inputs=inputs, edited=edited
    )
    selected = (
        edited
        | resolution.relations
        | FrozenOrderedSet(graph.readers.paths(store, names=resolution.changed))
    )
    files = FrozenOrderedDict(
        (
            ScipPath(path),
            _File.of(
                document,
                previous=prior.answers(store, path=path),
                resolution=resolution,
            ),
        )
        for path, document in inputs.documents.items()
        if path in selected
    )
    refresh = _Refresh(
        inputs=inputs, previous=prior, resolution=resolution, files=files
    )
    return refresh.complete(store).analysis(source, store=store)
