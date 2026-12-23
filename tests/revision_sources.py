from typing import Final
lazy from collections.abc import Iterable

from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.digests import Mode, SourceFile
from librarian.core.edges import Edge, EdgeKind
from librarian.core.keys import Snapshot
from librarian.core.selection import Graph, import_graph
from librarian.core.symbols import extract
from librarian.core.tree import file_tree
from librarian.shell.history import Advance, RevisionInfo
from tests.support import PINS, repo_path, symbol, written
lazy from librarian.core.symbols import SymbolId

START: Final = Advance(branch="main", expected=None)


FILE: Final = SourceFile(
    path=repo_path("source.bin"), mode=Mode.REGULAR, data=b"\x00\xff\r\n"
)


BASE: Final = RevisionInfo(author="Ada", message="original")


TEXT: Final = "def first(): return 1\ndef other(): return 2\ndef caller(): return first()\n"


SOURCE: Final = SourceFile(
    path=repo_path("shop.py"), mode=Mode.REGULAR, data=TEXT.encode()
)


CALLER: Final = symbol("shop.py::caller")


ORIGINAL: Final = symbol("shop.py::first")


OTHER: Final = symbol("shop.py::other")


def snapshot(
    target: SymbolId = ORIGINAL,
    *,
    text: str = TEXT,
    extra: Iterable[Edge] = (),
) -> Snapshot:
    tree = file_tree(FrozenList((SOURCE.path,)))
    definitions = extract(SOURCE.path, source=text.encode())
    edge = Edge(src=CALLER, dst=target, kind=EdgeKind.CALL, path=SOURCE.path)
    imports = import_graph(FrozenList(), tree=tree)
    symbols = FrozenList(definitions.values())
    graph = Graph.of(
        imports,
        symbols=symbols,
        edges=FrozenList((edge, *extra)),
    )
    return Snapshot(
        tree=tree,
        files=FrozenOrderedDict(((SOURCE.path, written(text)),)),
        pins=PINS,
        graph=graph,
    )
