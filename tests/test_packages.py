from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
lazy from std.collections import OrderedMapping

from librarian.core.packages import (
    NO_PACKAGES,
    DuplicatePackage,
    PackageGraph,
    PackageLinks,
    PackageName,
    package_graph,
)
from librarian.core.selection import (
    Closure,
    Dependencies,
    Dependents,
    Exactly,
    Graph,
    Selection,
    files_of,
    import_graph,
    select,
)
from librarian.core.tree import file_tree
from tests.manifests import manifest_of
from tests.support import repo_path, tracked_file

SOURCES: Final = FrozenOrderedDict[str, str]((
    (
        "Cargo.toml",
        """
[package]
name = "root"
[dependencies]
app = { path = "crates/app" }
[workspace]
members = ["crates/*"]
exclude = ["crates/skipped"]
[workspace.dependencies]
core = { path = "crates/core" }
serde = "1"
""",
    ),
    (
        "crates/app/Cargo.toml",
        """
[package]
name = "app"
[dependencies]
core.workspace = true
serde.workspace = true
skipped = { path = "../skipped" }
[dev-dependencies]
testing = { path = "../testing" }
""",
    ),
    ("crates/app/src/main.rs", ""),
    (
        "crates/core/Cargo.toml",
        """
[package]
name = "core"
[target.'cfg(unix)'.build-dependencies]
base = { path = "../base" }
""",
    ),
    ("crates/core/src/lib.rs", ""),
    ("crates/base/Cargo.toml", '[package]\nname = "base"\n'),
    ("crates/testing/Cargo.toml", '[package]\nname = "testing"\n'),
    ("crates/skipped/Cargo.toml", '[package]\nname = "skipped"\n'),
    ("fixtures/Cargo.toml", '[package]\nname = "core"\n'),
    (
        "python/pyproject.toml",
        """
[project]
name = "Py_Root"
dependencies = ["kit"]
[tool.uv.workspace]
members = ["packages/*"]
[tool.uv.sources]
kit = { workspace = true }
""",
    ),
    (
        "python/packages/app/pyproject.toml",
        """
[project]
name = "py-app"
dependencies = ["Lib_Core>=1", "pydantic"]
[dependency-groups]
dev = ["kit", {include-group = "other"}]
[tool.uv.sources]
lib-core = { workspace = true }
""",
    ),
    ("python/packages/app/app.py", ""),
    (
        "python/packages/lib-core/pyproject.toml",
        '[project]\nname = "lib-core"\n',
    ),
    ("python/packages/kit/pyproject.toml", '[project]\nname = "kit"\n'),
    (
        "web/package.json",
        '{"name": "web", "workspaces": {"packages": ["ui", "ts"]}}',
    ),
    (
        "web/ui/package.json",
        '{"name": "@w/ui", "dependencies": {"@w/ts": "*", "react": "19"}}',
    ),
    ("web/ts/package.json", '{"name": "@w/ts"}'),
    ("web/fixture/package.json", '{"name": "@w/fixture"}'),
))
EXPORTS: Final = """{
    "exports": {
        "./sub": [{"default": "./d.js", "types": "./t.d.ts"}],
        ".": {"require": "./r.cjs", "import": "./i.js"}
    },
    "main": "./m.js"
}"""
_ITEMS: Final = FrozenList(map(repo_path, SOURCES))
TREE: Final = file_tree(_ITEMS)


def _packages(
    sources: OrderedMapping[str, str],
) -> PackageGraph | DuplicatePackage:
    found = (manifest_of(path, text=text) for path, text in sources.items())
    items = FrozenList(map(repo_path, sources))
    tree = file_tree(items)
    return package_graph(
        FrozenList(manifest for manifest in found if manifest is not None),
        tree=tree,
    )


def _graph() -> PackageGraph:
    match _packages(SOURCES):
        case PackageGraph() as packages:
            return packages
        case _:
            return NO_PACKAGES


