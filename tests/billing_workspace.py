from pathlib import Path
from typing import Final
lazy from collections.abc import Iterable

from std.collections import FrozenList, FrozenOrderedDict
from std.result import Ok

from librarian.core.edges import Edge, EdgeKind
from librarian.core.scip import (
    IndexContents,
    decode_index,
    index_meta,
    scip_edges,
)
from librarian.shell.application import Librarian
from tests.fakes import TREE_ROOT, FakeNotes, FakeOutcomes, FakeTree, configured
from tests.indexer import EMPTY_INDEX
from tests.scip_fixtures import CALLER, billing_index
from tests.stores import FakeGraph, FakeHolds, FakeIndex, FakeWorktree
from tests.support import BILLING, TESTS, repo_path, symbol

ROOT: Final = Path("/repo")


P: Final = "billing.py"


PYPROJECT: Final = "pyproject.toml"


TOTAL: Final = symbol("billing.py::total")


AMOUNT: Final = symbol("billing.py::Invoice.amount")


REPORT: Final = symbol("caller.py::report")


TEST_AMOUNT: Final = symbol("tests/test_billing.py::test_amount")


BODY_EDIT: Final = BILLING.replace("sum(i.price", "math.fsum(i.price").encode()


FILES: Final = FrozenOrderedDict[str, str]((
    (P, BILLING),
    ("caller.py", CALLER),
    ("tests/test_billing.py", TESTS),
))


def billing_contents() -> IndexContents:
    meta = index_meta(
        None,
        commands=FrozenList(),
        sources=FrozenOrderedDict(
            (path, text.encode()) for path, text in FILES.items()
        ),
    )
    tested = Edge(
        src=TEST_AMOUNT,
        dst=AMOUNT,
        kind=EdgeKind.CALL,
        path=repo_path("tests/test_billing.py"),
    )
    input_decoded = decode_index(billing_index())
    assert isinstance(input_decoded, Ok)
    edges = scip_edges(input_decoded.value, meta=meta)
    return IndexContents(edges=FrozenList((*edges, tested)), meta=meta)


def librarian(
    worktree: FakeWorktree,
    index: FakeIndex | None = None,
    commands: Iterable[str] = (),
    holds: FakeHolds | None = None,
) -> Librarian:
    return Librarian(
        checkout=worktree,
        holds=holds if holds is not None else FakeHolds(),
        graph=FakeGraph(),
        notes=FakeNotes(),
        outcomes=FakeOutcomes(),
        index=index
        if index is not None
        else FakeIndex(stored=billing_contents()),
        indexer=EMPTY_INDEX,
        tree=FakeTree(root=TREE_ROOT),
        indexers=configured(commands),
    )


def billing() -> tuple[FakeWorktree, Librarian]:
    worktree = FakeWorktree(ROOT, FILES)
    return worktree, librarian(worktree)


def staged(worktree: FakeWorktree, data: bytes) -> None:
    worktree.write(P, data)
    worktree.stage()
