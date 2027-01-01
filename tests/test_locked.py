from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
lazy from std.collections import OrderedMapping, OrderedSet

from librarian.core.agents import AgentName
from librarian.core.digests import Digest
from librarian.core.holds import (
    Agent,
    Aspect,
    Claim,
    Read,
    Stated,
    fingerprint,
)
from librarian.core.imports import (
    Ecosystem,
    FileImport,
    ImportUsers,
    PartyUsers,
    ThirdParty,
    UsedBy,
    resolved,
)
from librarian.core.keys import Snapshot
from librarian.core.languages import parser_for
from librarian.core.lockfiles import (
    NO_ENVIRONMENT,
    NO_TOP_LEVEL,
    Configs,
    Distribution,
    DistributionFile,
    Environment,
    module_distributions,
    third_party_paths,
)
from librarian.core.packages import NO_PACKAGES, PackageGraph, package_graph
from librarian.core.selection import (
    Closure,
    Exactly,
    Graph,
    Imports,
    Locked,
    One,
    Selection,
    Under,
    import_graph,
    select,
    settings_of,
)
from librarian.core.settings import Setting, config_settings
from librarian.core.symbols import extract
from librarian.core.sync import parsed
from librarian.core.tree import file_tree
from librarian.shell.manifests import read_config
from tests.manifests import manifest_of
from tests.support import (
    PINS,
    regular,
    repo_path,
    sample,
    symbol,
    tracked_file,
)
lazy from librarian.core.keys import Key

UV_LOCK: Final = """\
[[package]]
name = "pydantic"
version = "2.0"

[[package]]
name = "ruff"
version = "0.1"

[[package]]
name = "zope-interface"
version = "6.0"
"""
BUMPED: Final = UV_LOCK.replace('version = "0.1"', 'version = "0.2"')
CARGO_LOCK: Final = """\
[[package]]
name = "serde-json"
version = "1.0"

[[package]]
name = "anyhow"
version = "1.0"
"""
NPM_LOCK: Final = """\
{"packages": {
  "": {"name": "app"},
  "node_modules/left-pad": {"version": "1.0"},
  "node_modules/@w/ui": {"link": true}
}}
"""
SOURCES: Final = FrozenOrderedDict[str, str]((
    ("pkg/src/pkg/__init__.py", ""),
    (
        "pkg/src/pkg/models.py",
        ("import os\nfrom pydantic import BaseModel\nfrom pkg import lint\n"),
    ),
    ("pkg/src/pkg/lint.py", "import ruff.api\nimport zope.interface\n"),
    ("pkg/src/pkg/plain.py", "import yaml\n"),
    (
        "pkg/src/pkg/use.py",
        (
            "import ruff\n\n\ndef lints() -> None:\n    ruff.run()\n\n\n"
            "def other() -> None:\n    pass\n"
        ),
    ),
    ("crate/src/lib.rs", "use serde_json::Value;\nuse crate::inner;\n"),
    ("crate/src/inner.rs", ""),
    ("web/package.json", '{"name": "app", "workspaces": ["ui"]}'),
    ("web/ui/package.json", '{"name": "@w/ui"}'),
    ("web/ui/src/index.ts", ""),
    (
        "web/main.ts",
        sample("data/web/vendor.ts"),
    ),
))
LOCKFILES: Final = FrozenOrderedDict[str, str]((
    ("pkg/uv.lock", UV_LOCK),
    ("crate/Cargo.lock", CARGO_LOCK),
    ("web/package-lock.json", NPM_LOCK),
))
_ITEMS: Final = FrozenList(map(repo_path, (*SOURCES, *LOCKFILES)))
TREE: Final = file_tree(_ITEMS)
DISTRIBUTIONS: Final = FrozenList((
    Distribution(
        name="Pydantic", top_level=FrozenList(("pydantic",)), files=FrozenList()
    ),
    Distribution(
        name="ruff",
        top_level=NO_TOP_LEVEL,
        files=FrozenList((
            DistributionFile("ruff/__init__.py"),
            DistributionFile("ruff/api.py"),
            DistributionFile("ruff-0.1.dist-info/RECORD"),
            DistributionFile("../../../bin/ruff"),
        )),
    ),
    Distribution(
        name="zope.interface",
        top_level=NO_TOP_LEVEL,
        files=FrozenList((
            DistributionFile("zope/interface/__init__.py"),
            DistributionFile("zope.interface-6.0-nspkg.pth"),
            DistributionFile("__pycache__/x.cpython-315.pyc"),
        )),
    ),
    Distribution(
        name="six",
        top_level=NO_TOP_LEVEL,
        files=FrozenList((
            DistributionFile("six.py"),
            DistributionFile("_speedups.cpython-315.so"),
        )),
    ),
))
INSTALLED: Final = Environment(
    listing=FrozenList(("site-packages",)),
    modules=module_distributions(DISTRIBUTIONS),
)
LOCAL: Final = FrozenList((
    FileImport(
        owner=symbol("pkg/src/pkg/models.py::<toplevel>"),
        target="pkg/src/pkg/lint.py",
    ),
    FileImport(
        owner=symbol("pkg/src/pkg/plain.py::<toplevel>"),
        target="pkg/src/pkg/__init__.py",
    ),
))
RUN: Final = Agent(name=AgentName("lint"))