def _selected(selection: Selection) -> FrozenList[str]:
    imports = import_graph(FrozenList(), tree=TREE)
    graph = Graph.of(
        imports,
        symbols=FrozenList(),
        edges=FrozenList(),
        packages=_graph(),
    )
    found = files_of(select(selection, tree=TREE, graph=graph))
    return FrozenList(sorted(str(file.path) for file in found))


def _of(path_text: str) -> Exactly:
    return Exactly(file=tracked_file(TREE, path_text))


def test_members_depend_on_the_members_their_manifests_reach() -> None:
    assert FrozenList(
        sorted(
            " ".join((name, "->", *sorted(targets)))
            for name, targets in _graph().depends.items()
        )
    ) == FrozenList((
        "@w/ts ->",
        "@w/ui -> @w/ts",
        "app -> core testing",
        "base ->",
        "core -> base",
        "kit ->",
        "lib-core ->",
        "py-app -> kit lib-core",
        "py-root -> kit",
        "root -> app",
        "testing ->",
        "web ->",
    ))


def test_two_members_with_one_name_are_a_duplicate() -> None:
    sources = FrozenOrderedDict[str, str]((
        *SOURCES.items(),
        ("crates/other/Cargo.toml", '[package]\nname = "core"\n'),
    ))
    assert _packages(sources) == DuplicatePackage(
        name=PackageName("core"),
        manifests=FrozenList(
            map(
                repo_path, ("crates/core/Cargo.toml", "crates/other/Cargo.toml")
            )
        ),
    )


def test_a_member_star_reaches_one_folder_deep() -> None:
    sources = FrozenOrderedDict[str, str]((
        *SOURCES.items(),
        ("crates/app/vendored/Cargo.toml", '[package]\nname = "core"\n'),
    ))
    assert isinstance(_packages(sources), PackageGraph)


def test_closure_of_dependencies_gives_every_package_it_reaches() -> None:
    assert _selected(
        Closure(step=Dependencies(of=_of("crates/app/Cargo.toml")))
    ) == FrozenList((
        "crates/base/Cargo.toml",
        "crates/core/Cargo.toml",
        "crates/core/src/lib.rs",
        "crates/testing/Cargo.toml",
    ))


def test_dependencies_take_one_step_from_any_file_of_a_package() -> None:
    assert _selected(Dependencies(of=_of("crates/app/src/main.rs"))) == (
        FrozenList((
            "crates/core/Cargo.toml",
            "crates/core/src/lib.rs",
            "crates/testing/Cargo.toml",
        ))
    )


def test_dependents_select_the_packages_that_depend_on_one() -> None:
    assert _selected(
        Dependents(of=_of("python/packages/lib-core/pyproject.toml"))
    ) == FrozenList((
        "python/packages/app/app.py",
        "python/packages/app/pyproject.toml",
    ))


def test_a_malformed_manifest_declares_nothing() -> None:
    assert manifest_of("Cargo.toml", text="[package") is None


def test_package_json_entries_prefer_types_then_import_then_default() -> None:
    manifest = manifest_of("package.json", text=EXPORTS)
    assert manifest is not None
    assert manifest.entries == FrozenOrderedDict((
        ("./sub", FrozenList(("./t.d.ts", "./d.js"))),
        (".", FrozenList(("./i.js", "./m.js"))),
    ))


def test_package_links_keep_unknown_seeds_and_cross_cycles_once() -> None:
    links = PackageLinks.of((("a", ("b",)), ("b", ("a", "c")), ("c", ())))
    dependencies = links.dependencies(FrozenOrderedSet(("a", "d")))
    assert FrozenList(dependencies) == (
        "a",
        "d",
        "b",
        "c",
    )
    dependents = links.dependents(FrozenOrderedSet(("c",)))
    assert FrozenList(dependents) == (
        "c",
        "b",
        "a",
    )
