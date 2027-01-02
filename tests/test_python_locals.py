from typing import Final

import pytest
from std.collections import FrozenList
from std.record import amend, to

from librarian.core.python_index import python_input
from librarian.core.scip import Diagnostic, Document, Occurrence, ScipPath
from librarian.core.symbols import Position

SOURCE: Final = (
    b"def convert(items: int) -> int:\n"
    b"    count = items + 1\n"
    b"    return count * items\n"
)
NAME: Final = "convert.py"
BINDING: Final = Occurrence(
    symbol="local 1",
    roles=1,
    start=Position(line=2, column=4),
    end=Position(line=2, column=9),
)
READ: Final = Occurrence(
    symbol="local 1",
    roles=8,
    start=Position(line=3, column=11),
    end=Position(line=3, column=16),
)


def _document(*occurrences: Occurrence) -> Document:
    return Document(
        relative_path=ScipPath(NAME),
        occurrences=FrozenList(occurrences),
        implementations=FrozenList(),
    )


def test_equivalent_names_keep_only_the_compiler_output() -> None:
    doc = _document(BINDING, READ)
    first = python_input(NAME, source=SOURCE, doc=doc)
    second = python_input(
        NAME, source=SOURCE.replace(b"count", b"total"), doc=doc
    )
    assert first.bindings is not None
    assert first.bindings == second.bindings
    assert python_input(NAME, source=SOURCE, doc=None).bindings is None
    assert python_input("convert.pyi", source=SOURCE, doc=doc).bindings is None


@pytest.mark.parametrize(
    "doc",
    FrozenList((
        _document(BINDING),
        _document(READ),
        _document(BINDING, READ, READ),
        _document(BINDING, amend(READ, to(Occurrence, symbol="local 2"))),
        _document(BINDING, amend(READ, to(Occurrence, roles=1))),
        _document(
            BINDING, amend(READ, to(Occurrence, diagnostic=Diagnostic.ERROR))
        ),
        _document(
            BINDING,
            amend(READ, to(Occurrence, end=Position(line=3, column=17))),
        ),
        _document(
            amend(BINDING, to(Occurrence, symbol="global")),
            amend(READ, to(Occurrence, symbol="global")),
        ),
        _document(
            BINDING,
            READ,
            amend(READ, to(Occurrence, start=Position(line=4, column=0))),
        ),
    )),
)
def test_missing_ambiguous_and_nonlocal_bindings_are_not_evidence(
    doc: Document,
) -> None:
    assert python_input(NAME, source=SOURCE, doc=doc).bindings is None


@pytest.mark.parametrize(
    "edited",
    FrozenList((
        SOURCE.replace(b"count", b"items"),
        SOURCE.replace(b"count", b"counter"),
        SOURCE.replace(b"count", b"match"),
        SOURCE.replace(b"count", b"False"),
        SOURCE.replace(b"count", b"total", 1),
        SOURCE.replace(b"items + 1", b"items + 2"),
        SOURCE.replace(b"items: int", b"items: str"),
        SOURCE.replace(b"return count", b"return count + 1"),
        SOURCE.replace(b"count", b"__abc"),
        SOURCE.replace(b"count", "caf\u00e9".encode()),
        SOURCE + b"def broken(:\n",
    )),
)
def test_a_change_to_any_other_input_keeps_the_source_distinct(
    edited: bytes,
) -> None:
    doc = _document(BINDING, READ)
    first = python_input(NAME, source=SOURCE, doc=doc)
    assert first.bindings is not None
    assert python_input(NAME, source=edited, doc=doc).bindings != first.bindings


@pytest.mark.parametrize(
    "extra",
    FrozenList((
        b"    global value\n",
        b"    nonlocal value\n",
        b"    count = 0\n",
        b"    def inner(): return 1\n",
        b"    print(f'{count=}')\n",
        b"    print(obj.count)\n",
        b"    print(count=0)\n",
        b"    value: 'count'\n",
        b"    import nested\n",
        b"    print([i for i in items])\n",
        b"    print(lambda: 1)\n",
    )),
)
def test_unsupported_scopes_and_other_roles_prevent_equivalence(
    extra: bytes,
) -> None:
    doc = _document(BINDING, READ)
    assert python_input(NAME, source=SOURCE + extra, doc=doc).bindings is None


@pytest.mark.parametrize(
    ("expression", "column"),
    FrozenList((
        (b"count", 12),
        (b"NewType(kind, count)", 26),
        (b"TypeVar(kind, count, str)", 26),
        (b"factory(wrapper(count))", 28),
    )),
)
def test_a_reference_in_an_assignment_can_reach_the_documentation(
    expression: bytes,
    column: int,
) -> None:
    prefix = b"def convert() -> int:\n    count = Alias\n    alias = "
    source = prefix + expression + b"\n    return 0\n"
    reference = amend(
        READ,
        to(
            Occurrence,
            start=Position(line=3, column=column),
            end=Position(line=3, column=column + len("count")),
        ),
    )
    doc = _document(BINDING, reference)
    assert python_input(NAME, source=source, doc=doc).bindings is None
