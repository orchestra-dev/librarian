from ast import ClassDef, Expr, Module, TypeAlias, expr, parse, walk
from functools import partial
from pathlib import Path

from std import blocking, runtime
from std.collections import FrozenList, FrozenOrderedSet
from std.result import raised, value
lazy from std.collections import OrderedSequence

from librarian.core.python_bindings import ModuleName, ModuleSource, SymbolFact
from librarian.core.symbol_kinds import SymbolKinds
from librarian.core.symbols import SymbolKind
from librarian.shell.python_symbols import package_imports, symbol_kinds
from tests.fakes import CallLog, call


def _expressions(tree: Module) -> OrderedSequence[expr]:
    return FrozenList(
        statement.value
        for statement in walk(tree)
        if isinstance(statement, Expr)
    )


def _kind(fact: SymbolFact | None) -> SymbolKind | None:
    return fact.kind if fact is not None else None


def test_dependency_kinds_come_from_definitions(tmp_path: Path) -> None:
    path = tmp_path / "consumer.py"
    tree = parse("""\
from asyncio import Queue
from concurrent.futures import Future
from datetime import datetime
import os
from std.result import Result
from typing import Final, Literal, NotRequired

os.environ
""")
    facts = symbol_kinds(tree, file=path, root=tmp_path)
    assert FrozenList(
        map(
            _kind,
            map(
                facts.bound,
                (
                    "Queue",
                    "Future",
                    "datetime",
                    "Result",
                    "Final",
                    "Literal",
                    "NotRequired",
                ),
            ),
        )
    ) == (
        SymbolKind.CLASS,
        SymbolKind.CLASS,
        SymbolKind.CLASS,
        SymbolKind.ALIAS,
        SymbolKind.ALIAS,
        SymbolKind.ALIAS,
        SymbolKind.ALIAS,
    )
    (attribute,) = _expressions(tree)
    kind = _kind(facts.resolve(attribute))
    assert kind == SymbolKind.CONSTANT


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

catalog.exported

def shadow(exported):
    exported

def generic[lower]():
    lower
""")
    kinds = symbol_kinds(tree, file=tmp_path / "consumer.py", root=tmp_path)
    exported = kinds.bound("exported")
    assert exported is not None
    assert (exported.file, exported.module, exported.name) == (
        definition,
        "widgets.items",
        "lower",
    )
    advertised_kind = _kind(kinds.bound("advertised"))
    assert advertised_kind == SymbolKind.CONSTANT
    via_module, local, parameter = map(kinds.resolve, _expressions(tree))
    assert via_module == exported
    assert local is not None
    assert local.name == "shadow.exported"
    assert FrozenList(map(_kind, (via_module, local, parameter))) == (
        SymbolKind.CLASS,
        SymbolKind.CONSTANT,
        SymbolKind.TYPE_PARAMETER,
    )


def test_enum_members_follow_ancestry_through_imports(tmp_path: Path) -> None:
    _ = (tmp_path / "tags.py").write_text("""\
from enum import IntEnum as Base

class Parent(Base):
    pass

class phase(Parent):
    ready = 1
    _member = 2
    annotation: str

    def method(self):
        pass

class PhaseKind:
    READY = 1
