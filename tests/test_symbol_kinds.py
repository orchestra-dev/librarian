from ast import Expr, Module, expr, parse, walk
from collections import Counter
from pathlib import Path

import pytest
from std.collections import FrozenList, FrozenOrderedSet

from librarian import SymbolKind, symbol_kinds


def test_dependency_kinds_come_from_definitions(tmp_path: Path) -> None:
    path = tmp_path / "consumer.py"
    tree = parse("""\
from asyncio import Queue
from concurrent.futures import Future
from datetime import datetime
import os
from std.result import Result

Queue
Future
datetime
os.environ
Result
""")
    facts = symbol_kinds(tree, file=path, root=tmp_path)
    assert FrozenList(
        fact.kind if (fact := facts.resolve(statement.value)) else None
        for statement in tree.body
        if isinstance(statement, Expr)
    ) == (
        SymbolKind.CLASS,
        SymbolKind.CLASS,
        SymbolKind.CLASS,
        SymbolKind.CONSTANT,
        SymbolKind.ALIAS,
    )


def test_reexports_preserve_definition_and_lexical_shadowing(
    tmp_path: Path,
) -> None:
    package = tmp_path / "src" / "widgets"
    package.mkdir(parents=True)
    definition = package / "items.py"
    _ = definition.write_text("class lower: pass\nBIG = {}\n")
    _ = (package / "__init__.py").write_text(
        "from .items import BIG as advertised, lower as exported\n"
    )
    tree = parse("""\
from widgets import advertised, exported
import widgets as catalog

exported
advertised
catalog.exported

def shadow(exported):
    exported

def generic[lower]():
    lower
""")
    kinds = symbol_kinds(tree, file=tmp_path / "consumer.py", root=tmp_path)
    found = FrozenList(kinds.resolve(value) for value in expressions(tree))
    exported, advertised, via_module, shadow, parameter = found
    assert exported is not None
    assert (exported.kind, exported.file, exported.module, exported.name) == (
        SymbolKind.CLASS,
        definition,
        "widgets.items",
        "lower",
    )
    assert advertised is not None
    assert advertised.kind is SymbolKind.CONSTANT
    assert via_module == exported
    assert shadow is not None
    assert shadow.kind is SymbolKind.CONSTANT
    assert shadow.name == "shadow.exported"
    assert parameter is not None
    assert parameter.kind is SymbolKind.TYPE_PARAMETER


def test_enum_members_follow_ancestry_through_imports(tmp_path: Path) -> None:
    _ = (tmp_path / "tags.py").write_text("""\
from enum import StrEnum as Base

class Parent(Base):
    pass

class phase(Parent):
    ready = "ready"
    _member = "private"
    annotation: str

    def method(self):
        pass

class PhaseKind:
    READY = "ready"
""")
    tree = parse("""\
from tags import PhaseKind, phase

phase
PhaseKind
""")
    kinds = symbol_kinds(tree, file=tmp_path / "consumer.py", root=tmp_path)
    phase, other = FrozenList(
        kinds.resolve(value) for value in expressions(tree)
    )
    assert phase is not None
    assert phase.enum_members == FrozenOrderedSet(("ready", "_member"))
    assert other is not None
    assert other.enum_members is None


def test_installed_stub_is_read_once_without_running_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = tmp_path / ".venv" / "Lib" / "site-packages"
    site.mkdir(parents=True)
    source = site / "widgets.py"
    stub = site / "widgets.pyi"
    _ = source.write_text(
        'raise RuntimeError("the checker must not execute this file")\n'
    )
    _ = stub.write_text("class lower: ...\ntype item = int\n")
    tree = parse("""\
from widgets import lower as first, lower as second, item

first
second
item
""")
    read_bytes = Path.read_bytes
    reads: Counter[Path] = Counter()

    def count(file: Path) -> bytes:
        reads[file] += 1
        return read_bytes(file)

    monkeypatch.setattr(Path, "read_bytes", count)
    kinds = symbol_kinds(tree, file=tmp_path / "consumer.py", root=tmp_path)
    first, second, item = FrozenList(
        kinds.resolve(value) for value in expressions(tree)
    )
    assert first is not None
    assert first.kind is SymbolKind.CLASS
    assert first == second
    assert item is not None
    assert item.kind is SymbolKind.ALIAS
    assert reads == Counter((stub,))


def expressions(tree: Module) -> FrozenList[expr]:
    return FrozenList(
        statement.value
        for statement in walk(tree)
        if isinstance(statement, Expr)
    )