def _packages() -> PackageGraph:
    found = (
        manifest_of(path, text=text)
        for path, text in SOURCES.items()
        if path.endswith("package.json")
    )
    match package_graph(
        FrozenList(manifest for manifest in found if manifest is not None),
        tree=TREE,
    ):
        case PackageGraph() as packages:
            return packages
        case _:
            return NO_PACKAGES


def _third_party() -> FrozenOrderedDict[str, PartyUsers]:
    return resolved(
        FrozenList(
            found
            for path, text in SOURCES.items()
            for found in parsed(
                repo_path(path), data=text.encode(), parsers=parser_for
            ).imports
        ),
        files=FrozenList(SOURCES),
        packages=_packages(),
    ).third_party


def _snapshot(
    locks: OrderedMapping[str, str],
    *,
    environment: Environment = INSTALLED,
) -> Snapshot:
    imports = third_party_paths(_third_party())
    values = (
        (path, read_config(repo_path(path), text=text))
        for path, text in locks.items()
    )
    configs = Configs.of(
        FrozenOrderedDict(
            (
                repo_path(path),
                config_settings(
                    value,
                    content=Digest(path),
                ),
            )
            for path, value in values
        ),
        imports=imports,
        environment=environment,
    )
    return Snapshot(
        tree=TREE,
        graph=Graph.of(
            import_graph(LOCAL, tree=TREE),
            symbols=FrozenList(),
            edges=FrozenList(),
            configs=configs,
        ),
        files=FrozenOrderedDict(
            (repo_path(path), regular(text)) for path, text in locks.items()
        ),
        pins=PINS,
    )


def _locked(path_text: str) -> Locked:
    return Locked(of=Exactly(file=tracked_file(TREE, path_text)))


def _symbol_locked(text: str) -> Locked:
    symbol_id = symbol(text)
    source = SOURCES.get(str(symbol_id.path), "").encode()
    found = extract(symbol_id.path, source=source).get(symbol_id)
    assert found is not None
    return Locked(of=One(symbol=found))


def _selected(
    path_text: str,
    *,
    environment: Environment = INSTALLED,
) -> OrderedSet[str]:
    snapshot = _snapshot(LOCKFILES, environment=environment)
    found = select(_locked(path_text), tree=snapshot.tree, graph=snapshot.graph)
    return FrozenOrderedSet(
        f"{setting.file.path}:{setting.path}"
        for setting in found
        if isinstance(setting, Setting)
    )


def _key(
    path_text: str,
    *,
    locks: OrderedMapping[str, str],
    environment: Environment = INSTALLED,
) -> Key:
    return _keyed(_locked(path_text), locks=locks, environment=environment)


