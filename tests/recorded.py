from functools import partial
from typing import Final, final
lazy from collections.abc import Mapping
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.core.lockfiles import Configs, third_party_paths
from librarian.core.packages import NO_PACKAGES
from librarian.core.scip import (
    IndexContents,
    decode_index,
    index_meta,
    indexable,
    scip_edges,
)
from librarian.core.selection import Graph, files_of, import_graph, select
from librarian.core.settings import NO_SETTINGS
from librarian.core.sync import FileStat, SyncReport, graphed, read_files
from librarian.core.tree import File, FileTree, RepoPath, file_tree, parse_path
from librarian.shell.infrastructure.graph import GraphStore
from librarian.shell.infrastructure.index import unwrapped
from tools.recordings import REPOS, recorded, repo_files
lazy from librarian.core.selection import Selection

RECORDED_STAMP: Final = "recorded"


def repo_sources(name: str) -> FrozenOrderedDict[str, bytes]:
    root = REPOS / name
    return FrozenOrderedDict(
        (path.relative_to(root).as_posix(), path.read_bytes())
        for path in repo_files(root)
    )


def recorded_contents(name: str, sources: Mapping[str, bytes]) -> IndexContents:
    recording = recorded(name)
    documents = unwrapped(decode_index(recording.index))
    meta = index_meta(
        None,
        commands=recording.commands,
        sources=FrozenOrderedDict(
            (path, data)
            for path in indexable(documents)
            if (data := sources.get(path)) is not None
        ),
    )
    return IndexContents(edges=scip_edges(documents, meta=meta), meta=meta)


def present(
    sources: Mapping[str, bytes], mtime_ns: int = 0
) -> FrozenOrderedDict[str, FileStat]:
    kept = FrozenOrderedSet(graphed(FrozenList(sources)))
    return FrozenOrderedDict(
        (path, FileStat(mtime_ns=mtime_ns, size=len(data)))
        for path, data in sources.items()
        if path in kept
    )


def stored(
    graph: GraphStore, sources: Mapping[str, bytes], mtime_ns: int = 0
) -> SyncReport:
    found = present(sources, mtime_ns)
    return graph.store(
        found, read=read_files(graph.stale(found), contents=sources)
    )


@final
@record
class RecordedRepo:
    graph: GraphStore
    tree: FileTree

    def graph_of(self) -> Graph:
        rows = self.graph.file_imports(NO_PACKAGES)
        return Graph.of(
            import_graph(rows.files, tree=self.tree),
            symbols=self.graph.stored_symbols(),
            edges=self.graph.symbol_edges(),
            configs=Configs.of(
                NO_SETTINGS, imports=third_party_paths(rows.third_party)
            ),
        )

    def selected(self, selection: Selection) -> FrozenList[File]:
        return FrozenList(
            files_of(select(selection, tree=self.tree, graph=self.graph_of()))
        )


def recorded_repo(name: str, db: Path, *, indexed: bool = True) -> RecordedRepo:
    sources = repo_sources(name)
    graph = GraphStore.open(db)
    if indexed:
        _ = graph.load_index(
            RECORDED_STAMP, contents=partial(recorded_contents, name, sources)
        )
    _ = stored(graph, sources)
    return RecordedRepo(
        graph=graph,
        tree=file_tree(
            FrozenList(
                path
                for text in sources
                if isinstance(path := parse_path(text), RepoPath)
            )
        ),
    )
