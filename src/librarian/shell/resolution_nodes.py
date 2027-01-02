from functools import partial
from itertools import accumulate, chain
from typing import Final, final
lazy from collections.abc import Iterable, Iterator

from std.codec import Json, Tags
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    Relation,
)
from std.consumers import grouped
from std.record import amend, record, to
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.digests import Digest, content_digest
from librarian.core.edges import Evidence
from librarian.core.resolution import (
    Answers,
    Context,
    Facts,
    Owners,
    Resolution,
    SharedScope,
    Source,
    answered,
    in_path_order,
    questions,
    scope_for,
)
from librarian.core.scip import (
    NO_CONTENTS,
    IndexContents,
    ScipPath,
    resolved_edges,
)
from librarian.core.tree import DEPENDENCIES, SEPARATOR, Language, language_of
from librarian.shell.history_objects import Object, restored
lazy from librarian.core.edges import Edge
lazy from librarian.core.scip import Bindings, Query, Snapshot, Use
lazy from librarian.core.symbols import Symbol, SymbolId
lazy from librarian.shell.history_objects import Store
lazy from librarian.shell.index_inputs import (
    DocumentBlob,
    Documents,
    IndexDocuments,
)

type Links = Relation[str, str]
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
            return restored(store, key, codec=LINKS)
        return Relation()

    def paths(self, store: Store, *, names: OrderedSet[str]) -> Iterator[str]:
        for name, keys in (names ^ grouped(by=_bucket)).items():
            links = self.bucket(store, name=name)
            yield from (path for key in keys for path in links.at(key))

    def updated(
        self,
        store: Store,
        *,
        before: Iterable[tuple[str, str]],
        after: Iterable[tuple[str, str]],
    ) -> _Changes:
        old, new = FrozenOrderedSet.of(before), FrozenOrderedSet.of(after)
        removed = (old - new) ^ grouped(by=_partition)
        added = (new - old) ^ grouped(by=_partition)

        def updated_bucket(name: str) -> Object:
            previous = self.bucket(store, name=name)
            contents = previous.without(removed.get(name, ())).including(
                added.get(name, ())
            )
            return Object.encoded(contents, codec=LINKS)

        nodes = FrozenOrderedDict.of_pairs(
            (name, updated_bucket(name))
            for name in removed.keys() | added.keys()
        )
        return _Changes(
            parts=self.parts
            | FrozenOrderedDict.of_pairs(
                (name, node.id) for name, node in nodes.items()
            ),
            added=FrozenList.of(nodes.values()),
        )


@final
@record
class _Input:
    document: Digest | None
    snapshot: Digest | None
    resolution: Digest | None
    prefix: str = ""

    def same_bindings(self, previous: _Input | None) -> bool:
        return (
            previous is not None
            and self.resolution is not None
            and self.resolution == previous.resolution
            and self.document == previous.document
            and self.prefix == previous.prefix
        )


@final
@record
class _Graph:
    inputs: FrozenOrderedDict[str, _Input] = FrozenOrderedDict()
    facts: FrozenOrderedDict[str, Digest] = FrozenOrderedDict()
    definitions: FrozenOrderedDict[str, Digest] = FrozenOrderedDict()
    readers: _Directory = _Directory()
    providers: _Directory = _Directory()
    context: Digest | None = None

    @classmethod
    def load(cls, store: Store, *, stamp: str | None) -> _Graph:
        if stamp is not None and (root := store.target(f"analysis/6/{stamp}")):
            return restored(store, root, codec=GRAPH)
        return cls()

    def document_paths(self) -> OrderedMapping[tuple[str, Digest], str]:
        return FrozenOrderedDict.of_pairs(
            ((item.prefix, item.document), path)
            for path, item in self.inputs.items()
            if item.document is not None
            and (
                item.prefix or not path.startswith(f"{DEPENDENCIES}{SEPARATOR}")
            )
        )

    def ordered_like(self, path_names: OrderedSet[str]) -> bool:
        previous = self.inputs.keys()
        return FrozenList.of(previous & path_names) == FrozenList.of(
            path_names & previous
        )

    def read(
        self,
        store: Store,
        *,
        path_names: OrderedSet[str],
        known: OrderedMapping[str, Facts] = NO_FACTS,
    ) -> Iterator[tuple[str, Facts]]:
        return (
            (
                path,
                known.get(path) or restored(store, node, codec=FACTS),
            )
            for path in path_names
            if (node := self.facts.get(path)) is not None
        )


