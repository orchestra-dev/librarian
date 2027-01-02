from itertools import chain
from operator import attrgetter
from typing import Final, final

from std.codec import Json
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedSequence

from librarian.core.collection import PytestDiscovery
from librarian.core.declarations import Declarations
from librarian.core.definition_versions import (
    Definition,
    definitions,
    ordered_edges,
)
from librarian.core.digests import Digest
from librarian.core.keys import Snapshot, without_names
from librarian.core.lockfiles import Configs
from librarian.core.packages import DuplicatePackage, package_graph
from librarian.core.selection import Graph, resolved_imports, tree_files
from librarian.core.tree import file_tree
from librarian.shell.history_objects import HistoryError, Object
lazy from librarian.core.collection import CollectionGlob, CollectionSettings
lazy from librarian.core.declarations import Misdeclared, Product, Target
lazy from librarian.core.digests import FileDigest
lazy from librarian.core.edges import Edge
lazy from librarian.core.imports import (
    FileImport,
    ImportUsers,
    ThirdParty,
    UncertainImport,
)
lazy from librarian.core.indexers import IndexPlan
lazy from librarian.core.keys import Lock, Pins
lazy from librarian.core.lockfiles import Environment
lazy from librarian.core.packages import Manifest
lazy from librarian.core.settings import KeyPath
lazy from librarian.core.symbols import SymbolId
lazy from librarian.core.tree import RepoPath


@final
@record
class _Rules:
    data: FrozenOrderedSet[RepoPath]
    reads: FrozenList[tuple[SymbolId, FrozenOrderedSet[Target]]]
    always: FrozenOrderedSet[SymbolId]
    products: FrozenList[Product] | Misdeclared
    settings: FrozenList[tuple[RepoPath, CollectionSettings]]
    ignored: FrozenOrderedSet[RepoPath]
    ignored_globs: FrozenList[CollectionGlob]

    @classmethod
    def capture(cls, snapshot: Snapshot) -> _Rules:
        declared = snapshot.declarations
        collection = snapshot.collection
        ordered_reads = sorted(declared.reads.items())
        reads = FrozenList.of(ordered_reads)
        ordered_settings = sorted(collection.settings.items())
        settings = FrozenList.of(ordered_settings)
        return cls(
            data=declared.data,
            reads=reads,
            always=declared.always,
            products=declared.products,
            settings=settings,
            ignored=collection.ignored,
            ignored_globs=collection.ignored_globs,
        )

    def declarations(self) -> Declarations:
        return Declarations(
            data=self.data,
            reads=FrozenOrderedDict.of_pairs(self.reads),
            always=self.always,
            products=self.products,
        )

    def discovery(self) -> PytestDiscovery:
        return PytestDiscovery(
            settings=FrozenOrderedDict.of_pairs(self.settings),
            ignored=self.ignored,
            ignored_globs=self.ignored_globs,
        )


@final
@record
class _Configuration:
    settings: FrozenList[tuple[RepoPath, FrozenList[tuple[KeyPath, Digest]]]]
    imports: FrozenList[
        tuple[RepoPath, FrozenList[tuple[ThirdParty, ImportUsers]]]
    ]
    environment: Environment

    @classmethod
    def capture(cls, configs: Configs) -> _Configuration:
        return cls(
            settings=FrozenList.of(
                (path, FrozenList.of(entries.items()))
                for path, entries in sorted(configs.settings.items())
            ),
            imports=FrozenList.of(
                (path, FrozenList.of(entries.items()))
                for path, entries in sorted(configs.imports.items())
            ),
            environment=configs.environment,
        )

    def restore(self) -> Configs:
        return Configs.of(
            FrozenOrderedDict.of_pairs(
                (path, FrozenOrderedDict.of_pairs(entries))
                for path, entries in self.settings
            ),
            imports=FrozenOrderedDict.of_pairs(
                (path, FrozenOrderedDict.of_pairs(entries))
                for path, entries in self.imports
            ),
            environment=self.environment,
        )