""")
    consumer = "from tags import PhaseKind, phase\n"
    facts = symbol_kinds(
        parse(consumer), file=tmp_path / "consumer.py", root=tmp_path
    )
    phase = facts.bound("phase")
    other = facts.bound("PhaseKind")
    assert phase is not None
    assert phase.enum_members == FrozenOrderedSet((
        "ready",
        "_member",
    ))
    assert other is not None
    assert other.enum_members is None


def test_installed_stub_takes_precedence_over_executable_source(
    tmp_path: Path,
) -> None:
    site = tmp_path / ".venv" / "Lib" / "site-packages"
    site.mkdir(parents=True)
    _ = (site / "widgets.py").write_text(
        'raise RuntimeError("do not execute this file")\n'
    )
    stub = site / "widgets.pyi"
    _ = stub.write_text("class lower: ...\ntype item = int\n")
    tree = parse("from widgets import item, lower\n")
    kinds = symbol_kinds(tree, file=tmp_path / "consumer.py", root=tmp_path)
    first = kinds.bound("lower")
    assert first is not None
    assert first.file == stub
    assert FrozenList(map(_kind, (first, kinds.bound("item")))) == (
        SymbolKind.CLASS,
        SymbolKind.ALIAS,
    )


def test_namespace_imports_resolve_in_a_blocking_worker(tmp_path: Path) -> None:
    folder = tmp_path / "widgets"
    folder.mkdir()
    stub = folder / "catalog.pyi"
    _ = stub.write_text("class Panel: ...\n")
    tree = parse("from widgets.catalog import Panel\n")
    kinds = symbol_kinds(tree, file=tmp_path / "client.py", root=tmp_path)
    lookup = blocking.call(partial(kinds.bound, "Panel"))
    fact = value(lookup > runtime.run(core_limit=1))
    assert fact is not None
    assert fact.file == stub
    assert _kind(fact) == SymbolKind.CLASS


def test_lookup_reads_each_referenced_module_once(tmp_path: Path) -> None:
    reads = CallLog()

    def read(name: str) -> ModuleSource:
        reads.add("read", name)
        return ModuleSource(
            module=ModuleName(name),
            file=tmp_path / "widgets.py",
            tree=parse("class lower: pass\ntype item = int\n"),
        )

    tree = parse("from widgets import lower as first, lower as second, item\n")
    source = ModuleSource(
        module=ModuleName("consumer"), file=tmp_path / "consumer.py", tree=tree
    )
    kinds = SymbolKinds(source, read=read)
    assert kinds.bound("first") == kinds.bound("second")
    kind = _kind(kinds.bound("item"))
    assert kind == SymbolKind.ALIAS
    assert reads.calls == (call("read", "widgets"),)


def test_resolving_an_annotation_uses_its_declaring_class(
    tmp_path: Path,
) -> None:
    source = tmp_path / "records.py"
    _ = source.write_text("""\
from typing import final as sealed

@sealed
class Row[T]:
    value: "T | Later"

class Later:
    pass
""")
    tree = parse("from records import Row\n")
    kinds = symbol_kinds(tree, file=tmp_path / "consumer.py", root=tmp_path)
    owner = kinds.bound("Row")
    assert owner is not None
    declaration = kinds.definition(owner)
    assert declaration is not None
    assert isinstance(declaration.node, ClassDef)
    (decorator,) = declaration.node.decorator_list
    generic = kinds.resolve_annotation(
        parse("T", mode="eval").body, owner=owner
    )
    later = kinds.resolve_annotation(
        parse("Later", mode="eval").body, owner=owner
    )
    resolved_decorator = kinds.resolve(decorator, module=owner.module)
    assert _kind(generic) is SymbolKind.TYPE_PARAMETER
    assert later is not None
    assert (later.file, later.name) == (source, "Later")
    assert resolved_decorator is not None
    assert resolved_decorator.name == "final"


def test_resolving_an_alias_target_preserves_its_type_parameter_scope(
    tmp_path: Path,
) -> None:
    tree = parse("type Alias[Item] = Item\n")
    kinds = symbol_kinds(tree, file=tmp_path / "aliases.py", root=tmp_path)
    alias = kinds.bound("Alias")
    assert alias is not None
    definition = kinds.definition(alias)
    assert definition is not None
    assert isinstance(definition.node, TypeAlias)
    parameter = kinds.resolve_annotation(definition.node.value, owner=alias)
    assert _kind(parameter) is SymbolKind.TYPE_PARAMETER


def test_package_imports_resolve_modules_and_keep_isolated_files(
    tmp_path: Path,
) -> None:
    package = tmp_path / "app"
    package.mkdir()
    _ = (package / "__init__.py").write_text("from .service import run\n")
    _ = (package / "service.py").write_text(
        "import os\nfrom . import db\ndef run():\n    import app.db as db\n"
    )
    _ = (package / "db.py").write_text("raise RuntimeError\n")
    _ = (package / "unused.py").write_text("")
    graph = raised(package_imports(tmp_path, package="app") > runtime.run)
    assert FrozenList(graph.modules) == (
        "app",
        "app.db",
        "app.service",
        "app.unused",
    )
    assert FrozenList(graph.links) == (
        ("app", "app.service"),
        ("app.service", "app.db"),
    )
