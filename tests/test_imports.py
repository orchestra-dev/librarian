from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.consumers import related
lazy from std.collections import OrderedMapping, OrderedSet

from librarian.core.graph import SymbolImport, file_imports
from librarian.core.imports import (
    WHOLE_MODULE,
    Anchor,
    FileImport,
    ImportedPath,
    ImportUsers,
    UsedBy,
    imported_paths,
    resolved,
)
from librarian.core.languages import parser_for
from librarian.core.packages import NO_PACKAGES, PackageGraph, package_graph
from librarian.core.sync import parsed
from librarian.core.tree import file_tree
from tests.manifests import manifest_of
from tests.support import repo_path, sample, source_of, symbol

FILES: Final = (
    "pkg/src/pkg/__init__.py",
    "pkg/src/pkg/a.py",
    "pkg/src/pkg/b.py",
    "pkg/src/pkg/sub/__init__.py",
    "pkg/src/pkg/sub/c.py",
    "pkg/tests/test_a.py",
    "pkg/tests/support.py",
    "other/types.py",
)
SCRIPT: Final = sample("data/web/relative.ts")
RUST: Final = """\
use crate::c::{f, g as h};
use super::d::*;
use self::x;
use util::e::k;
extern crate std;
"""
APP: Final = "packages/app/a.ts"
APP_SOURCE: Final = sample("data/web/workspace.ts")
WORKSPACE: Final = FrozenOrderedDict((
    ("package.json", '{"name": "root", "workspaces": ["packages/*"]}'),
    (
        "packages/core/package.json",
        '{"name": "@w/core", "exports": "./src/index.ts"}',
    ),
    ("packages/core/src/index.ts", ""),
    (
        "packages/shell/package.json",
        '{"name": "@w/shell", "main": "./main.ts"}',
    ),
    ("packages/shell/main.ts", ""),
    (
        "packages/ui/package.json",
        '{"name": "@w/ui", "types": "./dist/ui.d.ts"}',
    ),
    ("packages/ui/src/index.ts", ""),
    ("packages/ui/widgets/index.tsx", ""),
    (
        "packages/kit/package.json",
        '{"name": "kit", "exports": {"./sub": {"import": "./lib/sub.js"}}}',
    ),
    ("packages/kit/lib/sub.js", ""),
    (APP, APP_SOURCE),
))


def _reach(path_text: str, source: str) -> OrderedSet[str]:
    parsed_source = source_of(path_text, source=source.encode())
    imports = imported_paths(parsed_source)
    found = resolved(
        imports,
        files=FILES,
        packages=NO_PACKAGES,
    ).files
    return FrozenOrderedSet(row.target for row in found)


def test_absolute_python_imports_resolve_within_source_roots() -> None:
    assert _reach(
        "pkg/tests/test_a.py",
        "import types\nfrom pkg.sub import c\nfrom tests.support import x\n",
    ) == FrozenOrderedSet((
        "pkg/src/pkg/__init__.py",
        "pkg/src/pkg/sub/__init__.py",
        "pkg/src/pkg/sub/c.py",
        "pkg/tests/support.py",
    ))


def test_relative_python_imports_resolve_from_the_package() -> None:
    assert _reach(
        "pkg/src/pkg/sub/c.py", "from ..b import f\nfrom . import g\n"
    ) == FrozenOrderedSet((
        "pkg/src/pkg/__init__.py",
        "pkg/src/pkg/b.py",
        "pkg/src/pkg/sub/__init__.py",
    ))


def test_a_package_directory_is_not_a_source_root() -> None:
    assert _reach("pkg/src/pkg/a.py", "import b\n") == FrozenOrderedSet()


def test_relative_script_imports_resolve_with_or_without_an_extension() -> None:
    files = ("web/a.ts", "web/b.ts", "web/lib/index.tsx", "c.ts")
    source = source_of("web/a.ts", source=SCRIPT.encode())
    imports = imported_paths(source)
    found = resolved(
        imports,
        files=files,
        packages=NO_PACKAGES,
    ).files
    assert (
        ((row.owner, row.target) for row in found) ^ related()
    ) == FrozenOrderedDict((
        (
            symbol("web/a.ts::<toplevel>"),
            FrozenOrderedSet(("web/b.ts", "web/lib/index.tsx", "c.ts")),
        ),
    ))