def _keyed(
    locked: Selection,
    *,
    locks: OrderedMapping[str, str],
    environment: Environment = INSTALLED,
) -> Key:
    claim = Claim(
        holder=RUN,
        writes=FrozenList(),
        reads=FrozenList((Read(selection=locked, aspect=Aspect.BODY),)),
        intent=Stated(text="check"),
    )
    return fingerprint(
        claim, snapshot=_snapshot(locks, environment=environment)
    )


def _party(ecosystem: Ecosystem, *names: str) -> OrderedSet[ThirdParty]:
    return FrozenOrderedSet(
        ThirdParty(ecosystem=ecosystem, name=name) for name in names
    )


def test_only_imports_resolving_to_no_tracked_file_are_third_party() -> None:
    found = FrozenOrderedDict(
        (path, FrozenOrderedSet(parties))
        for path, parties in _third_party().items()
    )
    assert found == FrozenOrderedDict((
        ("pkg/src/pkg/models.py", _party(Ecosystem.PYTHON, "os", "pydantic")),
        ("pkg/src/pkg/lint.py", _party(Ecosystem.PYTHON, "ruff", "zope")),
        ("pkg/src/pkg/plain.py", _party(Ecosystem.PYTHON, "yaml")),
        ("pkg/src/pkg/use.py", _party(Ecosystem.PYTHON, "ruff")),
        ("crate/src/lib.rs", _party(Ecosystem.CARGO, "serde_json")),
        ("web/main.ts", _party(Ecosystem.NPM, "left-pad")),
    ))


def test_modules_map_to_distributions_from_top_level_or_record() -> None:
    assert module_distributions(DISTRIBUTIONS) == FrozenOrderedDict((
        ("pydantic", FrozenOrderedSet(("pydantic",))),
        ("ruff", FrozenOrderedSet(("ruff",))),
        ("zope", FrozenOrderedSet(("zope-interface",))),
        ("six", FrozenOrderedSet(("six",))),
        ("_speedups", FrozenOrderedSet(("six",))),
    ))


def test_locked_selects_the_lock_entries_of_imported_distributions() -> None:
    assert _selected("pkg/src/pkg/lint.py") == FrozenOrderedSet((
        "pkg/uv.lock:package[ruff].name",
        "pkg/uv.lock:package[ruff].version",
        "pkg/uv.lock:package[zope-interface].name",
        "pkg/uv.lock:package[zope-interface].version",
    ))


def test_crates_and_npm_packages_lock_by_name() -> None:
    assert _selected("crate/src/lib.rs") == FrozenOrderedSet((
        "crate/Cargo.lock:package[serde-json].name",
        "crate/Cargo.lock:package[serde-json].version",
    ))
    assert _selected("web/main.ts") == FrozenOrderedSet((
        'web/package-lock.json:packages."node_modules/left-pad".version',
    ))


def test_an_import_of_no_installed_distribution_reads_nothing() -> None:
    assert _selected("pkg/src/pkg/plain.py") == FrozenOrderedSet[str]()


def test_bumping_a_package_changes_only_keys_of_files_importing_it() -> None:
    bumped = FrozenOrderedDict[str, str]((
        *LOCKFILES.items(),
        ("pkg/uv.lock", BUMPED),
    ))
    lint, models = "pkg/src/pkg/lint.py", "pkg/src/pkg/models.py"
    assert _key(lint, locks=LOCKFILES) != _key(lint, locks=bumped)
    assert _key(models, locks=LOCKFILES) == _key(models, locks=bumped)


def test_without_an_environment_python_imports_read_every_lock_entry() -> None:
    bumped = FrozenOrderedDict[str, str]((
        *LOCKFILES.items(),
        ("pkg/uv.lock", BUMPED),
    ))
    plain = "pkg/src/pkg/plain.py"
    assert _selected(plain, environment=NO_ENVIRONMENT) == FrozenOrderedSet(
        f"pkg/uv.lock:package[{name}].{field}"
        for name in ("pydantic", "ruff", "zope-interface")
        for field in ("name", "version")
    )
    assert _key(plain, locks=LOCKFILES, environment=NO_ENVIRONMENT) != _key(
        plain, locks=bumped, environment=NO_ENVIRONMENT
    )