@final
@record
class Analysis:
    source: Digest
    context: str
    projection: Digest | None
    definitions: FrozenList[Digest]
    plan: IndexPlan | None
    paths: FrozenList[RepoPath]
    files: FrozenList[tuple[RepoPath, FileDigest]]
    pins: Pins
    lock: Lock
    manifests: FrozenList[Manifest]
    syntax_errors: FrozenOrderedSet[RepoPath]
    indexed_sources: FrozenOrderedSet[RepoPath]
    literals: FrozenList[tuple[SymbolId, FrozenOrderedSet[str]]]
    position_readers: FrozenOrderedSet[SymbolId]
    rules: _Rules
    configs: _Configuration
    imports: FrozenList[tuple[SymbolId, RepoPath]]
    reexports: FrozenOrderedSet[FileImport]
    uncertain_imports: FrozenList[
        tuple[SymbolId, FrozenOrderedSet[UncertainImport]]
    ]
    guesses: FrozenList[Edge]
    unbound: FrozenList[Edge]

    def restore(self, items: OrderedSequence[Definition]) -> Snapshot:
        tree = file_tree(self.paths)
        collection = self.rules.discovery()
        packages = package_graph(
            self.manifests, tree=tree, python_roots=collection.python_roots
        )
        match packages:
            case DuplicatePackage():
                raise HistoryError(reason=str(packages))
            case _:
                pass
        symbols = FrozenList.of(
            chain.from_iterable(term.declarations for term in items)
        )
        combined = chain(
            self.unbound,
            chain.from_iterable(term.references for term in items),
        )
        edges = FrozenList.of(combined)
        graph = Graph.of(
            resolved_imports(self.imports, bindings=self.reexports, tree=tree),
            symbols=symbols,
            edges=edges,
            packages=packages,
            configs=self.configs.restore(),
        )
        return Snapshot(
            tree=tree,
            files=FrozenOrderedDict.of_pairs(self.files),
            pins=self.pins,
            graph=graph,
            lock=self.lock,
            manifests=FrozenOrderedDict.of_pairs(
                (manifest.path, manifest) for manifest in self.manifests
            ),
            syntax_errors=self.syntax_errors,
            indexed_sources=self.indexed_sources,
            literals=FrozenOrderedDict.of_pairs(self.literals),
            position_readers=self.position_readers,
            declarations=self.rules.declarations(),
            collection=collection,
            uncertain_imports=FrozenOrderedDict.of_pairs(
                self.uncertain_imports
            ),
            name_edges=FrozenOrderedSet.of(self.guesses),
        )


ANALYSIS: Final = Json(Analysis)
DEFINITION: Final = Json(Definition)


@final
@record
class Projection:
    analysis: Object
    terms: FrozenList[Object]


def project(
    snapshot: Snapshot,
    *,
    source: Digest,
    context: str,
    plan: IndexPlan | None,
    projection: Digest | None,
) -> Projection:
    session = without_names(snapshot)
    graph = session.graph
    terms = FrozenList.of(
        Object.encoded(term, codec=DEFINITION) for term in definitions(graph)
    )
    ordered_files = sorted(session.files.items())
    ordered_literals = sorted(session.literals.items())
    ordered_uncertain_imports = sorted(session.uncertain_imports.items())
    binding_order = attrgetter("owner", "target", "deferred", "member")
    analysis = Analysis(
        source=source,
        context=context,
        projection=projection,
        definitions=FrozenList.of(term.id for term in terms),
        plan=plan,
        paths=FrozenList.of(sorted(f.path for f in tree_files(session.tree))),
        files=FrozenList.of(ordered_files),
        pins=session.pins,
        lock=session.lock,
        manifests=FrozenList.of(
            m for _, m in sorted(session.manifests.items())
        ),
        syntax_errors=FrozenOrderedSet.of(sorted(session.syntax_errors)),
        indexed_sources=FrozenOrderedSet.of(sorted(session.indexed_sources)),
        literals=FrozenList.of(ordered_literals),
        position_readers=FrozenOrderedSet.of(sorted(session.position_readers)),
        rules=_Rules.capture(session),
        configs=_Configuration.capture(graph.configs),
        imports=FrozenList.of(
            sorted(
                (owner, path)
                for path, owners in graph.files.importers.items()
                for owner in owners
            )
        ),
        uncertain_imports=FrozenList.of(ordered_uncertain_imports),
        reexports=FrozenOrderedSet.of(
            sorted(
                graph.files.reexports.bindings,
                key=binding_order,
            )
        ),
        guesses=ordered_edges(session.name_edges),
        unbound=ordered_edges(
            edge
            for name, edges in graph.uses.items()
            if name not in graph.by_id
            for edge in edges
        ),
    )
    return Projection(
        analysis=Object.encoded(analysis, codec=ANALYSIS),
        terms=terms,
    )