GRAPH: Final = Json(_Graph, tags=Tags.OMITTED)
FACTS: Final = Json(Facts, tags=Tags.OMITTED)
ANSWERS: Final = Json(Answers, tags=Tags.OMITTED)
DEFINITIONS: Final = Json(Definitions, tags=Tags.OMITTED)
LINKS: Final = Json(Links, tags=Tags.OMITTED)
CONTEXT: Final = Json(Context, tags=Tags.OMITTED)


@final
@record
class _Inputs:
    fingerprints: FrozenOrderedDict[str, _Input]
    versions: FrozenOrderedDict[str, DocumentBlob]
    decoded: Documents
    documents: FrozenOrderedDict[str, Source] = FrozenOrderedDict()

    @classmethod
    def of(
        cls,
        source: IndexDocuments,
        *,
        graph: _Graph,
    ) -> _Inputs | IndexContents:
        known = graph.document_paths()
        decoded = source.documents(
            FrozenList.of(
                version
                for version in source.versions
                if (version.prefix, version.node.id) not in known
            )
        )
        versions = FrozenOrderedDict.of_pairs(
            (
                path
                if (path := known.get((version.prefix, version.node.id)))
                is not None
                else version.path(decoded),
                version,
            )
            for version in source.versions
        )
        snapshots = source.meta.snapshots()
        if len(versions) != len(source.versions) or len(snapshots) != len(
            source.meta.files
        ):
            return source.contents(known=decoded)
        paths = FrozenOrderedSet.of(chain(versions, snapshots))
        return cls(
            versions=versions,
            decoded=decoded,
            fingerprints=FrozenOrderedDict.of_pairs(
                (
                    path,
                    _Input(
                        document=item.node.id
                        if (item := versions.get(path)) is not None
                        else None,
                        prefix=item.prefix if item is not None else "",
                        snapshot=ref.digest
                        if (ref := snapshots.get(path)) is not None
                        else None,
                        resolution=ref.resolution if ref is not None else None,
                    ),
                )
                for path in paths
            ),
        )

    def load(
        self,
        source: IndexDocuments,
        *,
        path_names: OrderedSet[str],
    ) -> _Inputs:
        needed = (self.fingerprints.keys() & path_names) - self.documents.keys()
        if not needed:
            return self
        decoded = source.documents(
            FrozenList.of(
                version
                for path in needed
                if (version := self.versions.get(path)) is not None
            ),
            known=self.decoded,
        )
        loaded = FrozenOrderedDict.of_pairs(
            (
                path,
                Source.of(
                    version.mounted(decoded)
                    if (version := self.versions.get(path)) is not None
                    else None,
                    snapshot=source.snapshot(pair.snapshot)
                    if pair.snapshot is not None
                    else None,
                ),
            )
            for path, pair in self.fingerprints.items()
            if path in needed
        )
        documents = self.documents | loaded
        input_in_path_order = in_path_order(self.fingerprints.keys(), documents)
        new_documents = FrozenOrderedDict.of_pairs(input_in_path_order)
        return amend(
            self,
            to(
                _Inputs,
                decoded=decoded,
                documents=new_documents,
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

    def answers(self, store: Store, *, path_text: str) -> _Saved:
        if not (node := self.graph.definitions.get(path_text)):
            return _Saved(links=FrozenOrderedDict(), values=FrozenOrderedDict())
        links = FrozenOrderedDict.of_pairs(
            restored(store, node, codec=DEFINITIONS)
        )
        return _Saved(
            links=links,
            values=FrozenOrderedDict.of_pairs(
                (
                    owners,
                    restored(store, key, codec=ANSWERS),
                )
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
        cls,
        source: Source,
        *,
        previous: _Saved,
        resolution: Resolution,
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
    keys: OrderedSet[Query],
    *,
    previous: Answers | None,
    resolution: Resolution,
) -> Answers:
    if previous is not None and previous.reusable(
        keys, changed=resolution.changed
    ):
        return previous
    return Answers.of(keys, scope=resolution.scope)


def _file(
    uses: OrderedSequence[Use],
    *,
    previous: _Saved,
    resolution: Resolution,
) -> _File:
    return _File(
        uses=FrozenList.of(uses),
        answers=FrozenOrderedDict.of_pairs(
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
    path_text: str,
    *,
    answers: OrderedMapping[Owners, Answers],
) -> Iterator[tuple[str, str]]:
    return ((key, path_text) for node in answers.values() for key in node.reads)


@final
@record
class _Stored:
    node: Object
    added: FrozenList[Object]


def _stored(file: _File) -> _Stored:
    added = FrozenOrderedDict.of_pairs(
        (owners, Object.encoded(node, codec=ANSWERS))
        for owners in file.recomputed()
        if (node := file.answers.get(owners)) is not None
    )
    links = file.prior.links | FrozenOrderedDict.of_pairs(
        (owners, node.id) for owners, node in added.items()
    )
    current = FrozenList.of(
        (owners, key)
        for owners in file.answers
        if (key := links.get(owners)) is not None
    )
    return _Stored(
        node=Object.encoded(current, codec=DEFINITIONS),
        added=FrozenList.of(added.values()),
    )


@final
@record
class Analysis:
    contents: IndexContents
    rust_definitions: FrozenOrderedSet[SymbolId] = FrozenOrderedSet()
    revised: FrozenOrderedDict[str, FrozenList[Symbol]] = FrozenOrderedDict()
    graph: Object | None = None
    objects: FrozenList[Object] = FrozenList()
    recomputed: FrozenOrderedSet[str] = FrozenOrderedSet()

    def roots(
        self,
        stamp: str,
        *,
        index: Object,
    ) -> Iterator[tuple[str, Object]]:
        yield f"indexes/2/{stamp}", index
        if self.graph is not None:
            yield f"analysis/6/{stamp}", self.graph


@final
@record
class _Step:
    facts: FrozenOrderedDict[str, Facts]
    files: FrozenOrderedDict[ScipPath, _File]
    remaining: FrozenOrderedSet[str]
    seen: FrozenOrderedSet[str] = FrozenOrderedSet()


def _exact_declarations(
    bindings: Bindings,
    *,
    file: _File,
) -> Iterator[SymbolId]:
    incomplete = FrozenOrderedSet.of(
        owner
        for owners, answers in file.answers.items()
        if answers.evidence is Evidence.NAME
        for owner in owners
    )
    return (
        target.id
        for _, target in bindings.defined
        if target.named_definition and target.id not in incomplete
    )


def _reliable_rust(document: Source, *, source: IndexDocuments) -> bool:
    return (
        document.doc is not None
        and document.snapshot is not None
        and language_of(document.snapshot.path) is Language.RUST
        and document.snapshot.path not in source.meta.syntax_errors
        and not document.doc.reports_error
    )


@final
@record
class _Refresh:
    inputs: _Inputs
    previous: _Previous
    resolution: Resolution
    files: FrozenOrderedDict[ScipPath, _File] = FrozenOrderedDict()

    @classmethod
    def of(
        cls,
        store: Store,
        source: IndexDocuments,
        *,
        graph: _Graph,
        inputs: _Inputs,
        edited: OrderedSet[str],
    ) -> _Refresh:
        paths = inputs.fingerprints.keys()
        touched = edited | (graph.inputs.keys() - paths)
        facts = FrozenOrderedDict.of_pairs(
            graph.read(store, path_names=touched)
        )
        changed = inputs.load(source, path_names=edited)
        if (
            graph.context is not None
            and graph.ordered_like(paths)
            and (
                local := Resolution.local(
                    changed.documents,
                    previous=facts,
                    context=restored(store, graph.context, codec=CONTEXT),
                )
            )
        ):
            return cls(
                inputs=changed,
                previous=_Previous(graph=graph, facts=facts),
                resolution=local,
            )
        content = graph.read(store, path_names=graph.facts.keys(), known=facts)
        all_facts = FrozenOrderedDict.of_pairs(content)
        shared = SharedScope.of(
            paths, previous=all_facts, edited=changed.documents
        )
        required = changed.load(source, path_names=shared.required())
        return cls(
            inputs=required,
            previous=_Previous(graph=graph, facts=all_facts),
            resolution=shared.resolve(required.documents),
        )

    def selected(
        self,
        store: Store,
        source: IndexDocuments,
        *,
        edited: OrderedSet[str],
    ) -> _Refresh:
        selected = (
            edited
            | self.resolution.relations
            | FrozenOrderedSet.of(
                self.previous.graph.readers.paths(
                    store, names=self.resolution.changed
                )
            )
        )
        loaded = self.inputs.load(source, path_names=selected)
        files = FrozenOrderedDict.of_pairs(
            (
                ScipPath(path),
                _File.of(
                    document,
                    previous=self.previous.answers(store, path_text=path),
                    resolution=self.resolution,
                ),
            )
            for path, document in loaded.documents.items()
            if path in selected
        )
        return amend(self, to(_Refresh, inputs=loaded, files=files))

    def complete(self, store: Store) -> _Refresh:
        if len(self.resolution.facts) == len(self.inputs.fingerprints):
            return self
        steps = accumulate(
            range(len(self.inputs.fingerprints) + 1),
            partial(self._expand, store=store),
            initial=_Step(
                facts=self.resolution.facts,
                files=self.files,
                remaining=self.inputs.fingerprints.keys()
                - self.resolution.facts.keys(),
            ),
        )
        done = next(step for step in steps if not step.remaining)
        return amend(self, to(_Refresh, files=done.files))

    def _expand(self, step: _Step, _: int, *, store: Store) -> _Step:
        names = FrozenOrderedSet.of(
            key
            for file in step.files.values()
            for key in file.reads()
            if key not in step.seen
        )
        required = FrozenOrderedSet.of(
            path
            for path in self.previous.graph.providers.paths(store, names=names)
            if path in step.remaining
        )
        if not required:
            return amend(step, to(_Step, remaining=FrozenOrderedSet()))
        known = step.facts | FrozenOrderedDict.of_pairs(
            self.previous.graph.read(store, path_names=required)
        )
        input_in_path_order = in_path_order(
            self.inputs.fingerprints.keys(), known
        )
        facts = FrozenOrderedDict.of_pairs(input_in_path_order)
        resolution = amend(
            self.resolution, to(Resolution, scope=scope_for(facts))
        )
        return _Step(
            facts=facts,
            remaining=step.remaining - required,
            seen=step.seen | names,
            files=FrozenOrderedDict.of_pairs(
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
            self.previous.graph.inputs.keys() - self.inputs.fingerprints.keys()
        ):
            prior = self.previous.answers(store, path_text=removed)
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

    def snapshots(self, source: IndexDocuments) -> Iterator[Snapshot]:
        for ref in source.meta.files:
            path = str(ref.path)
            if path not in self.files:
                continue
            document = self.inputs.documents.get(path)
            if document is not None and document.snapshot is not None:
                yield document.snapshot

    def rust_definitions(self, source: IndexDocuments) -> Iterator[SymbolId]:
        for path, file in self.files.items():
            document = self.inputs.documents.get(path)
            if document is None or not _reliable_rust(document, source=source):
                continue
            facts = self.resolution.facts.get(path)
            bindings = (
                facts.symbols if facts is not None else document.bindings()
            )
            yield from _exact_declarations(bindings, file=file)

    def contents(self, source: IndexDocuments) -> IndexContents:
        implementations = self.resolution.context.implementations
        items_snapshots = FrozenList.of(self.snapshots(source))
        input_resolved_edges = resolved_edges(
            chain(
                (
                    edge
                    for edge in implementations
                    if str(edge.src.path) in self.files
                ),
                (edge for file in self.files.values() for edge in file.edges()),
            )
        )
        return IndexContents(
            meta=source.meta.with_files(items_snapshots),
            edges=FrozenList.of(input_resolved_edges),
        )

    def analysis(self, source: IndexDocuments, *, store: Store) -> Analysis:
        prior = self.previous.graph
        facts = FrozenOrderedDict.of_pairs(
            (path, Object.encoded(node, codec=FACTS))
            for path, node in self.resolution.facts.items()
            if node is not self.previous.facts.get(path)
        )
        stored = FrozenOrderedDict.of_pairs(
            (str(path), _stored(file)) for path, file in self.files.items()
        )
        readers = self.readers(store)
        providers = self.providers(store)
        context = Object.encoded(self.resolution.context, codec=CONTEXT)
        updated = _updated(
            prior.facts,
            changed=facts,
            path_names=self.inputs.fingerprints.keys(),
        )
        input_updated = _updated(
            prior.definitions,
            changed=FrozenOrderedDict.of_pairs(
                (path, file.node) for path, file in stored.items()
            ),
            path_names=self.inputs.fingerprints.keys(),
        )
        graph = _Graph(
            inputs=self.inputs.fingerprints,
            facts=FrozenOrderedDict.of_pairs(updated),
            definitions=FrozenOrderedDict.of_pairs(input_updated),
            readers=_Directory(parts=readers.parts),
            providers=_Directory(parts=providers.parts),
            context=context.id,
        )

        recomputed = chain.from_iterable(
            file.recomputed() for file in self.files.values()
        )
        combined_values = chain(
            facts.values(),
            (item for file in stored.values() for item in file.added),
            (file.node for file in stored.values()),
            readers.added,
            providers.added,
            (context,) if context.id != prior.context else (),
        )
        return Analysis(
            contents=self.contents(source),
            rust_definitions=FrozenOrderedSet.of(self.rust_definitions(source)),
            graph=Object.encoded(graph, codec=GRAPH),
            objects=FrozenList.of(combined_values),
            recomputed=FrozenOrderedSet.of(
                str(owner) for group in recomputed for owner in group
            ),
        )


def _updated(
    previous: OrderedMapping[str, Digest],
    *,
    changed: OrderedMapping[str, Object],
    path_names: OrderedSet[str],
) -> Iterator[tuple[str, Digest]]:
    links = FrozenOrderedDict.of(previous) | FrozenOrderedDict.of_pairs(
        (path, node.id) for path, node in changed.items()
    )
    return (
        (path, key)
        for path in path_names
        if (key := links.get(path)) is not None
    )


def analyze(
    store: Store,
    source: IndexDocuments,
    *,
    previous: str | None,
) -> Analysis:
    graph = _Graph.load(store, stamp=previous)
    inputs = _Inputs.of(source, graph=graph)
    match inputs:
        case IndexContents():
            return Analysis(contents=inputs)
        case _:
            pass
    changed = FrozenOrderedDict.of_pairs(
        (path, key)
        for path, key in inputs.fingerprints.items()
        if graph.inputs.get(path) != key
    )
    retained = FrozenOrderedSet.of(
        path
        for path, key in changed.items()
        if key.same_bindings(graph.inputs.get(path))
    )
    edited = changed.keys() - retained
    if (
        not edited
        and graph.context is not None
        and FrozenList.of(graph.inputs) == FrozenList.of(inputs.fingerprints)
    ):
        current = amend(graph, to(_Graph, inputs=inputs.fingerprints))
        analysis = Analysis(
            contents=NO_CONTENTS, graph=Object.encoded(current, codec=GRAPH)
        )
        kept = retained
    else:
        refresh = _Refresh.of(
            store, source, graph=graph, inputs=inputs, edited=edited
        )
        selected = refresh.selected(store, source, edited=edited)
        resolved = selected.complete(store)
        analysis = resolved.analysis(source, store=store)
        kept = retained - resolved.files.keys()
    revised = FrozenOrderedDict.of_pairs(
        (path, source.definitions(digest))
        for path, key in changed.items()
        if path in kept and (digest := key.snapshot) is not None
    )
    return amend(analysis, to(Analysis, revised=revised))