def test_rust_uses_resolve_against_the_crate_and_its_modules() -> None:
    files = (
        "core/src/lib.rs",
        "core/src/a/mod.rs",
        "core/src/a/b.rs",
        "core/src/c.rs",
        "core/src/a/d.rs",
        "util/src/lib.rs",
        "util/src/e.rs",
    )
    source = source_of("core/src/a/b.rs", source=RUST.encode())
    imports = imported_paths(source)
    found = resolved(
        imports,
        files=files,
        packages=NO_PACKAGES,
    ).files
    assert (
        ((row.owner, row.target) for row in found) ^ related()
    ) == FrozenOrderedDict((
        (
            symbol("core/src/a/b.rs::<toplevel>"),
            FrozenOrderedSet((
                "core/src/lib.rs",
                "core/src/c.rs",
                "core/src/a/d.rs",
                "core/src/a/mod.rs",
                "core/src/a/b.rs",
                "util/src/lib.rs",
                "util/src/e.rs",
            )),
        ),
    ))


def _workspace() -> PackageGraph:
    found = (manifest_of(path, text=text) for path, text in WORKSPACE.items())
    items = FrozenList(map(repo_path, WORKSPACE))
    tree = file_tree(items)
    match package_graph(
        FrozenList(manifest for manifest in found if manifest is not None),
        tree=tree,
    ):
        case PackageGraph() as packages:
            return packages
        case _:
            return NO_PACKAGES


def test_workspace_package_imports_resolve_to_their_entry_files() -> None:
    source = source_of(APP, source=APP_SOURCE.encode())
    imports = imported_paths(source)
    found = resolved(
        imports,
        files=FrozenList(WORKSPACE),
        packages=_workspace(),
    ).files
    assert (
        ((row.owner, row.target) for row in found) ^ related()
    ) == FrozenOrderedDict((
        (
            symbol(f"{APP}::<toplevel>"),
            FrozenOrderedSet((
                "packages/core/src/index.ts",
                "packages/shell/main.ts",
                "packages/ui/src/index.ts",
                "packages/ui/widgets/index.tsx",
                "packages/kit/lib/sub.js",
            )),
        ),
    ))


def test_a_file_without_a_grammar_imports_nothing() -> None:
    assert (
        parsed(
            repo_path("notes.txt"), data=b"import a\n", parsers=parser_for
        ).imports
        == FrozenList()
    )


def test_a_name_links_only_to_its_own_file_or_what_it_can_import() -> None:
    a, d = repo_path("a.py"), repo_path("d.py")
    run = symbol("b.py::run")
    names = (
        SymbolImport(path=a, target=symbol("a.py::own")),
        SymbolImport(path=a, target=run),
        SymbolImport(path=a, target=symbol("c.py::run")),
        SymbolImport(path=d, target=run),
    )
    reach = FrozenOrderedSet((
        FileImport(owner=symbol("a.py::<toplevel>"), target="b.py"),
    ))
    assert file_imports(FrozenList(names), imports=reach) == FrozenList((
        FileImport(owner=symbol("a.py::<toplevel>"), target="a.py"),
        FileImport(owner=symbol("a.py::<toplevel>"), target="b.py"),
    ))


ALIASED: Final = """\
from pkg import a as alias
from pkg.sub.c import run


def test_alias() -> None:
    from pkg import b as other
"""


def test_aliased_module_imports_link_their_module_files() -> None:
    path = "pkg/tests/test_a.py"
    source = source_of(path, source=ALIASED.encode())
    parsed_imports = imported_paths(source)
    reach = resolved(
        parsed_imports,
        files=FILES,
        packages=NO_PACKAGES,
    ).files
    imports = file_imports(FrozenList(), imports=reach)
    assert (
        ((row.owner, row.target) for row in imports) ^ related()
    ) == FrozenOrderedDict((
        (
            symbol(f"{path}::<toplevel>"),
            FrozenOrderedSet((
                "pkg/src/pkg/__init__.py",
                "pkg/src/pkg/a.py",
                "pkg/src/pkg/sub/__init__.py",
                "pkg/src/pkg/sub/c.py",
            )),
        ),
        (
            symbol(f"{path}::test_alias"),
            FrozenOrderedSet((
                "pkg/src/pkg/__init__.py",
                "pkg/src/pkg/b.py",
            )),
        ),
    ))


