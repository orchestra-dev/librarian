from typing import Final
lazy from collections.abc import Iterator

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.result import raised
lazy from std.collections import OrderedMapping, OrderedSet

from librarian.core.languages import PYTHON, parse
from librarian.core.python_definitions import definition_digests
from librarian.core.python_reach import Edit, affected
from librarian.core.scip import decode_index
from tests.examples import reach_after_files, reach_files
from tools.recordings import recorded, sources_of
lazy from librarian.core.digests import Digest
lazy from librarian.core.scip import Document
lazy from tools.recordings import RecordingFiles

MONEY: Final = "money.py"
SHOP: Final = FrozenOrderedSet(
    "catalog.py", "everything.py", "menu.py", "money.py", "till.py"
)


def _documents(files: RecordingFiles) -> OrderedMapping[str, Document]:
    recording = recorded(files)
    decoded = decode_index(recording.index)
    return FrozenOrderedDict.of_pairs(
        (str(doc.relative_path), doc) for doc in raised(decoded)
    )


def _sources(files: RecordingFiles) -> OrderedMapping[str, bytes]:
    return FrozenOrderedDict.of_pairs(
        (path, source)
        for path, source in sources_of(files.repo).items()
        if path.endswith(".py")
    )


def _digests(source: bytes) -> Iterator[tuple[str, Digest]]:
    root = parse(PYTHON, source=source).root_node
    return definition_digests(source, root=root)


def _edit(before: bytes, *, after: bytes) -> Edit:
    return Edit(
        before=FrozenOrderedDict.of_pairs(_digests(before)),
        after=FrozenOrderedDict.of_pairs(_digests(after)),
    )


def _reached(after: OrderedMapping[str, bytes]) -> FrozenOrderedSet[str]:
    files = reach_files()
    before = _sources(files)
    edits = FrozenOrderedDict.of_pairs(
        (
            path,
            _edit(before.get(path, b""), after=source),
        )
        for path, source in after.items()
        if source != before.get(path)
    )
    reached = affected(edits, documents=_documents(files), sources=after)
    assert reached is not None
    return FrozenOrderedSet.of(sorted(reached))


def test_every_file_a_full_index_changes_is_reached() -> None:
    project = reach_files()
    edited = reach_after_files()
    before = _documents(project)
    changed = FrozenOrderedSet.of(
        path
        for path, doc in _documents(edited).items()
        if (prior := before.get(path)) is not None
        and FrozenList.of(
            (item.symbol.replace("reach-after", "reach"), item.start)
            for item in doc.occurrences
        )
        != FrozenList.of(
            (item.symbol, item.start) for item in prior.occurrences
        )
    )
    assert changed == FrozenOrderedSet("menu.py", "money.py", "order.py")
    reached = _reached(_sources(edited))
    assert all(path in reached for path in changed)
    assert "clock.py" not in reached


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    FrozenList(
        ("return cents", "return cents + 1", FrozenOrderedSet(MONEY)),
        ("def label", "def text", SHOP),
        ("-> Price:", "-> int:", SHOP),
        ("-> Price:", ":", SHOP),
        (
            "def rounded",
            "def nearest",
            FrozenOrderedSet(
                "clock.py", "everything.py", "money.py", "till.py"
            ),
        ),
        (
            "def rounded",
            "def discount(cents: int) -> int: ...\n\n\ndef rounded",
            FrozenOrderedSet(
                "everything.py", "money.py", "order.py", "till.py"
            ),
        ),
        (
            "    return cents\n",
            "    global order\n    order = cents\n    return cents\n",
            SHOP | FrozenOrderedSet("clock.py", "order.py"),
        ),
    ),
)
def test_an_edit_reaches_the_files_that_depend_on_what_it_changes(
    old: str,
    new: str,
    expected: OrderedSet[str],
) -> None:
    before = _sources(reach_files())
    money = before.get(MONEY, b"").decode()
    edited = money.replace(old, new)
    assert edited != money
    after = FrozenOrderedDict.of_pairs(
        (path, edited.encode() if path == MONEY else source)
        for path, source in before.items()
    )
    assert _reached(after) == FrozenOrderedSet.of(sorted(expected))


@pytest.mark.parametrize(
    ("before", "after"),
    FrozenList(
        ("def f() -> int:\n    return 1\n", "def f() -> int:\n    return 2\n"),
        (
            "class C:\n    def f(self, x: int) -> int:\n        return 1\n",
            "class C:\n    def f(self, x: int) -> int:\n        return x\n",
        ),
        ("X = 1\n", "# a note\n\nX = 1\n"),
    ),
)
def test_a_typed_body_is_not_part_of_what_a_file_offers(
    before: str,
    after: str,
) -> None:
    edit = _edit(before.encode(), after=after.encode())
    assert not FrozenOrderedSet.of(edit.changed())


@pytest.mark.parametrize(
    ("before", "after", "changed"),
    FrozenList(
        ("def f(x) -> int:\n    return 1\n", ("return 1", "return 2"), "f"),
        ("def f() -> int:\n    return 1\n", (" -> int", ""), "f"),
        (
            "class C:\n    def __init__(self) -> None:\n        self.x = 1\n",
            ("x = 1", "y = 1"),
            "C",
        ),
        (
            "async def f() -> Rows:\n    return 1\n",
            ("return 1", "yield 1"),
            "f",
        ),
        (
            "def f() -> int:\n    return 1\n",
            ("return", "global g\n    return"),
            "*",
        ),
        ("if x:\n    y = 1\n", ("y", "z"), "*"),
        ("X = 1\n", ("X = 1", "X = (1"), "*"),
        ("@record\nclass C:\n    x: int\n", ("int", "str"), "C"),
    ),
)
def test_a_change_that_others_can_see_changes_the_definition(
    before: str,
    after: tuple[str, str],
    changed: str,
) -> None:
    edited = before.replace(*after)
    edit = _edit(before.encode(), after=edited.encode())
    assert changed in FrozenOrderedSet.of(edit.changed())