def test_bumping_a_package_changes_only_keys_of_symbols_using_it() -> None:
    bumped = FrozenOrderedDict[str, str]((
        *LOCKFILES.items(),
        ("pkg/uv.lock", BUMPED),
    ))
    changed = FrozenOrderedSet(
        text
        for text in (
            "pkg/src/pkg/use.py::lints",
            "pkg/src/pkg/use.py::other",
            "pkg/src/pkg/use.py::<toplevel>",
        )
        if _keyed(_symbol_locked(text), locks=LOCKFILES)
        != _keyed(_symbol_locked(text), locks=bumped)
    )
    assert changed == FrozenOrderedSet((
        "pkg/src/pkg/use.py::lints",
        "pkg/src/pkg/use.py::<toplevel>",
    ))


def test_each_symbol_reads_the_entries_of_every_package_it_uses() -> None:
    path = repo_path("pkg/src/pkg/use.py")
    lock = repo_path("pkg/uv.lock")
    one, both, also_both = (
        symbol(f"{path}::{name}") for name in ("one", "both", "also_both")
    )
    settings = config_settings(
        read_config(lock, text=UV_LOCK), content=Digest("lock")
    )
    used = FrozenOrderedDict[ThirdParty, ImportUsers]((
        (
            ThirdParty(ecosystem=Ecosystem.PYTHON, name="ruff"),
            UsedBy(symbols=FrozenOrderedSet((both, also_both))),
        ),
        (
            ThirdParty(ecosystem=Ecosystem.PYTHON, name="pydantic"),
            UsedBy(symbols=FrozenOrderedSet((one, also_both, both))),
        ),
        (
            ThirdParty(ecosystem=Ecosystem.PYTHON, name="absent"),
            UsedBy(symbols=FrozenOrderedSet((symbol(f"{path}::none"),))),
        ),
    ))
    locks = Configs.of(
        FrozenOrderedDict(((lock, settings),)),
        imports=FrozenOrderedDict(((path, used),)),
        environment=INSTALLED,
    ).locks_of(path)
    read = FrozenOrderedDict(
        (symbol_id, FrozenList(str(key) for _, key in keys))
        for symbol_id, keys in locks.used.items()
    )
    pydantic = FrozenList((
        "package[pydantic].name",
        "package[pydantic].version",
    ))
    ruff = FrozenList(("package[ruff].name", "package[ruff].version"))
    assert read == FrozenOrderedDict((
        (both, ruff + pydantic),
        (also_both, ruff + pydantic),
        (one, pydantic),
    ))


def _closure(path_text: str) -> Closure:
    return Closure(
        step=Imports(
            of=Exactly(file=tracked_file(TREE, path_text)),
            within=Under(directory=TREE.root),
        )
    )


def test_a_closure_reads_the_lock_entries_of_the_packages_it_reaches() -> None:
    bumped = FrozenOrderedDict[str, str]((
        *LOCKFILES.items(),
        ("pkg/uv.lock", BUMPED),
    ))
    models = _closure("pkg/src/pkg/models.py")
    assert _keyed(models, locks=LOCKFILES) != _keyed(models, locks=bumped)
    graph = _snapshot(LOCKFILES).graph
    assert settings_of(select(models, tree=TREE, graph=graph)) == select(
        Locked(of=models), tree=TREE, graph=graph
    )


def test_a_closure_reaching_no_registry_package_reads_only_code() -> None:
    bumped = FrozenOrderedDict[str, str]((
        *LOCKFILES.items(),
        ("pkg/uv.lock", BUMPED),
    ))
    plain = _closure("pkg/src/pkg/plain.py")
    init = Exactly(file=tracked_file(TREE, "pkg/src/pkg/__init__.py"))
    assert _keyed(plain, locks=LOCKFILES) == _keyed(plain, locks=bumped)
    assert _keyed(plain, locks=LOCKFILES) == _keyed(init, locks=LOCKFILES)