def test_imported_paths_name_each_candidate_once() -> None:
    found = imported_paths(source_of("a.py", source=b"import b\nimport b\n"))
    users = UsedBy(symbols=FrozenOrderedSet((symbol("a.py::<toplevel>"),)))
    assert found == FrozenList((
        ImportedPath(
            owner=symbol("a.py::<toplevel>"),
            target="b.py",
            anchor=Anchor.SOURCES,
            users=users,
        ),
        ImportedPath(
            owner=symbol("a.py::<toplevel>"),
            target="b/__init__.py",
            anchor=Anchor.SOURCES,
            users=users,
        ),
    ))


USERS: Final = """\
import pytest
from os import path as p
from star import *


def plain() -> None:
    pass


def raises() -> None:
    with pytest.raises(ValueError):
        pass


class Case:
    def joined(self) -> str:
        return p.join("a")

    def attribute(self) -> None:
        self.pytest = 1
"""
SCRIPT_USERS: Final = sample("data/web/users.ts")
RUST_USERS: Final = """\
use serde_json::Value;
use anyhow::*;
fn valued() -> Value { todo!() }
fn plain() {}
"""


def _users(path_text: str, source: str) -> OrderedMapping[str, ImportUsers]:
    module = symbol(f"{path_text}::<toplevel>")
    parsed = source_of(path_text, source=source.encode())
    return FrozenOrderedDict(
        (found.target, found.users)
        for found in imported_paths(parsed)
        if found.owner == module
    )


def _used_by(*symbols: str) -> UsedBy:
    return UsedBy(symbols=FrozenOrderedSet(map(symbol, symbols)))


def test_an_import_is_used_by_the_symbols_naming_what_it_binds() -> None:
    found = _users("a.py", USERS)
    assert found.get("pytest.py") == _used_by(
        "a.py::<toplevel>", "a.py::raises"
    )
    assert found.get("os.py") == _used_by(
        "a.py::<toplevel>", "a.py::Case.joined"
    )


def test_a_star_import_reaches_the_whole_module() -> None:
    assert _users("a.py", USERS).get("star.py") == WHOLE_MODULE


def test_grouped_rust_imports_keep_users_separate_for_each_branch() -> None:
    found = _users(
        "src/run.rs",
        """\
use modes::{state::{Start as Open, Stop}, select::Choose};
use other::{Thing, extra::*};
fn begin(value: Open) { value.run(); }
fn end(value: Stop) { value.end(); }
fn pick() { let choice = Choose::new(); }
fn local() { use alt::Open; }
""",
    )
    module = "src/run.rs::<toplevel>"
    assert found.get("modes/src/lib.rs") == _used_by(
        module, "src/run.rs::begin", "src/run.rs::end", "src/run.rs::pick"
    )
    assert found.get("modes/src/state.rs") == _used_by(
        module, "src/run.rs::begin", "src/run.rs::end"
    )
    assert found.get("modes/src/select.rs") == _used_by(
        module, "src/run.rs::pick"
    )
    assert found.get("other/src/lib.rs") == WHOLE_MODULE
    assert found.get("other/src/Thing.rs") == _used_by(module)


def test_script_and_rust_imports_bind_names_or_reach_the_module() -> None:
    script = _users("a.ts", SCRIPT_USERS)
    rust = _users("src/a.rs", RUST_USERS)
    assert script.get("left-pad") == _used_by(
        "a.ts::<toplevel>", "a.ts::padded"
    )
    assert script.get("effect") == WHOLE_MODULE
    assert rust.get("serde_json/src/lib.rs") == _used_by(
        "src/a.rs::<toplevel>", "src/a.rs::valued"
    )
    assert rust.get("anyhow/src/lib.rs") == WHOLE_MODULE
