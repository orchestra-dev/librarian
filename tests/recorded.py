from enum import Enum
from functools import partial
from typing import Final, final
lazy from pathlib import Path

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
)
from std.record import record
from std.result import raised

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
from librarian.shell.infrastructure.graph import GraphStore, updating
from tools.recordings import RecordingFiles, recorded, sources_of
lazy from librarian.core.selection import Selection
lazy from librarian.shell.infrastructure.graph import GraphUpdate

RECORDED_STAMP: Final = "recorded"


def repo_sources(files: RecordingFiles) -> OrderedMapping[str, bytes]:
    return sources_of(files.repo)


def recorded_contents(
    files: RecordingFiles,
    sources: OrderedMapping[str, bytes],
) -> IndexContents:
    recording = recorded(files)
    documents = raised(decode_index(recording.index))
    meta = index_meta(
        None,
        commands=recording.commands,
        sources=FrozenOrderedDict.of_pairs(
            (path, data)
            for path in indexable(documents)
            if (data := sources.get(path)) is not None
        ),
    )
    return IndexContents(edges=scip_edges(documents, meta=meta), meta=meta)


def present(
    sources: OrderedMapping[str, bytes],
    mtime_ns: int = 0,
) -> OrderedMapping[str, FileStat]:
    input_graphed = graphed(FrozenList.of(sources))
    kept = FrozenOrderedSet.of(input_graphed)
    return FrozenOrderedDict.of_pairs(
        (path, FileStat(mtime_ns=mtime_ns, size=len(data)))
        for path, data in sources.items()
        if path in kept
    )


def stored(
    graph: GraphStore,
    sources: OrderedMapping[str, bytes],
    mtime_ns: int = 0,
) -> SyncReport:
    with updating(graph) as writer:
        return _stored(writer, sources, mtime_ns)


def _stored(
    writer: GraphUpdate,
    sources: OrderedMapping[str, bytes],
    mtime_ns: int,
) -> SyncReport:
    found = present(sources, mtime_ns)
    read = partial(read_files, contents=sources)
    return writer.store(found, read=read)


@final
@record
class RecordedRepo:
    graph: GraphStore
    tree: FileTree

    def graph_of(self) -> Graph:
        rows = self.graph.file_imports(NO_PACKAGES)
        configs = Configs.of(
            NO_SETTINGS, imports=third_party_paths(rows.third_party)
        )
        return Graph.of(
            import_graph(rows.files, tree=self.tree),
            symbols=self.graph.stored_symbols(),
            edges=self.graph.symbol_edges(),
            configs=configs,
        )

    def selected(self, selection: Selection) -> FrozenList[File]:
        input_select = select(selection, tree=self.tree, graph=self.graph_of())
        input_files_of = files_of(input_select)
        return FrozenList.of(input_files_of)


class RecordedIndexState(Enum):
    INCLUDED = "included"
    OMITTED = "omitted"


def recorded_repo(
    files: RecordingFiles,
    db: Path,
    *,
    index: RecordedIndexState = RecordedIndexState.INCLUDED,
) -> RecordedRepo:
    sources = repo_sources(files)
    graph = GraphStore.open(db)
    with updating(graph) as writer:
        if index is RecordedIndexState.INCLUDED:
            _ = writer.load_index(
                RECORDED_STAMP,
                contents=partial(recorded_contents, files, sources),
            )
        _ = _stored(writer, sources, 0)
    return RecordedRepo(
        graph=graph,
        tree=file_tree(
            FrozenList.of(
                path
                for text in sources
                if isinstance(path := parse_path(text), RepoPath)
            )
        ),
    )
